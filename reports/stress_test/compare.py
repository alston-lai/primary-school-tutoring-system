"""对比压力测试新生成 PDF / 题目记录与 1 月 1 日基线文档。"""
from __future__ import annotations

import difflib
import json
import re
import sqlite3
from pathlib import Path

import fitz

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BASE_DIR = PROJECT_ROOT / "reports/stress_test/baseline"
OUT_DIR = PROJECT_ROOT / "reports/stress_test/outputs"
DB = PROJECT_ROOT / "reports/stress_test/learning_stress.db"

BASELINES = {
    "math_g3": BASE_DIR / "数学_三年级_1月1日_基线.pdf",
    "chinese_g4": BASE_DIR / "语文_四年级_1月1日_基线.pdf",
    "english_g4": BASE_DIR / "英语_四年级_1月1日_基线.pdf",
}
OLD_TASKS = {
    "math_g3": "task-d22ef2031c8a3553",
    "chinese_g4": "task-76f6eb1b732004a9",
    "english_g4": "task-613544be0ecdab91",
}
SECTIONS = ("直接写出得数", "把正确答案圈出来", "错题精讲", "方法卡", "分层练习", "参考答案", "家长")


def pdf_info(path: Path) -> dict:
    doc = fitz.open(path)
    text = "\n".join(page.get_text() for page in doc)
    return {
        "pages": doc.page_count,
        "chars": len(text),
        "text": text,
        "headers": [
            line.strip() for line in text.splitlines()
            if line.strip().startswith(("01", "02", "03", "04", "05", "06", "附"))
        ][:30],
    }


def question_summary(db_path: Path, task_id: str) -> dict:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT question_number, question_text, student_answer_raw, correct_answer, "
        "answer_status, evidence_status, uncertainty_reason "
        "FROM question_records WHERE task_id=? ORDER BY question_record_id",
        (task_id,),
    ).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["answer_status"]] = counts.get(row["answer_status"], 0) + 1
    non_correct = [dict(row) for row in rows if row["answer_status"] != "correct"]
    con.close()
    return {"total": len(rows), "status_counts": counts, "non_correct": non_correct}


def usage_summary(db_path: Path, task_id: str) -> dict:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT step, provider, model_id, prompt_version, latency_seconds, total_tokens, error_code "
        "FROM model_usage_logs WHERE task_id=? ORDER BY usage_id",
        (task_id,),
    ).fetchall()
    con.close()
    steps: dict[str, int] = {}
    errors = []
    for row in rows:
        steps[row["step"]] = steps.get(row["step"], 0) + 1
        if row["error_code"]:
            errors.append(dict(row))
    return {
        "calls": len(rows),
        "total_tokens": sum(int(row["total_tokens"] or 0) for row in rows),
        "latency_seconds": round(sum(float(row["latency_seconds"] or 0) for row in rows), 1),
        "steps": steps,
        "errors": errors,
        "fallback_calls": sum(1 for row in rows if row["error_code"]),
    }


def main() -> int:
    summary_path = OUT_DIR / "summary.json"
    if not summary_path.exists():
        print("缺少 summary.json")
        return 1
    results = json.loads(summary_path.read_text(encoding="utf-8"))
    report = []
    for item in results:
        key = item["key"]
        baseline = pdf_info(BASELINES[key])
        new_pdf = Path(item["saved_pdf"])
        if not new_pdf.is_file():
            report.append({"key": key, "error": "新 PDF 不存在", "task": item})
            continue
        new = pdf_info(new_pdf)
        similarity = round(difflib.SequenceMatcher(None, baseline["text"], new["text"]).ratio(), 4)
        old_q = question_summary(DB, OLD_TASKS[key])
        new_q = question_summary(DB, item["task_id"])
        old_usage = usage_summary(DB, OLD_TASKS[key])
        new_usage = usage_summary(DB, item["task_id"])
        numbered = re.findall(r"[①②③④⑤⑥⑦⑧⑨⑩][ \t]*[1-9]\.", new["text"])
        report.append({
            "key": key,
            "task_id": item["task_id"],
            "status": item["status"],
            "elapsed_seconds": item["elapsed_seconds"],
            "pdf_pages_baseline": baseline["pages"],
            "pdf_pages_new": new["pages"],
            "pdf_chars_baseline": baseline["chars"],
            "pdf_chars_new": new["chars"],
            "text_similarity": similarity,
            "sections": {s: new["text"].count(s) for s in SECTIONS},
            "duplicate_step_numbering": numbered[:10],
            "questions_baseline": {"total": old_q["total"], "status_counts": old_q["status_counts"]},
            "questions_new": {"total": new_q["total"], "status_counts": new_q["status_counts"]},
            "baseline_non_correct": [
                {
                    "question_number": row["question_number"],
                    "status": row["answer_status"],
                    "student": row["student_answer_raw"],
                    "correct": row["correct_answer"],
                }
                for row in old_q["non_correct"]
            ],
            "status_changes": [
                {
                    "question_number": old_row["question_number"],
                    "baseline": old_row["answer_status"],
                    "new": new_row["answer_status"],
                }
                for old_row in old_q["non_correct"]
                for new_row in new_q["non_correct"]
                if old_row["question_number"] == new_row["question_number"]
                and old_row["answer_status"] != new_row["answer_status"]
            ],
            "new_non_correct": [
                {
                    "question_number": row["question_number"],
                    "status": row["answer_status"],
                    "student": row["student_answer_raw"],
                    "correct": row["correct_answer"],
                }
                for row in new_q["non_correct"]
            ],
            "usage_baseline": old_usage,
            "usage_new": new_usage,
            "headers_new": new["headers"],
        })
    out = PROJECT_ROOT / "reports/stress_test/comparison.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for entry in report:
        print("\n===", entry.get("key"), "===")
        print(json.dumps({k: v for k, v in entry.items() if k != "new_non_correct"}, ensure_ascii=False, indent=2))
        print("  BASELINE NON-CORRECT:")
        for row in entry.get("baseline_non_correct", []):
            print("   ", row)
        print("  NEW NON-CORRECT:")
        for row in entry.get("new_non_correct", []):
            print("   ", row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
