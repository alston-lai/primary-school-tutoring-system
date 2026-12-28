from __future__ import annotations

import shutil
from pathlib import Path


ALLOWED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


class WorkspaceError(RuntimeError):
    pass


class Workspace:
    def __init__(self, workspace_root: Path) -> None:
        self.root = Path(workspace_root)

    def resolve_task_folder(
        self,
        *,
        student_name: str,
        grade: str,
        subject: str,
        date_name: str,
        completed: bool = False,
    ) -> Path:
        base = self.root / ("已完成" if completed else "")
        if completed:
            base = base / grade / subject / date_name
        else:
            base = self.root / grade / subject / date_name
        if not base.exists():
            return base
        return base

    def scan_source_folder(self, folder: Path, max_files: int = 20) -> list[Path]:
        folder = Path(folder)
        if not folder.exists():
            raise WorkspaceError(f"目录不存在: {folder}")
        if not folder.is_dir():
            raise WorkspaceError(f"不是目录: {folder}")
        files = [
            item
            for item in sorted(folder.iterdir(), key=lambda item: item.name)
            if item.is_file() and item.suffix.lower() in ALLOWED_IMAGE_SUFFIXES
        ]
        if not files:
            raise WorkspaceError(f"目录为空或没有支持的图片: {folder}")
        if len(files) > max_files:
            raise WorkspaceError(f"图片数量超过上限 {max_files}: {folder}")
        return files

    def create_staging_folder(self, task_id: str) -> Path:
        folder = self.root / "暂存" / task_id
        folder.mkdir(parents=True, exist_ok=False)
        return folder

    def archive_folder(self, source: Path, destination: Path) -> Path:
        source = Path(source)
        destination = Path(destination)
        if not source.exists():
            raise WorkspaceError(f"待归档目录不存在: {source}")
        if destination.exists():
            index = 2
            candidate = destination.parent / f"{destination.name}_{index}"
            while candidate.exists():
                index += 1
                candidate = destination.parent / f"{destination.name}_{index}"
            destination = candidate
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        return destination
