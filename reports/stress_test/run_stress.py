"""2026-12-29 压力测试：用 1 月 1 日三个真实任务重跑并保留基线对照。

使用独立数据库副本和独立工作区，不修改用户原始「已完成」目录与生产数据库。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from src.db import Database
from src.task_runner import TaskExecutor
from src.tasks import TaskRuntime

SOURCE_ROOT = Path("/Users/alston/Documents/Alston_Docker/小学辅导/已完成")
WORKSPACE = Path("/private/var/folders/2b/9h08pz5x02z53x8vlmwm_31h0000gp/T/opencode/stress_test_20261229/小学辅导")
STRESS_DB = PROJECT_ROOT / "reports/stress_test/learning_stress.db"
OUTPUT_DIR = PROJECT_ROOT / "reports/stress_test/outputs"

CASES = [
    {
        "key": "math_g3",
        "student_id": "S002",
        "grade_profile_id": "4",
        "grade": "三年级",
        "subject": "数学",
        "source_date": "1 月 1 日",
        "source": SOURCE_ROOT / "三年级/数学/1 月 1 日",
    },
    {
        "key": "chinese_g4",
        "student_id": "S001",
        "grade_profile_id": "1",
        "grade": "四年级",
        "subject": "语文",
        "source_date": "1 月 1 日",
        "source": SOURCE_ROOT / "四年级/语文/1 月 1 日",
    },
    {
        "key": "english_g4",
        "student_id": "S001",
        "grade_profile_id": "1",
        "grade": "四年级",
        "subject": "英语",
        "source_date": "1 月 1 日",
        "source": SOURCE_ROOT / "四年级/英语/1 月 1 日",
    },
]


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def main() -> int:
    if WORKSPACE.exists():
        shutil.rmtree(WORKSPACE)
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if not STRESS_DB.exists():
        shutil.copy2(PROJECT_ROOT / "data/learning.db", STRESS_DB)

    database = Database(STRESS_DB)
    database.initialize()
    runtime = TaskRuntime(database)
    executor = TaskExecutor(database, workspace_root=WORKSPACE)

    selected = set(sys.argv[1:])
    version = os.environ.get("STRESS_VERSION", "v3")
    results = []
    if selected and (OUTPUT_DIR / "summary.json").exists():
        previous = json.loads((OUTPUT_DIR / "summary.json").read_text(encoding="utf-8"))
        results = [item for item in previous if item.get("key") not in selected]
    for case in CASES:
        if selected and case["key"] not in selected:
            continue
        source_copy = WORKSPACE / case["grade"] / case["subject"] / case["source_date"]
        source_copy.mkdir(parents=True, exist_ok=True)
        for item in sorted(case["source"].iterdir()):
            if item.is_file() and item.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
                shutil.copy2(item, source_copy / item.name)
        files = sorted(source_copy.glob("*"))
        log(f"创建任务：{case['key']}，图片={[p.name for p in files]}")
        task_id, created = runtime.create_task(
            student_id=case["student_id"],
            grade_profile_id=case["grade_profile_id"],
            grade=case["grade"],
            subject=case["subject"],
            source_date=case["source_date"],
            source_folder=str(source_copy),
            source_files=files,
            processing_config_hash=f"stress-test-20261229-{version}",
            model_config_revision=f"stress-test-{version}",
            academic_year="2026-2027",
            semester="上学期",
        )
        log(f"任务 ID={task_id}，created={created}，开始执行")
        started = time.time()
        executor._run(task_id)
        elapsed = round(time.time() - started, 1)
        task = runtime.get_task(task_id)
        log(f"任务结束：{case['key']}，状态={task['status']}，错误={task.get('processing_error')}，耗时={elapsed}s")
        pdf_path = task.get("pdf_path")
        saved_pdf = ""
        if pdf_path and Path(pdf_path).is_file():
            saved_pdf = str(OUTPUT_DIR / f"{case['key']}_新生成.pdf")
            shutil.copy2(pdf_path, saved_pdf)
        record = {
            "key": case["key"],
            "task_id": task_id,
            "subject": case["subject"],
            "grade": case["grade"],
            "status": task["status"],
            "error_step": task.get("error_step"),
            "processing_error": task.get("processing_error"),
            "archive_status": task.get("archive_status"),
            "pdf_path": pdf_path,
            "saved_pdf": saved_pdf,
            "elapsed_seconds": elapsed,
        }
        results.append(record)
        (OUTPUT_DIR / "summary.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    log("全部任务结束")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
