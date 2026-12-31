from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from uuid import uuid4

from .db import Database


PROCESSING_STAGES = (
    "pending",
    "processing",
    "inputs_validated",
    "vision_completed",
    "verification_completed",
    "analysis_saved",
    "material_generated",
    "docx_created",
    "pdf_exporting",
    "pdf_generated",
    "docx_generated",
    "completed",
)

TERMINAL_FAILURE_STAGES = {"failed", "cancelled"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def calculate_file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def calculate_manifest_hash(paths: Iterable[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted((Path(item) for item in paths), key=lambda item: item.as_posix()):
        digest.update(path.name.encode("utf-8"))
        digest.update(calculate_file_hash(path).encode("ascii"))
    return digest.hexdigest()


def calculate_idempotency_key(
    *,
    student_id: str,
    grade_profile_id: str,
    subject: str,
    source_date: str,
    source_file_manifest_hash: str,
    processing_config_hash: str,
    model_config_revision: str,
) -> str:
    identity = "|".join(
        (
            student_id,
            grade_profile_id,
            subject,
            source_date,
            source_file_manifest_hash,
            processing_config_hash,
            model_config_revision,
        )
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def weekly_pdf_path(task: dict, *, personalized: bool) -> Path:
    ending = "_个性化" if personalized else ""
    return Path(task["source_folder"]) / f"周末补习教材_{task['grade'] or '学生'}_{task['subject']}{ending}.pdf"


def weekly_docx_path(task: dict, *, personalized: bool) -> Path:
    ending = "_个性化" if personalized else ""
    return Path(task["source_folder"]) / f"周末补习教材_{task['grade'] or '学生'}_{task['subject']}{ending}.docx"


class TaskRuntime:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create_task(
        self,
        *,
        student_id: str,
        grade_profile_id: str,
        subject: str,
        source_date: str,
        source_folder: str,
        source_files: Iterable[Path],
        processing_config_hash: str = "m1-default",
        model_config_revision: str = "m1-default",
        academic_year: str | None = None,
        semester: str | None = None,
        grade: str | None = None,
        textbook_snapshot: dict | None = None,
    ) -> tuple[str, bool]:
        files = [Path(item) for item in source_files]
        missing = [str(item) for item in files if not item.is_file()]
        if missing:
            raise FileNotFoundError("源文件不存在: " + ", ".join(missing))

        from .manual_review_document import find_manual_review_document
        manual_document = find_manual_review_document(source_folder)
        if manual_document:
            document_hash = calculate_file_hash(manual_document)
            processing_config_hash = f"{processing_config_hash}:human-review:{document_hash}"

        manifest_hash = calculate_manifest_hash(files)
        idempotency_key = calculate_idempotency_key(
            student_id=student_id,
            grade_profile_id=grade_profile_id,
            subject=subject,
            source_date=source_date,
            source_file_manifest_hash=manifest_hash,
            processing_config_hash=processing_config_hash,
            model_config_revision=model_config_revision,
        )

        with self.database.transaction(immediate=True) as connection:
            row = connection.execute(
                "SELECT task_id FROM task_records WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if row:
                connection.execute(
                    "INSERT INTO audit_events(task_id, event_type, detail) "
                    "VALUES (?, 'task_reused', ?)",
                    (row["task_id"], json.dumps({"idempotency_key": idempotency_key}, ensure_ascii=False)),
                )
                return row["task_id"], False

            task_id = "task-" + idempotency_key[:16]
            if connection.execute("SELECT 1 FROM task_records WHERE task_id = ?", (task_id,)).fetchone():
                task_id = "task-" + uuid4().hex[:16]
            now = utc_now()
            connection.execute(
                """
                INSERT INTO task_records (
                    task_id, idempotency_key, student_id, academic_year, semester,
                    grade, subject, textbook_snapshot, source_date, source_folder,
                    source_file_manifest_hash, processing_config_hash,
                    model_config_revision, status, processing_status,
                    archive_status, image_total, image_current,
                    started_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending',
                          'pending', 'archive_pending', ?, 0, ?, ?, ?)
                """,
                (
                    task_id,
                    idempotency_key,
                    student_id,
                    academic_year,
                    semester,
                    grade,
                    subject,
                    json.dumps(textbook_snapshot, ensure_ascii=False) if textbook_snapshot else None,
                    source_date,
                    source_folder,
                    manifest_hash,
                    processing_config_hash,
                    model_config_revision,
                    len(files),
                    None,
                    now,
                    now,
                ),
            )
            connection.execute(
                "INSERT INTO audit_events(task_id, event_type, detail) "
                "VALUES (?, 'task_created', ?)",
                (
                    task_id,
                    json.dumps(
                        {"source_file_count": len(files), "manifest_hash": manifest_hash},
                        ensure_ascii=False,
                    ),
                ),
            )
        return task_id, True

    def delete_task(self, task_id: str) -> bool:
        now = utc_now()
        with self.database.transaction() as connection:
            result = connection.execute(
                """
                UPDATE task_records
                   SET status = CASE WHEN status IN ('pending', 'processing') THEN 'cancelled' ELSE status END,
                       processing_status = CASE WHEN status IN ('pending', 'processing')
                                                THEN 'cancelled' ELSE processing_status END,
                       deleted_at = ?, updated_at = ?, idempotency_key = 'deleted:' || task_id
                 WHERE task_id = ? AND deleted_at IS NULL
                """,
                (now, now, task_id),
            )
            if not result.rowcount:
                return False
            connection.execute(
                "INSERT INTO audit_events(task_id, event_type) VALUES (?, 'task_deleted')",
                (task_id,),
            )
        return True

    def transition(
        self, task_id: str, stage: str, detail: str | None = None, *,
        pdf_path: Path | None = None, docx_path: Path | None = None,
    ) -> None:
        if stage not in PROCESSING_STAGES and stage not in TERMINAL_FAILURE_STAGES:
            raise ValueError(f"未知任务阶段: {stage}")

        status = "failed" if stage == "failed" else ("cancelled" if stage == "cancelled" else ("completed" if stage == "completed" else "processing"))
        now = utc_now()
        with self.database.transaction() as connection:
            result = connection.execute(
                """
                UPDATE task_records
                   SET status = ?, processing_status = ?, updated_at = ?,
                       pdf_path = COALESCE(?, pdf_path),
                       docx_path = COALESCE(?, docx_path),
                       started_at = CASE WHEN ? = 'processing'
                                         THEN COALESCE(started_at, ?) ELSE started_at END,
                       completed_at = CASE WHEN ? = 'completed' THEN COALESCE(completed_at, ?) ELSE completed_at END,
                       image_current = CASE WHEN ? = 'completed'
                                             THEN image_total ELSE image_current END
                 WHERE task_id = ? AND deleted_at IS NULL
                """,
                (
                    status, stage, now, str(pdf_path) if pdf_path else None,
                    str(docx_path) if docx_path else None,
                    stage, now, stage, now, stage, task_id,
                ),
            )
            if not result.rowcount:
                raise KeyError(f"任务不存在: {task_id}")
            connection.execute(
                "INSERT INTO audit_events(task_id, event_type, detail) "
                "VALUES (?, 'task_transition', ?)",
                (
                    task_id,
                    json.dumps({"stage": stage, "detail": detail}, ensure_ascii=False)
                    if detail
                    else json.dumps({"stage": stage}, ensure_ascii=False),
                ),
            )

    def set_error(self, task_id: str, step: str, code: str, message: str) -> None:
        now = utc_now()
        with self.database.transaction() as connection:
            result = connection.execute(
                """
                UPDATE task_records
                   SET status = 'failed', processing_status = 'failed',
                       processing_error = ?, error_step = ?, updated_at = ?
                 WHERE task_id = ? AND deleted_at IS NULL
                """,
                (json.dumps({"code": code, "message": message}, ensure_ascii=False), step, now, task_id),
            )
            if not result.rowcount:
                return
            connection.execute(
                "INSERT INTO audit_events(task_id, event_type, detail) "
                "VALUES (?, 'task_error', ?)",
                (
                    task_id,
                    json.dumps({"step": step, "code": code, "message": message}, ensure_ascii=False),
                ),
            )

    def set_image_progress(self, task_id: str, current: int, total: int | None = None) -> dict:
        if current < 0:
            raise ValueError("图片进度不能小于0")
        now = utc_now()
        with self.database.transaction(immediate=True) as connection:
            row = connection.execute(
                "SELECT image_total FROM task_records WHERE task_id = ? AND deleted_at IS NULL", (task_id,)
            ).fetchone()
            if not row:
                raise KeyError(f"任务不存在: {task_id}")
            image_total = int(total) if total is not None else int(row["image_total"])
            if image_total < 0:
                raise ValueError("图片总数不能小于0")
            image_current = min(current, image_total) if image_total else 0
            connection.execute(
                """
                UPDATE task_records
                   SET image_total = ?, image_current = ?, updated_at = ?
                 WHERE task_id = ?
                """,
                (
                    image_total,
                    image_current,
                    now,
                    task_id,
                ),
            )
            connection.execute(
                "INSERT INTO audit_events(task_id, event_type, detail) "
                "VALUES (?, 'image_progress', ?)",
                (
                    task_id,
                    json.dumps(
                        {"image_current": image_current, "image_total": image_total},
                        ensure_ascii=False,
                    ),
                ),
            )
        return {"image_current": image_current, "image_total": image_total}

    def set_archive_status(
        self,
        task_id: str,
        status: str,
        detail: str | None = None,
        *,
        source_folder: str | Path | None = None,
        pdf_path: str | Path | None = None,
        docx_path: str | Path | None = None,
    ) -> None:
        if status not in {"archive_pending", "archive_completed", "archive_failed", "archive_skipped"}:
            raise ValueError(f"未知归档状态: {status}")
        now = utc_now()
        archive_error = detail if status == "archive_failed" else None
        with self.database.transaction() as connection:
            result = connection.execute(
                """
                UPDATE task_records
                   SET archive_status = ?, archive_error = ?, updated_at = ?,
                       source_folder = COALESCE(?, source_folder),
                       pdf_path = COALESCE(?, pdf_path),
                       docx_path = COALESCE(?, docx_path)
                 WHERE task_id = ? AND deleted_at IS NULL
                """,
                (
                    status,
                    archive_error,
                    now,
                    str(source_folder) if source_folder is not None else None,
                    str(pdf_path) if pdf_path is not None else None,
                    str(docx_path) if docx_path is not None else None,
                    task_id,
                ),
            )
            if not result.rowcount:
                raise KeyError(f"任务不存在: {task_id}")
            audit_detail = {"status": status, "detail": detail}
            if source_folder is not None:
                audit_detail["source_folder"] = str(source_folder)
            if pdf_path is not None:
                audit_detail["pdf_path"] = str(pdf_path)
            if docx_path is not None:
                audit_detail["docx_path"] = str(docx_path)
            connection.execute(
                "INSERT INTO audit_events(task_id, event_type, detail) "
                "VALUES (?, 'archive_status', ?)",
                (task_id, json.dumps(audit_detail, ensure_ascii=False)),
            )

    def get_task(self, task_id: str) -> dict | None:
        connection = self.database.connect()
        try:
            row = connection.execute(
                "SELECT * FROM task_records WHERE task_id = ? AND deleted_at IS NULL", (task_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            connection.close()
