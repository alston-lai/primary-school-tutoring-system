from __future__ import annotations

import hashlib
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .db import Database


def create_backup(database: Database, backup_dir: str | Path) -> dict:
    source = Path(database.path)
    target_dir = Path(backup_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = target_dir / f"learning-{stamp}.db"
    if target.exists():
        raise FileExistsError(str(target))
    shutil.copy2(source, target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    return {
        "backup_path": str(target),
        "sha256": digest,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def restore_backup(database: Database, backup_path: str | Path) -> dict:
    source = Path(backup_path)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    target = Path(database.path)
    target.parent.mkdir(parents=True, exist_ok=True)
    safety = target.with_suffix(".db.restore-backup")
    if target.exists():
        shutil.copy2(target, safety)
    shutil.copy2(source, target)
    return {
        "restored_database": str(target),
        "safety_backup": str(safety) if safety.exists() else None,
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
    }
