from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from .db import Database


MASTERY_RULE_VERSION = "mastery-v1"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_question_key(question_text: str | None, answer_status: str | None) -> str:
    text = "".join(str(question_text or "").lower().split())
    table = str.maketrans(
        {
            "×": "x",
            "÷": "/",
            "（": "(",
            "）": ")",
            "＝": "=",
        }
    )
    return text.translate(table)


def ensure_knowledge_point(
    database: Database,
    *,
    knowledge_point_id: str,
    subject: str,
    name: str,
    grade: str | None = None,
    semester: str | None = None,
) -> None:
    with database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO knowledge_points(
                knowledge_point_id, subject, grade, semester, name
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(knowledge_point_id) DO UPDATE SET
                name = excluded.name,
                grade = COALESCE(excluded.grade, knowledge_points.grade),
                semester = COALESCE(excluded.semester, knowledge_points.semester),
                updated_at = CURRENT_TIMESTAMP
            """,
            (knowledge_point_id, subject, grade, semester, name),
        )


@dataclass(frozen=True)
class QuestionResult:
    question_record_id: str
    question_number: str | None
    question_text: str
    student_answer_raw: str | None
    teacher_correction_raw: str | None
    independent_retry_answer: str | None
    correct_answer: str | None
    answer_status: str
    evidence_status: str
    teacher_correction_status: str = "none"
    independent_retry_status: str = "not_retried"
    knowledge_point_id: str | None = None
    knowledge_point_name: str | None = None
    confidence: float | None = None
    uncertainty_reason: str | None = None
    source_image: str | None = None
    image_hash: str | None = None
    verification_source: str | None = None
    verification_rule_version: str | None = None
    calculation_steps: list[str] | None = None
    analysis_status: str = "unreviewed"
    evidence_payload: dict | None = None


class LearningRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def save_questions(
        self,
        *,
        task_id: str,
        student_id: str,
        grade: str | None,
        subject: str,
        textbook_snapshot: str | None,
        questions: Iterable[QuestionResult],
        update_existing: bool = False,
    ) -> list[str]:
        saved_ids: list[str] = []
        now = utc_now()
        with self.database.transaction() as connection:
            task = connection.execute(
                "SELECT task_id FROM task_records WHERE task_id = ? AND deleted_at IS NULL", (task_id,)
            ).fetchone()
            if not task:
                raise KeyError(f"任务不存在: {task_id}")

            for question in questions:
                evidence_status = question.evidence_status
                answer_status = question.answer_status
                if evidence_status in {"blurred", "missing_page", "covered", "contradictory", "unverified"}:
                    answer_status = "uncertain"

                question_id = question.question_record_id
                existing = connection.execute(
                    "SELECT question_record_id FROM question_records "
                    "WHERE question_record_id = ?",
                    (question_id,),
                ).fetchone()
                if existing:
                    if update_existing:
                        connection.execute(
                            "UPDATE question_records SET question_text=?, student_answer_raw=?, "
                            "teacher_correction_raw=?, teacher_correction_status=?, correct_answer=?, "
                            "answer_status=?, evidence_status=?, uncertainty_reason=?, verification_source=?, "
                            "verification_rule_version=?, analysis_status=?, evidence_payload=? "
                            "WHERE question_record_id=? AND task_id=?",
                            (question.question_text, question.student_answer_raw,
                             question.teacher_correction_raw, question.teacher_correction_status,
                             question.correct_answer, answer_status, evidence_status,
                             question.uncertainty_reason, question.verification_source,
                             question.verification_rule_version, question.analysis_status,
                             json.dumps(question.evidence_payload or {}, ensure_ascii=False),
                             question_id, task_id),
                        )
                    saved_ids.append(question_id)
                    continue

                connection.execute(
                    """
                    INSERT INTO question_records (
                        question_record_id, task_id, student_id, grade, subject,
                        textbook_snapshot, question_number, question_text,
                        student_answer_raw, teacher_correction_raw,
                        teacher_correction_status, independent_retry_answer,
                        independent_retry_status, correct_answer, answer_status,
                        evidence_status, correction_status, calculation_steps,
                        source_image, image_hash, confidence, uncertainty_reason,
                        verification_source, verification_rule_version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        question_id,
                        task_id,
                        student_id,
                        grade,
                        subject,
                        textbook_snapshot,
                        question.question_number,
                        question.question_text,
                        question.student_answer_raw,
                        question.teacher_correction_raw,
                        question.teacher_correction_status,
                        question.independent_retry_answer,
                        question.independent_retry_status,
                        question.correct_answer,
                        answer_status,
                        evidence_status,
                        "corrected" if question.teacher_correction_status not in {"none", "unclear"} else "not_corrected",
                        json.dumps(question.calculation_steps or [], ensure_ascii=False),
                        question.source_image,
                        question.image_hash,
                        question.confidence,
                        question.uncertainty_reason,
                        question.verification_source,
                        question.verification_rule_version,
                        now,
                    ),
                )
                connection.execute(
                    "UPDATE question_records SET analysis_status=?, evidence_payload=? WHERE question_record_id=?",
                    (question.analysis_status, json.dumps(question.evidence_payload or {}, ensure_ascii=False), question_id),
                )

                if question.knowledge_point_id:
                    connection.execute(
                        """
                        INSERT INTO knowledge_points(
                            knowledge_point_id, subject, grade, name
                        ) VALUES (?, ?, ?, ?)
                        ON CONFLICT(knowledge_point_id) DO UPDATE SET
                            name = excluded.name,
                            grade = COALESCE(excluded.grade, knowledge_points.grade),
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (
                            question.knowledge_point_id,
                            subject,
                            grade,
                            question.knowledge_point_name or question.knowledge_point_id,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO question_knowledge_points(
                            question_record_id, knowledge_point_id, confidence,
                            source, is_primary
                        ) VALUES (?, ?, ?, 'python_or_human', 1)
                        ON CONFLICT(question_record_id, knowledge_point_id) DO NOTHING
                        """,
                        (
                            question_id,
                            question.knowledge_point_id,
                            question.confidence,
                        ),
                    )

                saved_ids.append(question_id)
        return saved_ids

    def save_observation(
        self,
        *,
        task_id: str,
        student_id: str,
        subject: str,
        knowledge_point_id: str,
        knowledge_point_name: str,
        observation_date: str,
        independent_attempt_count: int = 0,
        independent_correct_count: int = 0,
        independent_error_count: int = 0,
        teacher_corrected_count: int = 0,
        evidence_quality: str = "verified",
        question_record_ids: Iterable[str] = (),
    ) -> int:
        if independent_attempt_count < independent_correct_count + independent_error_count:
            raise ValueError("独立答题总数不能小于正确数加错误数")
        ensure_knowledge_point(
            self.database,
            knowledge_point_id=knowledge_point_id,
            subject=subject,
            name=knowledge_point_name,
        )
        with self.database.transaction() as connection:
            row = connection.execute(
                """
                SELECT observation_id FROM learning_observations
                 WHERE task_id = ? AND student_id = ? AND subject = ?
                   AND knowledge_point_id = ?
                """,
                (task_id, student_id, subject, knowledge_point_id),
            ).fetchone()
            if row:
                observation_id = int(row["observation_id"])
                connection.execute(
                    """
                    UPDATE learning_observations SET
                        independent_attempt_count = ?,
                        independent_correct_count = ?,
                        independent_error_count = ?,
                        teacher_corrected_count = ?,
                        evidence_quality = ?,
                        observation_date = ?
                    WHERE observation_id = ?
                    """,
                    (
                        independent_attempt_count,
                        independent_correct_count,
                        independent_error_count,
                        teacher_corrected_count,
                        evidence_quality,
                        observation_date,
                        observation_id,
                    ),
                )
            else:
                cursor = connection.execute(
                    """
                    INSERT INTO learning_observations(
                        task_id, student_id, subject, knowledge_point_id,
                        observation_date, independent_attempt_count,
                        independent_correct_count, independent_error_count,
                        teacher_corrected_count, evidence_quality
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        student_id,
                        subject,
                        knowledge_point_id,
                        observation_date,
                        independent_attempt_count,
                        independent_correct_count,
                        independent_error_count,
                        teacher_corrected_count,
                        evidence_quality,
                    ),
                )
                observation_id = int(cursor.lastrowid)

            for question_record_id in question_record_ids:
                exists = connection.execute(
                    "SELECT 1 FROM question_records WHERE question_record_id = ?",
                    (question_record_id,),
                ).fetchone()
                if exists:
                    connection.execute(
                        """
                        INSERT INTO learning_observation_questions(
                            observation_id, question_record_id, contribution,
                            evidence_status
                        ) VALUES (?, ?, 'learning_observation',
                                  (SELECT evidence_status FROM question_records
                                    WHERE question_record_id = ?))
                        ON CONFLICT(observation_id, question_record_id) DO NOTHING
                        """,
                        (observation_id, question_record_id, question_record_id),
                    )
        return observation_id

    def record_error(
        self,
        *,
        task_id: str,
        student_id: str,
        subject: str,
        grade: str | None,
        question_record_id: str,
        knowledge_point_id: str,
        knowledge_point_name: str,
        normalized_question_key: str | None,
        error_type: str,
        occurred_at: str,
        was_corrected: bool = False,
    ) -> bool:
        ensure_knowledge_point(
            self.database,
            knowledge_point_id=knowledge_point_id,
            subject=subject,
            name=knowledge_point_name,
            grade=grade,
        )
        with self.database.transaction() as connection:
            existing = connection.execute(
                """
                SELECT occurrence_id FROM error_occurrences
                 WHERE task_id = ? AND question_record_id = ? AND knowledge_point_id = ?
                """,
                (task_id, question_record_id, knowledge_point_id),
            ).fetchone()
            if existing:
                return False
            connection.execute(
                """
                INSERT INTO error_occurrences(
                    student_id, subject, grade, task_id, question_record_id,
                    knowledge_point_id, normalized_question_key, error_type,
                    was_corrected, corrected_at, occurred_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    student_id,
                    subject,
                    grade,
                    task_id,
                    question_record_id,
                    knowledge_point_id,
                    normalized_question_key,
                    error_type,
                    1 if was_corrected else 0,
                    occurred_at if was_corrected else None,
                    occurred_at,
                ),
            )
        return True

    def update_mastery(
        self,
        *,
        student_id: str,
        subject: str,
        knowledge_point_id: str,
        knowledge_point_name: str,
    ) -> dict:
        ensure_knowledge_point(
            self.database,
            knowledge_point_id=knowledge_point_id,
            subject=subject,
            name=knowledge_point_name,
        )
        with self.database.transaction() as connection:
            observations = connection.execute(
                """
                SELECT
                    COALESCE(SUM(independent_attempt_count), 0) AS attempts,
                    COALESCE(SUM(independent_correct_count), 0) AS correct_count,
                    COALESCE(SUM(independent_error_count), 0) AS error_count,
                    COALESCE(SUM(teacher_corrected_count), 0) AS corrected_count,
                    MAX(observation_date) AS last_seen
                FROM learning_observations
                WHERE student_id = ? AND subject = ? AND knowledge_point_id = ?
                """,
                (student_id, subject, knowledge_point_id),
            ).fetchone()

            errors = connection.execute(
                """
                SELECT COUNT(*) AS occurrence_count,
                       SUM(was_corrected) AS corrected_count
                FROM error_occurrences
                WHERE student_id = ? AND subject = ? AND knowledge_point_id = ?
                """,
                (student_id, subject, knowledge_point_id),
            ).fetchone()

            retries = connection.execute(
                """
                SELECT
                    SUM(CASE WHEN qr.independent_retry_status != 'not_retried'
                             THEN 1 ELSE 0 END) AS retry_attempt_count,
                    SUM(CASE WHEN qr.independent_retry_status = 'correct'
                             THEN 1 ELSE 0 END) AS retry_correct_count
                FROM question_records AS qr
                JOIN question_knowledge_points AS qkp
                  ON qkp.question_record_id = qr.question_record_id
                WHERE qr.student_id = ? AND qr.subject = ?
                  AND qkp.knowledge_point_id = ?
                """,
                (student_id, subject, knowledge_point_id),
            ).fetchone()

            attempts = int(observations["attempts"])
            correct_count = int(observations["correct_count"])
            error_count = int(observations["error_count"])
            occurrence_count = int(errors["occurrence_count"])
            corrected_count = int(errors["corrected_count"] or 0)
            retry_attempt_count = int(retries["retry_attempt_count"] or 0)
            retry_correct_count = int(retries["retry_correct_count"] or 0)

            if attempts:
                base_score = correct_count / attempts
            else:
                base_score = 0.0

            effective_attempts = attempts + retry_attempt_count
            effective_correct_count = correct_count + retry_correct_count
            if effective_attempts:
                retry_adjusted_score = effective_correct_count / effective_attempts
            else:
                retry_adjusted_score = base_score

            penalty = min(0.35, error_count * 0.05 + occurrence_count * 0.03)
            mastered_reward = 0.0
            if effective_attempts >= 5 and retry_adjusted_score >= 0.8:
                mastered_reward = min(0.15, retry_adjusted_score * 0.15)
            mastery = max(
                0.0,
                min(1.0, retry_adjusted_score - penalty + mastered_reward),
            )

            if occurrence_count >= 3 and retry_correct_count < 3:
                status = "persistent_weak"
            elif occurrence_count >= 2:
                if retry_correct_count >= 2 and mastery >= 0.75:
                    status = "improving"
                else:
                    status = "repeated_weak"
            elif effective_attempts:
                if mastery >= 0.85 and effective_attempts >= 5:
                    status = "mastered"
                elif mastery >= 0.6:
                    status = "improving"
                elif error_count > 0:
                    status = "provisional_weak"
                else:
                    status = "needs_verification"
            else:
                status = "unobserved"

            rule_source = f"{MASTERY_RULE_VERSION}|attempts={attempts}|errors={error_count}|occurrences={occurrence_count}"
            rule_hash = hashlib.sha256(rule_source.encode("utf-8")).hexdigest()
            now = utc_now()
            connection.execute(
                """
                INSERT INTO knowledge_progress(
                    student_id, subject, knowledge_point_id, mastery_score,
                    mastery_rule_version, mastery_rule_hash, status,
                    occurrence_count, repeated_occurrence_count,
                    independent_attempt_count, independent_correct_count,
                    independent_error_count, first_detected_at, last_seen_at,
                    trend, evidence_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(student_id, subject, knowledge_point_id) DO UPDATE SET
                    mastery_score = excluded.mastery_score,
                    mastery_rule_version = excluded.mastery_rule_version,
                    mastery_rule_hash = excluded.mastery_rule_hash,
                    status = excluded.status,
                    occurrence_count = excluded.occurrence_count,
                    repeated_occurrence_count = excluded.repeated_occurrence_count,
                    independent_attempt_count = excluded.independent_attempt_count,
                    independent_correct_count = excluded.independent_correct_count,
                    independent_error_count = excluded.independent_error_count,
                    last_seen_at = excluded.last_seen_at,
                    trend = excluded.trend,
                    evidence_count = excluded.evidence_count,
                    updated_at = excluded.updated_at
                """,
                (
                    student_id,
                    subject,
                    knowledge_point_id,
                    round(mastery, 4),
                    MASTERY_RULE_VERSION,
                    rule_hash,
                    status,
                    occurrence_count,
                    max(0, occurrence_count - 1),
                    attempts,
                    correct_count,
                    error_count,
                    now,
                    observations["last_seen"],
                    "declining" if error_count > effective_correct_count else "stable",
                    effective_attempts + occurrence_count,
                    now,
                ),
            )
        return {
            "student_id": student_id,
            "subject": subject,
            "knowledge_point_id": knowledge_point_id,
            "mastery_score": round(mastery, 4),
            "status": status,
            "occurrence_count": occurrence_count,
            "independent_attempt_count": attempts,
            "independent_correct_count": correct_count,
            "independent_error_count": error_count,
            "retry_attempt_count": retry_attempt_count,
            "retry_correct_count": retry_correct_count,
        }

    def get_weak_points(self, student_id: str, subject: str) -> list[dict]:
        connection = self.database.connect()
        try:
            rows = connection.execute(
                """
                SELECT kp.name, kp.knowledge_point_id,
                       kp_status.mastery_score, kp_status.status,
                       kp_status.occurrence_count,
                       kp_status.independent_attempt_count,
                       kp_status.independent_error_count,
                       kp_status.last_seen_at
                FROM knowledge_progress AS kp_status
                JOIN knowledge_points AS kp
                  ON kp.knowledge_point_id = kp_status.knowledge_point_id
                WHERE kp_status.student_id = ? AND kp_status.subject = ?
                  AND kp_status.status IN (
                      'provisional_weak', 'repeated_weak',
                      'persistent_weak', 'needs_verification'
                  )
                ORDER BY
                    CASE kp_status.status
                        WHEN 'persistent_weak' THEN 1
                        WHEN 'repeated_weak' THEN 2
                        WHEN 'provisional_weak' THEN 3
                        ELSE 4
                    END,
                    kp_status.mastery_score ASC
                """,
                (student_id, subject),
            ).fetchall()
        finally:
            connection.close()
        return [dict(row) for row in rows]
