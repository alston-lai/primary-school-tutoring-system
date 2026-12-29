"""Human-confirmed source facts, not pre-approved model explanations."""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from .math_material import MathQuestion


REVIEW_PATH = Path(__file__).resolve().parents[1] / "docs/manual_reviews/chinese_g4_u8_20261229.json"
ENGLISH_REVIEW_PATH = REVIEW_PATH.with_name("english_g4_20261229.json")


def human_answer_matches(answer: str, approved: dict) -> bool:
    choice = approved.get("answer_format") == "choice" or (
        "answer_format" not in approved and re.fullmatch(r"[A-E]", approved.get("answer", ""))
    )
    if choice:
        match = re.match(r"^\s*([A-E])(?:[.\s（(、]|$)", answer or "", re.I)
        return bool(match and match.group(1).upper() == approved["answer"].upper())
    def norm(value):
        value = unicodedata.normalize("NFKC", value or "").lower()
        return re.sub(r"[^\w]", "", value)
    return norm(answer) in {norm(value) for value in
                           [approved["answer"], *approved.get("answer_aliases", [])]}


def number_signature(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9一二三四五六七八九十]", "", value or "")


def apply_approved_language_reviews(task: dict, questions: list, recognized: list[dict]) -> dict:
    path = ENGLISH_REVIEW_PATH if task.get("subject") == "英语" else REVIEW_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    if task.get("subject") != data["subject"] or task.get("grade") != data["grade"]:
        return {}
    images = {q.image: q.image_hash for q in questions}
    images.update({item.get("file"): item.get("image_hash") for item in recognized})
    available_hashes = set(images.values())
    approved = {}
    for raw in data["questions"]:
        fingerprint = raw.get("image_hash", data.get("image_hash"))
        image = next((name for name, value in images.items() if value == fingerprint), None)
        if not image or not set(raw.get("required_hashes", [])).issubset(available_hashes):
            continue
        matching = [q for q in questions if q.image_hash == fingerprint]
        if task["subject"] == "英语" and raw["number"].startswith("六-"):
            grouped = [q for q in matching if q.number.startswith("六")
                       and len(re.findall(r"\d+", q.number)) > 1]
            for q in grouped:
                questions.remove(q)
            matching = [q for q in matching if q not in grouped]
        by_phrase = [q for q in matching if raw["match_phrase"] in q.question]
        if task["subject"] == "语文":
            by_number = [q for q in matching if re.findall(r"\d+", q.number)[:1] == [raw["number"]]]
        else:
            by_number = [q for q in matching
                         if number_signature(q.number) == number_signature(raw["number"])]
        candidates = by_number if len(by_number) == 1 else by_phrase
        if len(candidates) == 1:
            q = candidates[0]
        elif candidates:
            raise ValueError(f"人工核查第{raw['number']}题匹配不唯一，需核对原题清单")
        else:
            index = max((q.index for q in questions), default=0) + 1
            refs = {q.ref for q in questions}
            while f"Q{index:03d}" in refs:
                index += 1
            q = MathQuestion(f"Q{index:03d}", image, fingerprint, index,
                             raw["number"], raw["question"], raw["student_answer"],
                             "clear", "", [])
            questions.append(q)
        q.question = raw["question"]
        q.student_answer = raw["student_answer"]
        q.number = raw["number"]
        q.section = raw["section"]
        q.context = raw.get("context", "")
        q.evidence = "clear"
        q.uncertainty = ""
        q.teacher_mark = raw["status"]
        # The human supplied an answer key, not a visible marginal correction.
        q.teacher_correction = raw.get("teacher_correction") or ""
        q.student_edit = raw.get("student_edit") or ""
        q.diagram = ""
        q.marking_evidence = f"用户人工核查确认原答及判错，来源：{data['source']}"
        q.human_review = {**raw, "image_hash": fingerprint, "source": data["source"]}
        q.printed_prefix = raw.get("printed_prefix", "")
        q.student_written_suffix = raw.get("student_written_suffix", "")
        q.assembled_word = raw.get("assembled_word", "")
        approved[q.ref] = q.human_review
    return approved
