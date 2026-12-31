"""Apply explicitly supplied human evidence only to its exact source image."""
from __future__ import annotations

import json
import re
from pathlib import Path


REVIEW_DIR = Path(__file__).resolve().parents[1] / "docs/manual_reviews"
REVIEW_PATH = REVIEW_DIR / "math_g3_20261229.json"  # Backwards-compatible reference for the original baseline.


def number_key(number: str) -> str:
    section = re.match(r"\s*([一二三四五六七八九十]+)", number or "")
    return (section.group(1) if section else "") + "-" + "-".join(re.findall(r"\d+", number or ""))


def expression_key(text: str) -> str:
    value = (text or "").replace("×", "*").replace("÷", "/").replace("−", "-")
    match = re.search(r"\d+\s*[+*/-]\s*\d+", value)
    return re.sub(r"\s+", "", match.group(0)) if match else ""


def approved_questions(task: dict, questions: list) -> dict:
    files = sorted(REVIEW_DIR.glob("math_*.json"))
    # Imported here to avoid a module cycle.
    from .math_material import MathQuestion
    approved = {}
    baseline_sources = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    sources = baseline_sources
    if task.get("_manual_review_document"):
        sources = [task["_manual_review_document"]]
        # The folder document remains authoritative for which questions are errors.
        # Exact-image baselines can safely contribute answers and explanations only.
        for data in baseline_sources:
            if data.get("subject") != task.get("subject") or data.get("grade") != task.get("grade"):
                continue
            by_image_number = {}
            for image_data in data.get("images", []):
                image_hash = image_data.get("image_hash")
                for item in image_data.get("questions", []):
                    number = str(item.get("number") or item.get("question_id") or "")
                    by_image_number[(image_hash, number_key(number))] = item
            for image_data in task["_manual_review_document"].get("images", []):
                for raw in image_data.get("questions", []):
                    number = str(raw.get("number") or raw.get("question_id") or "")
                    baseline = by_image_number.get((image_data.get("image_hash"), number_key(number)))
                    if not baseline:
                        continue
                    metadata = raw.get("human_review")
                    if not isinstance(metadata, dict):
                        metadata = {}
                        raw["human_review"] = metadata
                    for field_name in ("answer", "topic", "diagnosis", "steps", "check"):
                        if (not raw.get(field_name)
                                or (field_name == "topic" and raw.get("topic_inferred"))) and baseline.get(field_name):
                            raw[field_name] = baseline[field_name]
                        if (not metadata.get(field_name)
                                or (field_name == "topic" and raw.get("topic_inferred"))) and baseline.get(field_name):
                            metadata[field_name] = baseline[field_name]
                    if baseline.get("topic"):
                        raw["topic_inferred"] = False
                        metadata["topic_inferred"] = False
    for data in sources:
        if task.get("subject") != data.get("subject") or task.get("grade") != data.get("grade"):
            continue
        image_sets = data.get("images") or ([{
            "image_hash": data.get("image_hash"), "questions": data.get("questions", []),
        }] if data.get("image_hash") else [])
        for image_data in image_sets:
            image_hash = image_data.get("image_hash")
            matching = [q for q in questions if q.image_hash == image_hash]
            if not matching:
                continue
            for q in matching:
                section = number_key(q.number).split("-")[0]
                expressions = data.get("arithmetic_order", {}).get(section, [])
                canonical = {expression_key(value): index for index, value in enumerate(expressions, 1)}
                index = canonical.get(expression_key(q.question))
                if index:
                    q.number = f"{section}-{index}"
            by_number = {number_key(q.number): q for q in matching}
            image = matching[0].image
            for raw in image_data.get("questions", []):
                metadata = raw.get("human_review") if isinstance(raw.get("human_review"), dict) else {}
                case_data = {**raw, **metadata}
                number = str(raw.get("number") or raw.get("question_id") or "")
                q = by_number.get(number_key(number))
                if q is None:
                    q = MathQuestion(
                        f"Q{len(questions) + 1:03d}", image_data.get("image") or image,
                        image_hash, len(questions) + 1, number,
                        raw.get("question") or raw.get("question_text") or "",
                        raw.get("student_answer") or raw.get("student_answer_raw") or None,
                        "clear", "", [],
                    )
                    questions.append(q)
                q.question = raw.get("question") or raw.get("question_text") or q.question
                if raw.get("student_answer") or raw.get("student_answer_raw"):
                    q.student_answer = raw.get("student_answer") or raw.get("student_answer_raw")
                q.evidence = "clear"
                status = case_data.get("status", "incorrect")
                q.teacher_mark = "incorrect" if status == "incorrect" else "unknown"
                q.marking_evidence = case_data.get("marking_evidence") or f"用户人工核查：{data['source']}"
                source_label = case_data.get("source_label") or case_data.get("section") or q.section
                image_name = Path(q.image).name
                image_stem = Path(q.image).stem
                if image_name not in source_label:
                    stem_pattern = re.compile("".join(
                        re.escape(char) + r"\s*" for char in re.sub(r"\s+", "", image_stem)
                    ))
                    match = stem_pattern.match(source_label)
                    if match:
                        tail = source_label[match.end():]
                        duplicate = re.compile(r"^[·\s]*" + stem_pattern.pattern + r"[·\s]*")
                        tail = duplicate.sub("·", tail, count=1)
                        source_label = image_name + tail
                    else:
                        source_label = f"{image_name}·{source_label}"
                case_data["source_label"] = source_label
                q.section = source_label
                q.diagram = case_data.get("diagram") or q.diagram
                q.context = case_data.get("context") or q.context
                q.uncertainty = case_data.get("uncertainty", "")
                q.human_review = {**case_data, "status": status, "source": data["source"]}
                approved[q.ref] = {**case_data, "question": raw.get("question") or q.question,
                                   "student_answer": raw.get("student_answer") or raw.get("student_answer_raw") or q.student_answer}
    return approved
