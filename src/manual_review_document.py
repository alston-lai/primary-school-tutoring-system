"""Load a folder-local human error list before any image recognition starts."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


SUPPORTED_SUFFIXES = {".json", ".log", ".txt", ".md", ".docx"}
NAME_MARKERS = (
    "人工核查", "人工复核", "人工审查", "人工审核", "人工审阅",
    "错题核查", "错题整理", "审核清单", "作业核查",
)
CHINESE_NUMERALS = "一二三四五六七八九十"


def find_manual_review_document(folder: str | Path) -> Path | None:
    root = Path(folder)
    candidates = sorted(
        path for path in root.iterdir()
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
        and any(marker in path.stem for marker in NAME_MARKERS)
    )
    if len(candidates) > 1:
        raise ValueError("当前目录有多份人工核查文档，请只保留一份有效标准文档：" + "、".join(p.name for p in candidates))
    return candidates[0] if candidates else None


def _read_text(path: Path) -> str:
    if path.suffix.lower() == ".docx":
        from docx import Document
        doc = Document(path)
        lines = [paragraph.text for paragraph in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                lines.append("｜".join(cell.text for cell in row.cells))
        return "\n".join(lines)
    return path.read_text(encoding="utf-8-sig")


def _section_parts(label: str) -> tuple[str, str]:
    match = re.match(rf"^([{CHINESE_NUMERALS}]+)[\s、．.：:]*(.*)$", label.strip())
    if not match:
        return "", label.strip()
    return match.group(1), (match.group(2) or "").strip()


def _source_label(image: str, section: str, number: str) -> str:
    image_stem = Path(image).name
    section = re.sub(r"\s+", "", section)
    base_number = re.fullmatch(rf"([{CHINESE_NUMERALS}]+)-(\d+)(?:\((\d+)\))?", number)
    if base_number:
        item_number = f"第{base_number.group(2)}题"
        if base_number.group(3):
            item_number += f"（{base_number.group(3)}）"
    else:
        item_number = f"第{number}题"
    return f"{image_stem}·{section}：{item_number}" if section else f"{image_stem}·{item_number}"


def _answer_from_stem(stem: str) -> str:
    # These parenthesized expressions are the student's filled blanks in the
    # hand-audited logs. Keep all of them together when no explicit answer line exists.
    values = re.findall(r"[（(]([^（）()]{1,40})[）)]", stem)
    values = [value.strip() for value in values if value.strip() and not value.strip().endswith("分")]
    if not values:
        comparison = re.search(r"[<>＝=]", stem)
        if comparison:
            return comparison.group(0)
    return "；".join(values)


def _infer_topic(section: str, question: str) -> str:
    value = section + " " + question
    if any(token in value for token in ("面积", "周长", "平方", "桌布", "菜地")):
        return "面积、周长与单位"
    if any(token in value for token in ("÷", "除法", "试商", "商是一位数", "商的最高位")):
        return "除法试商与商的位数"
    if any(token in value for token in ("×", "乘积", "乘法", "倍")):
        return "乘法关系与倍数"
    if any(token in value for token in ("米", "厘米", "千米", "单位")):
        return "单位换算与数量关系"
    if "选择" in section or "数轴" in question:
        return "数的认识与选择判断"
    if "应用" in section or "解决问题" in section:
        return "解决问题与数量关系"
    return "数的认识与运算"


def _looks_like_index_document(text: str) -> bool:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.fullmatch(r"(?:\d{1,2}\s*[；;，,、]\s*)+", line):
            return True
        if re.fullmatch(r"\d{1,2}", line):
            return True
        if re.fullmatch(r"[（(]\d+[）)]\s*[；;，,、]?\s*", line):
            return True
        if re.fullmatch(r"(?:[A-Za-z]\s*[.．、]\s*\d{1,2}\s*[；;，,、]?\s*)+", line):
            return True
    return False


def _parse_index_text(text: str, image_names: set[str]) -> list[dict[str, Any]]:
    names = sorted(image_names)
    stem_to_names = [(Path(name).stem, name) for name in names]
    parsed: list[dict[str, Any]] = []
    current_images: list[str] = []
    section_number = ""
    section_text = ""
    section_records = 0

    def append_record(number: str, label: str = "") -> None:
        nonlocal section_records
        if not current_images or not number:
            return
        candidates = list(current_images)
        first = candidates[0]
        record: dict[str, Any] = {
            "image": first,
            "image_candidates": candidates,
            "number": number,
            "section": section_text,
            "index_only": True,
            "source_label": _source_label(first, section_text, number),
            "status": "incorrect",
            "marking_evidence": "该题由同目录人工核查文档序号标注为错题。",
        }
        if label:
            record["label"] = label
        parsed.append(record)
        section_records += 1

    def emit_section_if_untagged() -> None:
        if section_number and section_records == 0 and current_images:
            append_record(section_number)

    def reset_section() -> None:
        nonlocal section_number, section_text, section_records
        section_number = ""
        section_text = ""
        section_records = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        found_names = [name for name in names if name.lower() in line.lower()]
        if "核查范围" in line and found_names:
            emit_section_if_untagged()
            reset_section()
            current_images = list(dict.fromkeys(found_names))
            continue
        if found_names:
            emit_section_if_untagged()
            reset_section()
            current_images = list(dict.fromkeys(found_names))
            continue
        header = line.rstrip("：:;； ").strip()
        if line.endswith(("：", ":")) or "错题" in line:
            base = re.sub(r"\s*错题\s*$", "", header).strip()
            if base:
                group = [name for stem, name in stem_to_names
                         if stem == base or stem.startswith(base + " ")]
                if group:
                    emit_section_if_untagged()
                    reset_section()
                    current_images = group
                    continue
        section_match = re.match(rf"^([{CHINESE_NUMERALS}]+)\s*[、．.：:,，。]?\s*(.+)$", line)
        if section_match and not re.match(r"^\d+[.．、]", line) and "人工核" not in line:
            emit_section_if_untagged()
            section_number = section_match.group(1)
            clean_title = section_match.group(2).strip()
            clean_title = re.sub(r"[（(].*?[）)]", "", clean_title).strip()
            clean_title = clean_title.rstrip("。．.：:,，;；")
            section_text = f"{section_number}、{clean_title}"
            section_records = 0
            continue
        subpart_match = re.fullmatch(r"[（(](\d+)[）)]\s*[；;，,、]?\s*", line)
        if subpart_match:
            num = subpart_match.group(1)
            number = f"{section_number}({num})" if section_number else f"({num})"
            append_record(number)
            continue
        letter_letters = re.findall(r"([A-Za-z])\s*[.．、]\s*(\d{1,2})", line)
        if letter_letters and re.fullmatch(
            r"(?:\s*[A-Za-z]\s*[.．、]\s*\d{1,2}\s*[；;，,、]?\s*)+", line,
        ):
            for letter, num in letter_letters:
                number = (f"{section_number}{letter.upper()}({num})"
                          if section_number else f"{letter.upper()}({num})")
                append_record(number)
            continue
        if re.fullmatch(r"(?:\d{1,2}\s*[；;，,、]\s*)+|\d{1,2}", line):
            for token in re.findall(r"\d{1,2}", line):
                number = f"{section_number}-{token}" if section_number else token
                append_record(number)
            continue
        numbered_match = re.match(r"^(\d{1,2})[.．、]\s*(.*)$", line)
        if numbered_match:
            num = numbered_match.group(1)
            label = numbered_match.group(2).strip().rstrip("；;，,、")
            number = f"{section_number}-{num}" if section_number else num
            append_record(number, label=label)
            continue

    emit_section_if_untagged()
    unique: dict[tuple[tuple[str, ...], str], dict[str, Any]] = {}
    for item in parsed:
        unique[(tuple(item["image_candidates"]), item["number"])] = item
    return list(unique.values())


def _parse_text(text: str, image_names: set[str]) -> list[dict[str, Any]]:
    if _looks_like_index_document(text):
        return _parse_index_text(text, image_names)
    by_lower = {name.lower(): name for name in image_names}
    image_name: str | None = None
    section_number = ""
    section_text = ""
    current: dict[str, Any] | None = None
    parsed: list[dict[str, Any]] = []

    def finish() -> None:
        nonlocal current
        if not current:
            return
        stem = "\n".join(current.pop("stem_lines", [])).strip()
        if stem:
            current["question"] = stem
            current.setdefault("student_answer", _answer_from_stem(stem))
            current.setdefault("answer", "")
            if not current.get("topic"):
                current["topic"] = _infer_topic(current.get("section", ""), stem)
                current["topic_inferred"] = True
            current.setdefault("diagnosis", current.pop("analysis", ""))
            current.setdefault("steps", [])
            current.setdefault("check", "")
            current["source_label"] = _source_label(current["image"], current.get("section", ""), current["number"])
            current["status"] = "incorrect"
            current["marking_evidence"] = "该题由同目录人工核查文档明确列为错题。"
            parsed.append(current)
        current = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        found_image = next((by_lower[name.lower()] for name in image_names if name.lower() in line.lower()), None)
        if found_image:
            finish()
            image_name = found_image
            section_number = ""
            section_text = ""
            continue
        if not image_name:
            continue
        section_match = re.match(rf"^([{CHINESE_NUMERALS}]+)[\s、．.：:]*(.+)$", line)
        if section_match and not re.match(r"^\d+[.．、]", line):
            finish()
            section_number = section_match.group(1)
            clean_title = re.sub(r"[（(].*?[）)]", "", section_match.group(2)).strip().rstrip("。．.：:")
            section_text = f"{section_number}、{clean_title}"
            continue
        question_match = re.match(r"^(\d{1,2})[.．、]\s*(.*)$", line)
        if question_match:
            finish()
            number = f"{section_number}-{question_match.group(1)}" if section_number else question_match.group(1)
            current = {"image": image_name, "number": number, "section": section_text,
                       "stem_lines": [question_match.group(2).strip()]}
            continue
        subpart_match = re.match(r"^[（(](\d+)[）)]\s*(.*)$", line)
        if subpart_match and current:
            current["number"] = f"{current['number']}({subpart_match.group(1)})"
            current["stem_lines"].append(subpart_match.group(2).strip())
            continue
        if not current:
            continue
        field_match = re.match(r"^(卷面答案|原答|正确答案|标准答案|分析|诊断|错因)\s*[：:]\s*(.*)$", line)
        if field_match:
            key, value = field_match.groups()
            if key in {"卷面答案", "原答"}:
                current["student_answer"] = value.strip()
            elif key in {"正确答案", "标准答案"}:
                current["answer"] = value.strip()
            else:
                current["analysis"] = value.strip()
            continue
        if line.startswith("考点") or line.startswith("知识点"):
            current["topic"] = re.sub(r"^(?:考点|知识点)\s*[：:]\s*", "", line)
            current["topic_inferred"] = False
            continue
        current["stem_lines"].append(line)

    finish()
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for item in parsed:
        unique[(item["image"], item["number"])] = item
    return list(unique.values())


def load_manual_review_document(
    folder: str | Path, *, subject: str, grade: str,
) -> dict[str, Any] | None:
    root = Path(folder)
    path = find_manual_review_document(root)
    if path is None:
        return None
    images = sorted(
        p for p in root.iterdir()
        if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif"}
    )
    image_by_name = {p.name: p for p in images}
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data.get("images"), list):
            sets = data["images"]
        elif data.get("image"):
            sets = [data]
        else:
            raise ValueError(f"人工核查 JSON 缺少 images/image 字段：{path.name}")
        records = []
        for image_set in sets:
            name = image_set.get("image") or image_set.get("file")
            if name not in image_by_name:
                raise ValueError(f"人工核查文档引用的图片不在当前目录：{name}")
            for question in image_set.get("questions", []):
                records.append({**question, "image": name})
    else:
        records = _parse_text(_read_text(path), set(image_by_name))
    if not records:
        raise ValueError(f"找到人工核查文档但未解析出任何错题：{path.name}")
    index_only = all(bool(item.get("index_only")) for item in records)
    hashes = {name: hashlib.sha256(image.read_bytes()).hexdigest() for name, image in image_by_name.items()}
    by_image: dict[str, list[dict[str, Any]]] = {}
    for item in records:
        raw_candidates = item.get("image_candidates")
        candidates: list[str] = []
        if isinstance(raw_candidates, list):
            candidates = [str(name) for name in raw_candidates if str(name) in image_by_name]
        if not candidates:
            name = item.get("image")
            if name in image_by_name:
                candidates = [str(name)]
        if not candidates:
            raise ValueError(f"人工核查文档引用的图片不在当前目录：{item.get('image')}")
        name = candidates[0]
        number = str(item.get("number") or item.get("question_id") or "")
        question = str(item.get("question") or item.get("question_text") or "").strip()
        if not number or (not question and not index_only):
            raise ValueError(f"人工核查题目缺少题号或题干：{name} / {number}")
        section = str(item.get("section") or item.get("section_title") or "").strip()
        source_label = str(item.get("source_label") or _source_label(name, section, number))
        if index_only:
            normalized = {
                "question_id": number,
                "section_title": section,
                "question_text": "",
                "student_answer_raw": None,
                "teacher_mark": "incorrect",
                "marking_evidence": item.get("marking_evidence") or "该题由同目录人工核查文档序号标注为错题。",
                "evidence_status": "clear",
                "confidence": 1.0,
                "human_review": {**item, "status": "incorrect", "source_label": source_label,
                                 "source": path.name},
                "topic_inferred": False,
                "index_only": True,
                "image_candidates": candidates,
                "image_hashes": [hashes[c] for c in candidates],
            }
        else:
            normalized = {
                "question_id": number,
                "section_title": section,
                "question_text": question,
                "student_answer_raw": item.get("student_answer") or item.get("student_answer_raw") or None,
                "teacher_mark": "incorrect",
                "marking_evidence": item.get("marking_evidence") or "该题由同目录人工核查文档明确列为错题。",
                "evidence_status": "clear",
                "confidence": 1.0,
                "human_review": {**item, "status": "incorrect", "source_label": source_label},
                "topic_inferred": bool(item.get("topic_inferred")),
            }
            if item.get("answer") or item.get("correct_answer"):
                normalized["human_review"]["answer"] = item.get("answer") or item.get("correct_answer")
            if item.get("analysis") or item.get("diagnosis"):
                normalized["human_review"]["diagnosis"] = item.get("diagnosis") or item.get("analysis")
        by_image.setdefault(name, []).append(normalized)

    image_sets = []
    for name, questions in by_image.items():
        image_sets.append({
            "image": name,
            "image_hash": hashes[name],
            "questions": questions,
        })
    result = {
        "subject": subject,
        "grade": grade,
        "source": path.name,
        "path": str(path),
        "images": image_sets,
    }
    if index_only:
        result["index_only"] = True
    return result


def load_manual_review_for_task(
    folder: str | Path, *, subject: str, grade: str,
) -> dict[str, Any] | None:
    """Load the same folder-local authoritative list for any supported subject."""
    return load_manual_review_document(folder, subject=subject, grade=grade)
