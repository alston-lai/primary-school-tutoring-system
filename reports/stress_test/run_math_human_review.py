"""Re-run a human-reviewed page without changing production DB or originals."""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.db import Database
from src.task_runner import TaskExecutor
from src.tasks import TaskRuntime


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vision-cache-from", type=Path)
    parser.add_argument("--case", choices=("math", "chinese", "english"), default="math")
    args = parser.parse_args()
    settings = {
        "math": ("三年级", "数学", ["单元自评.jpg"], "S002", "4"),
        "chinese": ("四年级", "语文", ["U8 练习 1.jpg"], "S001", "1"),
        "english": ("四年级", "英语", ["U7 单元测试 1.jpg", "U7 单元测试 2.jpg", "翻译 1.jpg", "翻译 2.jpg"], "S001", "1"),
    }
    grade, subject, filenames, student, profile = settings[args.case]
    output = Path(tempfile.mkdtemp(prefix=f"human_{args.case}_", dir=Path(__file__).parent))
    workspace = Path(tempfile.mkdtemp(
        prefix=f"human_{args.case}_",
        dir="/private/var/folders/2b/9h08pz5x02z53x8vlmwm_31h0000gp/T/opencode",
    ))
    source = workspace / grade / subject / "1 月 1 日"
    source.mkdir(parents=True)
    images = []
    for filename in filenames:
        original = Path("/Users/alston/Documents/Alston_Docker/小学辅导/已完成") / grade / subject / "1 月 1 日" / filename
        image = source / original.name
        shutil.copy2(original, image)
        images.append(image)
    db_path = output / "learning.db"
    with sqlite3.connect(f"file:{ROOT / 'data/learning.db'}?mode=ro", uri=True) as production:
        with sqlite3.connect(db_path) as copy:
            production.backup(copy)
    if args.vision_cache_from:
        # Reuse OCR only, never import unverified experiences from a discarded run.
        with sqlite3.connect(f"file:{args.vision_cache_from.resolve()}?mode=ro", uri=True) as previous:
            previous.row_factory = sqlite3.Row
            rows = previous.execute(
                "SELECT * FROM vision_cache WHERE prompt_version='vision-v7'"
            ).fetchall()
        with sqlite3.connect(db_path) as copy:
            for row in rows:
                columns = ",".join(row.keys())
                placeholders = ",".join("?" for _ in row)
                copy.execute(f"INSERT OR REPLACE INTO vision_cache ({columns}) VALUES ({placeholders})",
                             tuple(row))
    database = Database(db_path)
    database.initialize()
    runtime = TaskRuntime(database)
    task_id, _ = runtime.create_task(
        student_id=student, grade_profile_id=profile, grade=grade, subject=subject,
        source_date="1 月 1 日", source_folder=str(source), source_files=images,
        processing_config_hash=f"human-{args.case}-20261229-v3",
        model_config_revision="human-review-v2", academic_year="2026-2027", semester="上学期",
    )
    print(f"output={output}\ntask_id={task_id}", flush=True)
    TaskExecutor(database, workspace_root=workspace)._run(task_id)
    task = runtime.get_task(task_id)
    if task.get("pdf_path") and Path(task["pdf_path"]).is_file():
        shutil.copy2(task["pdf_path"], output / f"{grade}{subject}_人工核查后教材.pdf")
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        rows = [dict(row) for row in connection.execute(
            "SELECT question_number, question_text, student_answer_raw, answer_status, "
            "correct_answer, verification_source, analysis_status, evidence_payload "
            "FROM question_records WHERE task_id=?",
            (task_id,),
        )]
    from src.gold_evaluation import evaluate_gold
    summary = {"task": task, "questions": rows,
               "gold_evaluation": evaluate_gold(rows, subject, grade)}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0 if task["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
