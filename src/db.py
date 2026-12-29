from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import DATABASE_PATH


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS students (
    student_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL UNIQUE,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS student_grade_profiles (
    grade_profile_id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id TEXT NOT NULL,
    academic_year TEXT NOT NULL,
    semester TEXT NOT NULL,
    grade TEXT NOT NULL,
    grade_started_at TEXT,
    grade_ended_at TEXT,
    is_current INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(student_id, academic_year, semester),
    FOREIGN KEY(student_id) REFERENCES students(student_id)
);

CREATE TABLE IF NOT EXISTS textbook_versions (
    textbook_version_id TEXT PRIMARY KEY,
    publisher TEXT,
    edition_name TEXT,
    curriculum_standard TEXT,
    region TEXT,
    grade TEXT,
    semester TEXT,
    subject TEXT,
    textbook_name TEXT,
    textbook_code TEXT,
    publication_year INTEGER,
    official_url TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS student_subject_textbooks (
    student_subject_textbook_id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id TEXT NOT NULL,
    academic_year TEXT NOT NULL,
    semester TEXT NOT NULL,
    grade_profile_id INTEGER NOT NULL,
    subject TEXT NOT NULL,
    textbook_version_id TEXT NOT NULL,
    effective_started_at TEXT,
    effective_ended_at TEXT,
    is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(student_id, academic_year, semester, subject),
    FOREIGN KEY(student_id) REFERENCES students(student_id),
    FOREIGN KEY(grade_profile_id) REFERENCES student_grade_profiles(grade_profile_id),
    FOREIGN KEY(textbook_version_id) REFERENCES textbook_versions(textbook_version_id)
);

CREATE TABLE IF NOT EXISTS task_records (
    task_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    student_id TEXT NOT NULL,
    academic_year TEXT,
    semester TEXT,
    grade TEXT,
    subject TEXT,
    textbook_snapshot TEXT,
    source_date TEXT,
    source_folder TEXT,
    input_hash TEXT,
    source_file_manifest_hash TEXT,
    processing_config_hash TEXT,
    model_config_revision TEXT,
    status TEXT NOT NULL,
    processing_status TEXT,
    archive_status TEXT NOT NULL DEFAULT 'archive_pending',
    processing_error TEXT,
    archive_error TEXT,
    docx_path TEXT,
    pdf_path TEXT,
    error_step TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    image_total INTEGER NOT NULL DEFAULT 0,
    image_current INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    completed_at TEXT,
    deleted_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(student_id) REFERENCES students(student_id)
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    event_type TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(task_id) REFERENCES task_records(task_id)
);

CREATE TABLE IF NOT EXISTS knowledge_points (
    knowledge_point_id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    grade TEXT,
    semester TEXT,
    textbook_snapshot TEXT,
    name TEXT NOT NULL,
    aliases TEXT,
    parent_knowledge_point_id TEXT,
    curriculum_code TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS question_records (
    question_record_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    grade TEXT,
    subject TEXT,
    textbook_snapshot TEXT,
    question_number TEXT,
    question_text TEXT,
    student_answer_raw TEXT,
    teacher_correction_raw TEXT,
    teacher_correction_status TEXT,
    independent_retry_answer TEXT,
    independent_retry_status TEXT,
    correct_answer TEXT,
    answer_status TEXT NOT NULL,
    evidence_status TEXT NOT NULL,
    correction_status TEXT,
    calculation_steps TEXT,
    source_image TEXT,
    image_hash TEXT,
    confidence REAL,
    uncertainty_reason TEXT,
    verification_source TEXT,
    verification_rule_version TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(task_id) REFERENCES task_records(task_id),
    FOREIGN KEY(student_id) REFERENCES students(student_id)
);

CREATE TABLE IF NOT EXISTS question_knowledge_points (
    relation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_record_id TEXT NOT NULL,
    knowledge_point_id TEXT NOT NULL,
    confidence REAL,
    source TEXT,
    is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(question_record_id, knowledge_point_id),
    FOREIGN KEY(question_record_id) REFERENCES question_records(question_record_id),
    FOREIGN KEY(knowledge_point_id) REFERENCES knowledge_points(knowledge_point_id)
);

CREATE TABLE IF NOT EXISTS vision_cache (
    cache_id TEXT PRIMARY KEY,
    image_hash TEXT NOT NULL,
    preprocessing_version TEXT NOT NULL,
    model_id TEXT NOT NULL,
    model_config_hash TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    region_hash TEXT,
    recognition_status TEXT,
    parsed_json TEXT,
    evidence_status TEXT,
    verification_status TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_used_at TEXT,
    use_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE(image_hash, preprocessing_version, model_id, model_config_hash,
           prompt_version, schema_version, region_hash)
);

CREATE TABLE IF NOT EXISTS model_usage_logs (
    usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    step TEXT,
    provider TEXT,
    model_id TEXT,
    prompt_version TEXT,
    image_hash TEXT,
    temperature REAL,
    max_tokens INTEGER,
    requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    latency_seconds REAL,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    total_tokens INTEGER,
    finish_reason TEXT,
    raw_response_hash TEXT,
    fallback_used INTEGER NOT NULL DEFAULT 0 CHECK (fallback_used IN (0, 1)),
    error_code TEXT,
    FOREIGN KEY(task_id) REFERENCES task_records(task_id)
);

CREATE TABLE IF NOT EXISTS review_tasks (
    review_task_id TEXT PRIMARY KEY,
    student_id TEXT NOT NULL,
    academic_year TEXT,
    semester TEXT,
    grade TEXT,
    subject TEXT,
    textbook_snapshot TEXT,
    review_type TEXT NOT NULL CHECK (review_type IN ('weekly','monthly','midterm','final','annual')),
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    source_task_count INTEGER NOT NULL DEFAULT 0,
    source_question_count INTEGER NOT NULL DEFAULT 0,
    source_task_manifest_hash TEXT,
    aggregation_rule_version TEXT,
    aggregation_rule_hash TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    snapshot_status TEXT,
    pdf_path TEXT,
    docx_path TEXT,
    error_message TEXT,
    batch_no INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT,
    UNIQUE(student_id, grade, subject, review_type, period_start, period_end, batch_no),
    FOREIGN KEY(student_id) REFERENCES students(student_id)
);

CREATE TABLE IF NOT EXISTS review_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    review_task_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    grade TEXT,
    subject TEXT,
    knowledge_point_id TEXT,
    textbook_snapshot TEXT,
    source_week_count INTEGER NOT NULL DEFAULT 0,
    occurrence_count INTEGER NOT NULL DEFAULT 0,
    independent_error_count INTEGER NOT NULL DEFAULT 0,
    repeated_error_count INTEGER NOT NULL DEFAULT 0,
    corrected_count INTEGER NOT NULL DEFAULT 0,
    mastered_count INTEGER NOT NULL DEFAULT 0,
    severity TEXT,
    trend TEXT,
    last_seen_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(review_task_id) REFERENCES review_tasks(review_task_id),
    FOREIGN KEY(student_id) REFERENCES students(student_id),
    FOREIGN KEY(knowledge_point_id) REFERENCES knowledge_points(knowledge_point_id)
);

CREATE TABLE IF NOT EXISTS review_snapshot_tasks (
    snapshot_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    task_completed_at TEXT,
    included_as TEXT,
    source_hash TEXT,
    PRIMARY KEY(snapshot_id, task_id),
    FOREIGN KEY(snapshot_id) REFERENCES review_snapshots(snapshot_id),
    FOREIGN KEY(task_id) REFERENCES task_records(task_id)
);

CREATE TABLE IF NOT EXISTS learning_observations (
    observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    student_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    knowledge_point_id TEXT NOT NULL,
    observation_date TEXT NOT NULL,
    independent_attempt_count INTEGER NOT NULL DEFAULT 0,
    independent_correct_count INTEGER NOT NULL DEFAULT 0,
    independent_error_count INTEGER NOT NULL DEFAULT 0,
    teacher_corrected_count INTEGER NOT NULL DEFAULT 0,
    evidence_quality TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(task_id, student_id, subject, knowledge_point_id),
    FOREIGN KEY(task_id) REFERENCES task_records(task_id),
    FOREIGN KEY(student_id) REFERENCES students(student_id),
    FOREIGN KEY(knowledge_point_id) REFERENCES knowledge_points(knowledge_point_id)
);

CREATE TABLE IF NOT EXISTS learning_observation_questions (
    observation_id INTEGER NOT NULL,
    question_record_id TEXT NOT NULL,
    contribution TEXT,
    evidence_status TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(observation_id, question_record_id),
    FOREIGN KEY(observation_id) REFERENCES learning_observations(observation_id),
    FOREIGN KEY(question_record_id) REFERENCES question_records(question_record_id)
);

CREATE TABLE IF NOT EXISTS knowledge_progress (
    progress_id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    knowledge_point_id TEXT NOT NULL,
    mastery_score REAL NOT NULL DEFAULT 0 CHECK (mastery_score BETWEEN 0 AND 1),
    mastery_rule_version TEXT NOT NULL DEFAULT 'mastery-v1',
    mastery_rule_hash TEXT,
    status TEXT NOT NULL DEFAULT 'unobserved',
    occurrence_count INTEGER NOT NULL DEFAULT 0,
    repeated_occurrence_count INTEGER NOT NULL DEFAULT 0,
    independent_attempt_count INTEGER NOT NULL DEFAULT 0,
    independent_correct_count INTEGER NOT NULL DEFAULT 0,
    independent_error_count INTEGER NOT NULL DEFAULT 0,
    first_detected_at TEXT,
    last_seen_at TEXT,
    last_error_at TEXT,
    last_correct_at TEXT,
    trend TEXT,
    evidence_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(student_id, subject, knowledge_point_id),
    FOREIGN KEY(student_id) REFERENCES students(student_id),
    FOREIGN KEY(knowledge_point_id) REFERENCES knowledge_points(knowledge_point_id)
);

CREATE TABLE IF NOT EXISTS error_occurrences (
    occurrence_id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    grade TEXT,
    task_id TEXT NOT NULL,
    question_record_id TEXT NOT NULL,
    knowledge_point_id TEXT NOT NULL,
    normalized_question_key TEXT,
    error_type TEXT,
    was_corrected INTEGER NOT NULL DEFAULT 0 CHECK (was_corrected IN (0, 1)),
    corrected_at TEXT,
    independent_retry_count INTEGER NOT NULL DEFAULT 0,
    independent_retry_correct_count INTEGER NOT NULL DEFAULT 0,
    occurred_at TEXT NOT NULL,
    UNIQUE(task_id, question_record_id, knowledge_point_id),
    FOREIGN KEY(student_id) REFERENCES students(student_id),
    FOREIGN KEY(task_id) REFERENCES task_records(task_id),
    FOREIGN KEY(question_record_id) REFERENCES question_records(question_record_id),
    FOREIGN KEY(knowledge_point_id) REFERENCES knowledge_points(knowledge_point_id)
);

CREATE INDEX IF NOT EXISTS idx_task_records_lookup
    ON task_records(student_id, grade, subject, status, completed_at);
CREATE INDEX IF NOT EXISTS idx_grade_profiles_lookup
    ON student_grade_profiles(student_id, is_current);
CREATE INDEX IF NOT EXISTS idx_subject_textbooks_lookup
    ON student_subject_textbooks(student_id, subject, is_current);
CREATE INDEX IF NOT EXISTS idx_question_records_lookup
    ON question_records(task_id, student_id, subject);
CREATE INDEX IF NOT EXISTS idx_observations_lookup
    ON learning_observations(student_id, subject, observation_date);
CREATE INDEX IF NOT EXISTS idx_knowledge_progress_lookup
    ON knowledge_progress(student_id, subject, knowledge_point_id);
CREATE INDEX IF NOT EXISTS idx_error_occurrences_lookup
    ON error_occurrences(student_id, subject, knowledge_point_id, occurred_at);
"""


class Database:
    def __init__(self, path: str | Path = DATABASE_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def initialize(self) -> None:
        connection = self.connect()
        try:
            connection.executescript(SCHEMA_SQL)
            existing_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(task_records)").fetchall()
            }
            if "image_total" not in existing_columns:
                connection.execute(
                    "ALTER TABLE task_records ADD COLUMN image_total INTEGER NOT NULL DEFAULT 0"
                )
            if "image_current" not in existing_columns:
                connection.execute(
                    "ALTER TABLE task_records ADD COLUMN image_current INTEGER NOT NULL DEFAULT 0"
                )
            if "deleted_at" not in existing_columns:
                connection.execute("ALTER TABLE task_records ADD COLUMN deleted_at TEXT")
            if "docx_path" not in existing_columns:
                connection.execute("ALTER TABLE task_records ADD COLUMN docx_path TEXT")
            question_columns = {row["name"] for row in connection.execute(
                "PRAGMA table_info(question_records)").fetchall()}
            if "analysis_status" not in question_columns:
                connection.execute("ALTER TABLE question_records ADD COLUMN analysis_status TEXT NOT NULL DEFAULT 'unreviewed'")
            if "evidence_payload" not in question_columns:
                connection.execute("ALTER TABLE question_records ADD COLUMN evidence_payload TEXT NOT NULL DEFAULT '{}'")
            review_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(review_tasks)").fetchall()
            }
            if "docx_path" not in review_columns:
                connection.execute("ALTER TABLE review_tasks ADD COLUMN docx_path TEXT")
            if "error_message" not in review_columns:
                connection.execute("ALTER TABLE review_tasks ADD COLUMN error_message TEXT")
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version) VALUES (1)"
            )
            connection.execute(
                "INSERT OR IGNORE INTO students(student_id, display_name) "
                "VALUES ('S001', '哥哥'), ('S002', '妹妹')"
            )
            connection.commit()
        finally:
            connection.close()

    def record_model_usage(self, record: dict) -> None:
        task_id = record.get("task_id")
        if task_id:
            check = self.connect()
            try:
                exists = check.execute("SELECT 1 FROM task_records WHERE task_id = ?", (task_id,)).fetchone()
            finally:
                check.close()
            if not exists:
                task_id = None
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO model_usage_logs(
                    task_id, step, provider, model_id, prompt_version, image_hash,
                    temperature, max_tokens, latency_seconds, prompt_tokens,
                    completion_tokens, total_tokens, finish_reason,
                    raw_response_hash, fallback_used, error_code
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id, record.get("step"), record.get("provider"), record.get("model_id"),
                    record.get("prompt_version"), record.get("image_hash"), record.get("temperature"),
                    record.get("max_tokens"), record.get("latency_seconds"), record.get("prompt_tokens"),
                    record.get("completion_tokens"), record.get("total_tokens"),
                    record.get("finish_reason"), record.get("raw_response_hash"),
                    int(record.get("fallback_used") or 0), record.get("error_code"),
                ),
            )

    def usage_for_task(self, task_id: str) -> dict:
        connection = self.connect()
        try:
            row = connection.execute(
                """
                SELECT COUNT(*) AS calls,
                       COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                       COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                       COALESCE(SUM(total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(CASE WHEN fallback_used = 1 THEN 1 ELSE 0 END), 0) AS fallback_calls,
                       COALESCE(SUM(CASE WHEN error_code IS NOT NULL THEN 1 ELSE 0 END), 0) AS error_calls
                FROM model_usage_logs WHERE task_id = ?
                """,
                (task_id,),
            ).fetchone()
            by_step = connection.execute(
                "SELECT step, provider, model_id, COUNT(*) AS calls, "
                "COALESCE(SUM(total_tokens),0) AS total_tokens "
                "FROM model_usage_logs WHERE task_id = ? GROUP BY step, provider, model_id "
                "ORDER BY step",
                (task_id,),
            ).fetchall()
            return {**dict(row), "by_step": [dict(item) for item in by_step]}
        finally:
            connection.close()

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
