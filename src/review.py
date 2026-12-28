from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Iterable

from .db import Database


AGGREGATION_RULE_VERSION = "review-v1"


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_timestamp(value: str | None, *, fallback: str | None = None) -> str:
    """Return an ISO timestamp comparable with task_records.completed_at."""
    text = str(value or "").strip()
    if not text:
        return fallback or utc_timestamp()
    if len(text) == 10:
        return f"{text}T00:00:00+00:00"
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def _placeholders(values: list[str]) -> str:
    return ",".join("?" for _ in values)


def collect_review_questions(connection, task_ids: list[str]) -> list[dict]:
    """Load question records for snapshot tasks together with their primary knowledge point."""
    if not task_ids:
        return []
    marks = _placeholders(task_ids)
    rows = connection.execute(
        f"""
        SELECT qr.question_record_id, qr.task_id, qr.question_number,
               qr.question_text, qr.student_answer_raw, qr.teacher_correction_raw,
               qr.teacher_correction_status, qr.correct_answer, qr.answer_status,
               qr.evidence_status, qr.correction_status, qr.calculation_steps,
               qr.uncertainty_reason, qr.source_image,
               t.source_date, t.completed_at, t.student_id, t.grade, t.subject
        FROM question_records AS qr
        JOIN task_records AS t ON t.task_id = qr.task_id
        WHERE qr.task_id IN ({marks})
        ORDER BY t.completed_at, qr.question_record_id
        """,
        task_ids,
    ).fetchall()
    question_ids = [row["question_record_id"] for row in rows]
    mapping: dict[str, tuple[str, str]] = {}
    if question_ids:
        qmarks = _placeholders(question_ids)
        relations = connection.execute(
            f"""
            SELECT qkp.question_record_id, kp.knowledge_point_id, kp.name
            FROM question_knowledge_points AS qkp
            JOIN knowledge_points AS kp
              ON kp.knowledge_point_id = qkp.knowledge_point_id
            WHERE qkp.question_record_id IN ({qmarks})
            ORDER BY qkp.is_primary DESC, qkp.relation_id
            """,
            question_ids,
        ).fetchall()
        for relation in relations:
            mapping.setdefault(
                relation["question_record_id"],
                (relation["knowledge_point_id"], relation["name"]),
            )
    questions = []
    for row in rows:
        item = dict(row)
        kp = mapping.get(item["question_record_id"])
        item["knowledge_point_id"] = kp[0] if kp else None
        item["knowledge_point_name"] = kp[1] if kp else None
        questions.append(item)
    return questions


def aggregate_knowledge_points(question_rows: Iterable[dict]) -> list[dict]:
    """Aggregate question evidence by knowledge point using deterministic rules."""
    groups: "OrderedDict[str, dict]" = OrderedDict()
    for question in question_rows:
        key = question.get("knowledge_point_id") or "__unclassified__"
        group = groups.get(key)
        if group is None:
            group = {
                "knowledge_point_id": question.get("knowledge_point_id"),
                "knowledge_point_name": question.get("knowledge_point_name") or "综合应用",
                "questions": [],
                "answer_correct": 0,
                "independent_error": 0,
                "uncertain": 0,
                "unanswered": 0,
                "corrected": 0,
                "task_ids": set(),
                "error_task_ids": set(),
                "last_seen_at": None,
            }
            groups[key] = group
        group["questions"].append(question)
        status = question.get("answer_status")
        if status == "correct":
            group["answer_correct"] += 1
        elif status == "incorrect":
            group["independent_error"] += 1
            group["error_task_ids"].add(question.get("task_id"))
        elif status == "uncertain":
            group["uncertain"] += 1
        elif status == "unanswered":
            group["unanswered"] += 1
        correction_status = question.get("teacher_correction_status")
        if (
            question.get("teacher_correction_raw")
            or question.get("correction_status") == "corrected"
            or correction_status not in (None, "", "none", "unclear")
        ):
            group["corrected"] += 1
        if question.get("task_id"):
            group["task_ids"].add(question["task_id"])
        completed_at = question.get("completed_at")
        if completed_at and (
            group["last_seen_at"] is None or completed_at > group["last_seen_at"]
        ):
            group["last_seen_at"] = completed_at

    aggregated = []
    for group in groups.values():
        attempts = len(group["questions"])
        correct = group["answer_correct"]
        errors = group["independent_error"]
        distinct_error_tasks = len(group["error_task_ids"])
        repeated = errors if (errors >= 2 or distinct_error_tasks >= 2) else 0
        if errors >= 3 or distinct_error_tasks >= 3:
            severity = "persistent_weak"
        elif repeated:
            severity = "repeated_weak"
        elif errors > 0:
            severity = "weak"
        elif correct > 0:
            severity = "mastered"
        else:
            severity = "needs_verification"
        if errors > correct:
            trend = "declining"
        elif correct > 0 and errors == 0:
            trend = "improving"
        else:
            trend = "stable"
        group.update(
            {
                "occurrence_count": attempts,
                "independent_error_count": errors,
                "repeated_error_count": repeated,
                "corrected_count": group["corrected"],
                "mastered_count": correct if severity == "mastered" else 0,
                "severity": severity,
                "trend": trend,
                "source_week_count": len(group["task_ids"]),
                "last_seen_at": group["last_seen_at"],
            }
        )
        group["task_ids"] = sorted(x for x in group["task_ids"] if x)
        group["error_task_ids"] = sorted(x for x in group["error_task_ids"] if x)
        aggregated.append(group)
    return aggregated


class ReviewRuntime:
    def __init__(self, database: Database) -> None:
        self.database = database

    def current_profile(self, connection, student_id: str) -> dict | None:
        row = connection.execute(
            """
            SELECT * FROM student_grade_profiles
            WHERE student_id = ?
            ORDER BY is_current DESC, grade_profile_id DESC
            LIMIT 1
            """,
            (student_id,),
        ).fetchone()
        return dict(row) if row else None

    def resolve_period(
        self,
        *,
        student_id: str,
        grade: str,
        subject: str,
        review_type: str,
        period_end: str | None = None,
    ) -> tuple[str, str]:
        """Resolve the review range following the design baseline (§16/§17)."""
        end_value = normalize_timestamp(period_end) if period_end else utc_timestamp()
        if review_type == "monthly":
            end_dt = datetime.fromisoformat(end_value.replace("Z", "+00:00"))
            start_value = end_dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            return start_value.astimezone(timezone.utc).isoformat(timespec="seconds"), end_value

        connection = self.database.connect()
        try:
            profile = self.current_profile(connection, student_id)
            if profile and profile.get("grade_started_at"):
                return normalize_timestamp(profile["grade_started_at"]), end_value
            earliest = connection.execute(
                """
                SELECT MIN(completed_at) AS earliest
                FROM task_records
                WHERE student_id = ? AND grade = ? AND subject = ?
                  AND status = 'completed' AND deleted_at IS NULL
                  AND completed_at IS NOT NULL AND completed_at <= ?
                """,
                (student_id, grade, subject, end_value),
            ).fetchone()
            if earliest and earliest["earliest"]:
                return normalize_timestamp(earliest["earliest"]), end_value
            if profile and profile.get("academic_year"):
                year_text = str(profile["academic_year"])
                parts = [part for part in year_text.replace("—", "-").split("-") if part.strip()]
                try:
                    start_year = int(parts[0].strip())
                except (IndexError, ValueError):
                    start_year = None
                if start_year is not None:
                    semester = str(profile.get("semester") or "上学期")
                    if "下" in semester:
                        return f"{start_year + 1}-02-01T00:00:00+00:00", end_value
                    return f"{start_year}-09-01T00:00:00+00:00", end_value
        finally:
            connection.close()
        return f"{end_value[:10]}T00:00:00+00:00", end_value

    def source_tasks(
        self,
        *,
        student_id: str,
        grade: str,
        subject: str,
        period_end: str,
    ) -> list[dict]:
        connection = self.database.connect()
        try:
            rows = connection.execute(
                """
                SELECT task_id, completed_at, source_file_manifest_hash
                FROM task_records
                WHERE student_id = ? AND grade = ? AND subject = ?
                  AND status = 'completed' AND deleted_at IS NULL
                  AND completed_at <= ?
                ORDER BY completed_at, task_id
                """,
                (student_id, grade, subject, period_end),
            ).fetchall()
        finally:
            connection.close()
        return [dict(row) for row in rows]

    def create_snapshot(
        self,
        *,
        student_id: str,
        grade: str,
        subject: str,
        review_type: str,
        period_start: str,
        period_end: str | None = None,
        academic_year: str | None = None,
        semester: str | None = None,
        textbook_snapshot: dict | None = None,
        force_new: bool = False,
    ) -> dict:
        period_end_value = normalize_timestamp(period_end) if period_end else utc_timestamp()
        period_start_value = normalize_timestamp(period_start)
        rule_source = json.dumps(
            {
                "review_type": review_type,
                "period_start": period_start_value,
                "period_end": period_end_value,
                "rule": AGGREGATION_RULE_VERSION,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        rule_hash = hashlib.sha256(rule_source.encode("utf-8")).hexdigest()

        connection = self.database.connect()
        try:
            rows = connection.execute(
                """
                SELECT task_id, completed_at, source_file_manifest_hash
                FROM task_records
                WHERE student_id = ? AND grade = ? AND subject = ?
                   AND status = 'completed' AND deleted_at IS NULL
                  AND completed_at <= ?
                ORDER BY completed_at, task_id
                """,
                (student_id, grade, subject, period_end_value),
            ).fetchall()
        finally:
            connection.close()

        task_ids = [row["task_id"] for row in rows]
        manifest = hashlib.sha256(
            "|".join(
                f"{row['task_id']}:{row['completed_at']}:{row['source_file_manifest_hash'] or ''}"
                for row in rows
            ).encode("utf-8")
        ).hexdigest()

        review_task_id = "review-" + hashlib.sha256(
            "|".join(
                (
                    student_id,
                    grade,
                    subject,
                    review_type,
                    period_start_value,
                    period_end_value,
                    manifest,
                    rule_hash,
                )
            ).encode("utf-8")
        ).hexdigest()[:20]

        with self.database.transaction(immediate=True) as connection:
            if not force_new:
                existing = connection.execute(
                    """
                    SELECT review_task_id FROM review_tasks
                    WHERE student_id = ? AND grade = ? AND subject = ?
                      AND review_type = ? AND period_start = ?
                      AND source_task_manifest_hash = ?
                      AND aggregation_rule_version = ?
                    ORDER BY batch_no DESC, created_at DESC
                    LIMIT 1
                    """,
                    (
                        student_id,
                        grade,
                        subject,
                        review_type,
                        period_start_value,
                        manifest,
                        AGGREGATION_RULE_VERSION,
                    ),
                ).fetchone()
                if existing:
                    existing_id = existing["review_task_id"]
                    return self._snapshot_payload(connection, existing_id)

            batch_row = connection.execute(
                """
                SELECT COALESCE(MAX(batch_no), 0) + 1 AS next_batch
                FROM review_tasks
                WHERE student_id = ? AND grade = ? AND subject = ?
                  AND review_type = ? AND period_start = ?
                """,
                (student_id, grade, subject, review_type, period_start_value),
            ).fetchone()
            batch_no = int(batch_row["next_batch"]) if batch_row else 1

            # Keep the deterministic ID for the first batch; later batches stay unique.
            if connection.execute(
                "SELECT 1 FROM review_tasks WHERE review_task_id = ?", (review_task_id,)
            ).fetchone():
                review_task_id = "review-" + hashlib.sha256(
                    f"{review_task_id}|batch|{batch_no}|{utc_timestamp()}".encode("utf-8")
                ).hexdigest()[:20]

            now = utc_timestamp()
            question_rows = collect_review_questions(connection, task_ids)
            aggregated = aggregate_knowledge_points(question_rows)
            textbook_text = (
                json.dumps(textbook_snapshot, ensure_ascii=False) if textbook_snapshot else None
            )

            connection.execute(
                """
                INSERT INTO review_tasks(
                    review_task_id, student_id, academic_year, semester, grade,
                    subject, textbook_snapshot, review_type, period_start,
                    period_end, source_task_count, source_question_count,
                    source_task_manifest_hash, aggregation_rule_version,
                    aggregation_rule_hash, status, snapshot_status,
                    batch_no, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          'snapshot_created', 'completed', ?, ?, ?)
                """,
                (
                    review_task_id,
                    student_id,
                    academic_year,
                    semester,
                    grade,
                    subject,
                    textbook_text,
                    review_type,
                    period_start_value,
                    period_end_value,
                    len(task_ids),
                    len(question_rows),
                    manifest,
                    AGGREGATION_RULE_VERSION,
                    rule_hash,
                    batch_no,
                    now,
                    now,
                ),
            )

            snapshot_id = "snapshot-" + review_task_id[7:]
            connection.execute(
                """
                INSERT OR IGNORE INTO review_snapshots(
                    snapshot_id, review_task_id, student_id, grade, subject,
                    textbook_snapshot, source_week_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    review_task_id,
                    student_id,
                    grade,
                    subject,
                    textbook_text,
                    len(task_ids),
                    now,
                ),
            )
            for task_id in task_ids:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO review_snapshot_tasks(
                        snapshot_id, task_id, task_completed_at, included_as, source_hash
                    ) VALUES (?, ?, (
                        SELECT completed_at FROM task_records WHERE task_id = ?
                    ), 'completed_weekend_task', (
                        SELECT source_file_manifest_hash FROM task_records WHERE task_id = ?
                    ))
                    """,
                    (snapshot_id, task_id, task_id, task_id),
                )
            for index, item in enumerate(aggregated, 1):
                kp_id = item.get("knowledge_point_id")
                if kp_id:
                    exists = connection.execute(
                        "SELECT 1 FROM knowledge_points WHERE knowledge_point_id = ?",
                        (kp_id,),
                    ).fetchone()
                    if not exists:
                        kp_id = None
                connection.execute(
                    """
                    INSERT INTO review_snapshots(
                        snapshot_id, review_task_id, student_id, grade, subject,
                        knowledge_point_id, textbook_snapshot, source_week_count,
                        occurrence_count, independent_error_count,
                        repeated_error_count, corrected_count, mastered_count,
                        severity, trend, last_seen_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"{snapshot_id}-kp{index:02d}",
                        review_task_id,
                        student_id,
                        grade,
                        subject,
                        kp_id,
                        textbook_text,
                        item["source_week_count"],
                        item["occurrence_count"],
                        item["independent_error_count"],
                        item["repeated_error_count"],
                        item["corrected_count"],
                        item["mastered_count"],
                        item["severity"],
                        item["trend"],
                        item["last_seen_at"],
                        now,
                    ),
                )
            return self._snapshot_payload(connection, review_task_id)

    def _snapshot_payload(self, connection, review_task_id: str) -> dict:
        task = connection.execute(
            "SELECT * FROM review_tasks WHERE review_task_id = ?", (review_task_id,)
        ).fetchone()
        if not task:
            raise KeyError(f"复习任务不存在: {review_task_id}")
        source_tasks = connection.execute(
            "SELECT task_id, task_completed_at, source_hash "
            "FROM review_snapshot_tasks WHERE snapshot_id = ? ORDER BY task_completed_at, task_id",
            ("snapshot-" + review_task_id[7:],),
        ).fetchall()
        snapshot_id = "snapshot-" + review_task_id[7:]
        stats = connection.execute(
            """
            SELECT rs.knowledge_point_id, kp.name AS knowledge_point_name,
                   rs.source_week_count, rs.occurrence_count,
                   rs.independent_error_count, rs.repeated_error_count,
                   rs.corrected_count, rs.mastered_count, rs.severity,
                   rs.trend, rs.last_seen_at
            FROM review_snapshots AS rs
            LEFT JOIN knowledge_points AS kp
              ON kp.knowledge_point_id = rs.knowledge_point_id
            WHERE rs.review_task_id = ?
              AND rs.snapshot_id LIKE ?
            ORDER BY rs.snapshot_id
            """,
            (review_task_id, snapshot_id + "-kp%"),
        ).fetchall()
        return {
            "review_task_id": task["review_task_id"],
            "snapshot_id": snapshot_id,
            "student_id": task["student_id"],
            "grade": task["grade"],
            "subject": task["subject"],
            "review_type": task["review_type"],
            "period_start": task["period_start"],
            "period_end": task["period_end"],
            "status": task["status"],
            "batch_no": task["batch_no"],
            "source_task_count": task["source_task_count"],
            "source_question_count": task["source_question_count"],
            "source_task_manifest_hash": task["source_task_manifest_hash"],
            "aggregation_rule_version": task["aggregation_rule_version"],
            "aggregation_rule_hash": task["aggregation_rule_hash"],
            "source_tasks": [dict(row) for row in source_tasks],
            "knowledge_points": [dict(row) for row in stats],
        }

    def get_review_snapshot(self, review_task_id: str) -> dict:
        connection = self.database.connect()
        try:
            return self._snapshot_payload(connection, review_task_id)
        finally:
            connection.close()
