"""Apply explicitly supplied human evidence only to its exact source image."""
from __future__ import annotations

import json
import re
from pathlib import Path


REVIEW_PATH = Path(__file__).resolve().parents[1] / "docs/manual_reviews/math_g3_20261229.json"


def number_key(number: str) -> str:
    section = re.match(r"\s*([一二三四五六七八九十]+)", number or "")
    return (section.group(1) if section else "") + "-" + "-".join(re.findall(r"\d+", number or ""))


def expression_key(text: str) -> str:
    value = (text or "").replace("×", "*").replace("÷", "/").replace("−", "-")
    match = re.search(r"\d+\s*[+*/-]\s*\d+", value)
    return re.sub(r"\s+", "", match.group(0)) if match else ""


def approved_questions(task: dict, questions: list) -> dict:
    data = json.loads(REVIEW_PATH.read_text(encoding="utf-8"))
    if task.get("subject") != data["subject"] or task.get("grade") != data["grade"]:
        return {}
    matching = [q for q in questions if q.image_hash == data["image_hash"]]
    if not matching:
        return {}
    # The page has unnumbered two-column sums. OCR may enumerate by column;
    # align by the actual expression before applying human evidence.
    for q in matching:
        section = number_key(q.number).split("-")[0]
        expressions = data.get("arithmetic_order", {}).get(section, [])
        canonical = {expression_key(value): index for index, value in enumerate(expressions, 1)}
        index = canonical.get(expression_key(q.question))
        if index:
            q.number = f"{section}-{index}"
    # Imported here to avoid a module cycle.
    from .math_material import MathQuestion
    by_number = {number_key(q.number): q for q in matching}
    approved = {}
    image = matching[0].image
    for index, raw in enumerate(data["questions"], 1):
        q = by_number.get(number_key(raw["number"]))
        if q is None:
            q = MathQuestion(
                f"Q{len(questions) + 1:03d}", image, data["image_hash"],
                len(questions) + 1, raw["number"], raw["question"],
                raw["student_answer"], "clear", "", [],
            )
            questions.append(q)
        q.question = raw["question"]
        q.student_answer = raw["student_answer"]
        q.evidence = "clear"
        q.teacher_mark = "incorrect"
        q.marking_evidence = f"用户人工核查：{data['source']}"
        q.diagram = ""
        q.context = ""
        q.uncertainty = ""
        q.human_review = {**raw, "status": "incorrect", "source": data["source"]}
        approved[q.ref] = raw
    return approved
