"""Deterministic scope filtering before review, persistence and material generation."""
from __future__ import annotations

import re


LISTENING_PATTERN = re.compile(
    r"听力|录音|所听|听两遍|听对话|听短文|听音|听句子|听单词|听一听|听写|听故事"
    r"|\blistening\b|\blisten\s*(?:and|,|，|to the recording)",
    re.IGNORECASE,
)


def is_listening_question(question) -> bool:
    if isinstance(question, dict):
        values = [question.get(key, "") for key in (
            "section_title", "question_id", "question_type", "question_text",
        )]
    else:
        values = [getattr(question, key, "") for key in (
            "section", "number", "question_type", "question",
        )]
    return bool(LISTENING_PATTERN.search(" ".join(str(v or "") for v in values)))


def exclude_english_listening(recognized: list[dict], subject: str) -> list[dict]:
    """Copy rather than mutate caches or callers' recognition payloads."""
    if subject != "英语":
        return recognized
    result = []
    for item in recognized:
        parsed = dict(item.get("parsed") or {})
        questions = []
        listening_section = False
        for raw in parsed.get("questions") or []:
            section = str(raw.get("section_title") or "")
            if section:
                listening_section = bool(LISTENING_PATTERN.search(section))
            if is_listening_question(raw) or listening_section:
                continue
            questions.append(dict(raw))
        parsed["questions"] = questions
        # Do not carry listening summaries into downstream teaching prompts.
        parsed["image_summary"] = "英语非听力作业（听力已跳过）"
        parsed["page_title"] = "英语笔试"
        result.append({**item, "parsed": parsed})
    return result
