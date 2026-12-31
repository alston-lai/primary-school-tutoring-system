from __future__ import annotations

from pathlib import Path

from .config import HOMEWORK_WORKSPACE_ROOT
from .logging_module import application_logger
from .tasks import TaskRuntime
from .workspace import Workspace


def archive_task_source(
    runtime: TaskRuntime,
    task_id: str,
    *,
    workspace_root: str | Path | None = None,
) -> dict:
    """Move a completed task's source folder into ``已完成/年级/学科/日期``.

    Archiving is a separate, best-effort step after core processing completes:
    failures are recorded in ``archive_status`` / ``archive_error`` and never
    change the task's completed core status.
    """
    task = runtime.get_task(task_id)
    if not task:
        raise KeyError(f"任务不存在: {task_id}")
    if task["status"] != "completed":
        raise ValueError("任务尚未完成，不能归档")
    if task["archive_status"] == "archive_completed":
        return {
            "status": "archive_completed",
            "already": True,
            "source_folder": task["source_folder"],
            "pdf_path": task.get("pdf_path"),
            "docx_path": task.get("docx_path"),
        }

    root = Path(workspace_root) if workspace_root is not None else HOMEWORK_WORKSPACE_ROOT
    root_resolved = root.resolve()
    source_text = task["source_folder"]
    if not source_text:
        detail = "任务没有源目录"
        runtime.set_archive_status(task_id, "archive_skipped", detail)
        application_logger.info("任务归档跳过：task_id=%s，原因=%s", task_id, detail)
        return {"status": "archive_skipped", "detail": detail}

    source = Path(source_text)
    source_resolved = source.resolve()
    completed_root = (root_resolved / "已完成").resolve()
    if source_resolved != root_resolved and not source_resolved.is_relative_to(root_resolved):
        detail = f"源目录不在资料目录内: {source}"
        runtime.set_archive_status(task_id, "archive_skipped", detail)
        application_logger.info("任务归档跳过：task_id=%s，原因=%s", task_id, detail)
        return {"status": "archive_skipped", "detail": detail}
    if source_resolved == root_resolved or source_resolved.is_relative_to(completed_root):
        detail = f"源目录无需归档: {source}"
        runtime.set_archive_status(task_id, "archive_skipped", detail)
        application_logger.info("任务归档跳过：task_id=%s，原因=%s", task_id, detail)
        return {"status": "archive_skipped", "detail": detail}
    if not source.is_dir():
        detail = f"待归档目录不存在: {source}"
        runtime.set_archive_status(task_id, "archive_failed", detail)
        application_logger.error("任务归档失败：task_id=%s，错误=%s", task_id, detail)
        return {"status": "archive_failed", "error": detail}

    workspace = Workspace(root)
    # 归档后的日期目录必须沿用源目录本身的名称，而不是任务里记录的 source_date，
    # 避免源目录为「1 月 1 日」却归档成「12 月 25 日」。
    destination = workspace.resolve_task_folder(
        student_name=str(task["student_id"]),
        grade=task["grade"] or "未分年级",
        subject=task["subject"] or "未分学科",
        date_name=source.name,
        completed=True,
    )
    try:
        destination = workspace.archive_folder(source, destination)
    except Exception as exc:
        detail = str(exc)
        runtime.set_archive_status(task_id, "archive_failed", detail)
        application_logger.error(
            "任务归档失败：task_id=%s，错误=%s",
            task_id,
            detail,
        )
        return {"status": "archive_failed", "error": detail}

    archived_pdf: Path | None = None
    if task.get("pdf_path"):
        original_pdf = Path(task["pdf_path"])
        candidate = destination / original_pdf.name
        if candidate.is_file():
            archived_pdf = candidate
    archived_docx: Path | None = None
    if task.get("docx_path"):
        original_docx = Path(task["docx_path"])
        candidate = destination / original_docx.name
        if candidate.is_file():
            archived_docx = candidate
    runtime.set_archive_status(
        task_id,
        "archive_completed",
        f"已归档到: {destination}",
        source_folder=destination,
        pdf_path=archived_pdf,
        docx_path=archived_docx,
    )
    application_logger.info(
        "任务归档完成：task_id=%s，目标目录=%s",
        task_id,
        destination,
    )
    return {
        "status": "archive_completed",
        "already": False,
        "source_folder": str(destination),
        "pdf_path": str(archived_pdf) if archived_pdf else task.get("pdf_path"),
        "docx_path": str(archived_docx) if archived_docx else task.get("docx_path"),
    }
