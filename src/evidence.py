"""Small deterministic evidence checks; no answer-driven rewriting."""
from __future__ import annotations

import math
import re
from pathlib import Path


def normalized_bbox(value) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in value):
        return None
    x0, y0, x1, y1 = value
    return list(value) if 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1 else None


def crop_question(image_path: Path, bbox, directory: Path, ref: str) -> Path | None:
    box = normalized_bbox(bbox)
    if not box:
        return None
    from PIL import Image, ImageOps
    try:
        with Image.open(image_path) as raw:
            image = ImageOps.exif_transpose(raw).convert("RGB")
            w, h = image.size
            x0, y0, x1, y1 = box
            bounds = (max(0, int((x0 - .015) * w)), max(0, int((y0 - .015) * h)),
                      min(w, math.ceil((x1 + .015) * w)), min(h, math.ceil((y1 + .015) * h)))
            if bounds[2] - bounds[0] < 40 or bounds[3] - bounds[1] < 40:
                return None
            target = directory / (re.sub(r"[^A-Za-z0-9_-]", "_", ref) + ".jpg")
            image.crop(bounds).save(target, quality=95)
            return target
    except (OSError, ValueError):
        return None


def question_evidence(q, *, analysis_status="unreviewed") -> dict:
    return {
        "raw": getattr(q, "raw_evidence", {}),
        "bbox": getattr(q, "bbox", None),
        "context_source": getattr(q, "context_source", ""),
        "source_images": getattr(q, "source_images", []) or [q.image],
        "answer_trace": getattr(q, "answer_trace", []),
        "student_edit": q.student_edit,
        "printed_prefix": getattr(q, "printed_prefix", ""),
        "student_written_suffix": getattr(q, "student_written_suffix", ""),
        "assembled_word": getattr(q, "assembled_word", ""),
        "transcription_versions": getattr(q, "transcription_versions", []),
        "human_review": q.human_review,
        "analysis_status": analysis_status,
    }


def resolve_text_contexts(questions: list) -> None:
    """Resolve explicit text references only; never propagate guessed picture labels."""
    by_number = {(q.image, re.sub(r"\W", "", q.number)): q for q in questions}
    for q in questions:
        ref = getattr(q, "context_ref", "") or ""
        match = re.fullmatch(r"同(.+?)(?:短文原文|短文|原文|上文)[。.]?", q.context or "")
        if not ref and match:
            ref = match.group(1)
        source = by_number.get((q.image, re.sub(r"\W", "", ref)))
        if not source or source is q or source.evidence != "clear":
            continue
        if q.diagram or source.diagram or re.search(r"图片|图[ABCDEＡＢＣＤＥ]|五幅", source.context):
            continue
        if not source.context or source.context.startswith("同"):
            continue
        q.context = source.context
        q.context_source = f"{source.image_hash}:{source.number}"


def merge_image_result(existing: dict | None, new: dict) -> dict:
    """Disagreement is evidence to review, not a race won by the first result."""
    if existing is None:
        return new
    if existing.get("_conflict"):
        return existing
    decisive = {"correct", "incorrect", "unanswered"}
    if existing.get("status") in decisive and new.get("status") in decisive:
        keys = ("status", "student_answer", "answer")
        norm = lambda value: re.sub(r"\s+", "", str(value or "")).lower()
        if any(norm(existing.get(k)) != norm(new.get(k)) for k in keys):
            return {**existing, "status": "uncertain", "_conflict": True,
                    "uncertainty": "不同原图复核结果冲突，保留原题供人工核对。"}
    if new.get("status") in decisive and existing.get("status") not in decisive:
        return new
    return existing


def diagram_distance(relations: list, target: dict) -> float | None:
    """Check small directed difference constraints, e.g. height and segment endpoints."""
    graph = {}
    units = set()
    for edge in relations or []:
        start, end, value = edge.get("start"), edge.get("end"), edge.get("value")
        if not start or not end or type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("图示关系缺少明确端点或数值")
        units.add(edge.get("unit", ""))
        graph.setdefault(start, []).append((end, value))
        graph.setdefault(end, []).append((start, -value))
    if len(units) > 1:
        raise ValueError("图示单位不一致，需先核对")
    offsets = {}
    component = {}
    for node in graph:
        if node in offsets:
            continue
        offsets[node] = 0
        component[node] = node
        stack = [node]
        while stack:
            current = stack.pop()
            for neighbor, delta in graph[current]:
                expected = offsets[current] + delta
                if neighbor in offsets:
                    if abs(offsets[neighbor] - expected) > 1e-6:
                        raise ValueError("图示端点关系自相矛盾")
                else:
                    offsets[neighbor] = expected
                    component[neighbor] = node
                    stack.append(neighbor)
    start, end = target.get("start"), target.get("end")
    if start not in offsets or end not in offsets or component[start] != component[end]:
        return None
    return offsets[end] - offsets[start]
