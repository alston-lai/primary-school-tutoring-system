"""Score persisted records against user-confirmed gold facts (not a blind test)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .human_language_review import human_answer_matches, number_signature


DATA_DIR = Path(__file__).resolve().parents[1] / "docs/manual_reviews"
FILES = ("math_g3_20261229.json", "chinese_g4_u8_20261229.json", "english_g4_20261229.json")


def normalize_number(value: str) -> str:
    return number_signature(value)


def evaluate_gold(records: list[dict], subject: str, grade: str) -> dict:
    """Records are dicts with question_number/student_answer_raw/answer_status/correct_answer."""
    filename = next((name for name in FILES if name.startswith({"数学": "math", "语文": "chinese", "英语": "english"}[subject])), None)
    if not filename:
        return {"matched": 0, "expected": 0, "missing": []}
    data = json.loads((DATA_DIR / filename).read_text(encoding="utf-8"))
    if data["subject"] != subject or data["grade"] != grade:
        return {"matched": 0, "expected": 0, "missing": []}
    by_number = {}
    for row in records:
        by_number.setdefault(normalize_number(row.get("question_number") or ""), []).append(row)
    missing, mismatches, matches = [], [], []
    for gold in data["questions"]:
        key = normalize_number(gold["number"])
        candidates = by_number.get(key, [])
        if not candidates:
            missing.append(gold["number"])
            continue
        row = candidates[0]
        problems = []
        if row.get("student_answer_raw") != gold["student_answer"]:
            problems.append("student_answer")
        expected_status = gold.get("status", "incorrect")
        if row.get("answer_status") != expected_status:
            problems.append("status")
        if expected_status == "incorrect" or gold.get("answer"):
            if not human_answer_matches(row.get("correct_answer") or "", gold):
                problems.append("answer")
        if problems:
            mismatches.append({"number": gold["number"], "problems": problems,
                               "row": {k: row.get(k) for k in ("student_answer_raw", "answer_status", "correct_answer")}})
        else:
            matches.append(gold["number"])
    expected = len(data["questions"])
    return {
        "subject": subject, "grade": grade, "expected": expected,
        "matched": len(matches), "accuracy": round(len(matches) / expected, 4) if expected else 0,
        "missing": missing, "mismatches": mismatches,
    }
