"""Deterministic builders shared by math and language premium materials.

No model is called here.  Python validates/normalises structured model output,
maps it into the premium document schema, and derives objective fields such as
photo coverage, counts and pending-review notes.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from .material import MaterialData


THEMES = {
    ("三年级", "数学"): dict(primary="123F4D", accent="D8794B", accent_light="FFD3AE", light="EEF6F5", tint="FFF2E6", line="D3E3E1"),
    ("三年级", "语文"): dict(primary="61343E", accent="C4674A", accent_light="FFD6BF", light="FBF2EF", tint="F7EBDD", line="E8D7D1"),
    ("三年级", "英语"): dict(primary="29456F", accent="DE7559", accent_light="FFD5C4", light="EEF4FB", tint="FFF1EA", line="D5E0EF"),
    ("四年级", "数学"): dict(primary="193E5C", accent="C48A32", accent_light="FFE1A8", light="EEF5FA", tint="FFF6E6", line="D5E1EA"),
    ("四年级", "语文"): dict(primary="3F394F", accent="B45E4C", accent_light="F8D4C6", light="F5F1F7", tint="FBEFE7", line="DED7E4"),
    ("四年级", "英语"): dict(primary="373E76", accent="C48537", accent_light="FFE0A9", light="F0F1FA", tint="FFF5E7", line="D9DCEC"),
}
DEFAULT_THEME = dict(primary="24465C", accent="C57A4B", accent_light="FFD5B5", light="EEF5F8", tint="FFF3E9", line="D5E2E8")

ROUTE_BY_SUBJECT = {
    "数学": [("读证据", "先分清确错、表达提醒与批改疑点。"), ("补漏洞", "画图、标维度，不背一串答案。"), ("用方法", "每步写名称、写单位、会检验。"), ("独立做", "练习从新页开始，答案独立成页。")],
    "语文": [("照镜子", "分清错字、表达不完整与漏做。"), ("辨字义", "偏旁和部件，是最好的记忆钩子。"), ("用标点", "先说清位置，再用对语气。"), ("会读写", "用事实说品质，用细节写经历。")],
    "英语": [("查形式", "名词先看数，动词先看搭配。"), ("读语境", "对话前后照应，不凭感觉。"), ("用搭配", "固定短语整块记，用到句子里。"), ("独立做", "先做后对，错题说出判断线索。")],
}
PREFLIGHT = {
    "数学": "本册把“独立可证的数学错误”“方法待复核”“表达不完整”与“批改疑点”分开处理；看不清的批注不硬判，先核验再订正。",
    "语文": "本册只把可由字义、字形、标点规则或文本依据确认的条目列为错题；空白、涂改或批注不清处标为待核对。",
    "英语": "本册只整理非听力题；听力部分已跳过，不解析、不记入题目记录。红笔订正与独立作答分开，不把订正当作独立掌握。",
}
ERROR_TITLES = {
    "数学": "错题精讲：把卡住的一步讲透",
    "语文": "错题精讲：把“差一点”变成“写准确”",
    "英语": "错题精讲：把红叉变成会用的方法",
}


def clean(value: Any, limit: int = 2000) -> str:
    if not isinstance(value, str):
        return ""
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", value)
    return value.strip()[:limit]


def clean_list(value: Any, limit: int = 20, item_limit: int = 1200) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value[:limit] if (text := clean(item, item_limit))]


def rows(value: Any, limit: int = 20, width_limit: int = 8) -> list[list[str]]:
    if not isinstance(value, list):
        return []
    output = []
    for row in value[:limit]:
        if isinstance(row, list):
            cleaned = [clean(cell, 500) for cell in row[:width_limit]]
            if cleaned and any(cleaned):
                output.append(cleaned)
    return output


def theme_for(grade: str, subject: str) -> dict:
    return dict(THEMES.get((grade, subject), DEFAULT_THEME))


def date_label(task: dict) -> tuple[str, str]:
    raw = clean(task.get("source_date"), 40) or "本周末"
    numbers = [int(x) for x in re.findall(r"\d+", raw)]
    year = clean(task.get("created_at"), 10)[:4]
    if len(numbers) >= 2:
        month, day = numbers[-2], numbers[-1]
        issue = f"{year or '2026'} · {month:02d} / {day:02d}"
        return raw, issue
    return raw, f"{year or '2026'} · WEEKEND"


def public_ref(value: Any, sources: dict[str, str]) -> str:
    """Replace internal Q001 style refs by readable source labels in prose."""
    return re.sub(r"Q\d{3}(?:-\d+)?", lambda m: sources.get(m.group(0), "相关卷面题"), str(value or ""))


def photo_label(recognized_item: dict) -> tuple[str, str]:
    name = clean(recognized_item.get("file"), 120)
    parsed = recognized_item.get("parsed") or {}
    title = clean(parsed.get("page_title") or parsed.get("image_summary"), 46)
    return name, title


def build_source_line(task: dict, recognized: list[dict], failures: list[str]) -> str:
    parts = []
    for item in recognized:
        name, title = photo_label(item)
        parts.append(f"{name}（{title}）" if title and title != name else name)
    parts.extend(f"{n}（未识别）" for n in failures)
    body = "、".join(parts)
    if len(body) > 220:
        body = body[:217] + "…"
    return f"{task.get('grade') or ''}{task.get('subject') or ''} {task.get('source_date') or ''}，共 {len(recognized) + len(failures)} 张：{body}"


def build_coverage(recognized: list[dict], cases: list, modules: list[dict], subject: str,
                   error_no_by_case: dict[str, str] | None = None) -> list[list[str]]:
    """Map every source photo to its activities and corresponding material."""
    by_image = defaultdict(list)
    for case in cases:
        by_image[case.question.image].append(case)
    module_titles = [clean(m.get("title"), 24) for m in modules if isinstance(m, dict)]
    covered_rows = []
    for item in recognized:
        name, title = photo_label(item)
        label = f"{name}｜{title}" if title and title != name else name
        if len(label) > 26:
            label = label[:24] + "…"
        parsed = item.get("parsed") or {}
        q_list = parsed.get("questions") if isinstance(parsed.get("questions"), list) else []
        sections = []
        for q in q_list:
            if not isinstance(q, dict):
                continue
            s = clean(q.get("section_title") or q.get("question_type") or q.get("question_id"), 16)
            if s and s not in sections:
                sections.append(s)
            if len(sections) >= 3:
                break
        content = "、".join(sections) if sections else f"识别 {len(q_list)} 个题条"
        if len(content) > 36:
            content = content[:34] + "…"
        links = []
        for case in by_image.get(name, []):
            if case.status == "incorrect" and case.id:
                display = (error_no_by_case or {}).get(case.id, "待人工讲解")
                if display not in links:
                    links.append(display)
        link_text = "错题 " + "、".join(links[:3]) if links else ""
        topic_candidates = []
        for case in by_image.get(name, []):
            if case.status == "incorrect" and case.topic and case.topic not in topic_candidates:
                topic_candidates.append(case.topic)
        if not link_text:
            matched = [t for t in module_titles if any(t in x for x in topic_candidates)]
            link_text = ("模块 " + "、".join(matched[:2])) if matched else "背景与正确证据"
        covered_rows.append([label, content, link_text])
    return covered_rows


def base_stats(recognized: int, errors: int, modules: int, exercises: int) -> list[list[str]]:
    return [
        [f"{recognized:02d}", "张作业照片 · 逐页核对"],
        [f"{errors:02d}", "道典型门诊 · 错因归位"],
        [f"{modules:02d}", "张方法卡 · 讲练结合"],
        [f"{exercises:02d}", "道分层练习 · 独立过关"],
    ]


def build_cover(task: dict, theme_subject: str, tagline: str, blurb: str, stats: list, exercise_total_note: str = "") -> dict:
    _, issue = date_label(task)
    route = ROUTE_BY_SUBJECT.get(theme_subject, ROUTE_BY_SUBJECT["数学"])
    return {
        "title": "周末辅导教材",
        "grade_subject": f"{task.get('grade') or ''} · {task.get('subject') or ''}",
        "issue": issue,
        "tagline": tagline,
        "blurb": blurb,
        "stats": [(a, b) for a, b in stats],
        "route": [(f"{i:02d}", title, text) for i, (title, text) in enumerate(route, 1)],
    }


def _strip_step_prefix(step: str) -> str:
    """去掉模型自带的步骤编号，避免排版后出现“① 1. ...”重复编号。"""
    text = str(step or "").strip()
    patterns = (
        r"^[①②③④⑤⑥⑦⑧⑨⑩]\s*",
        r"^(?:\(?\d+[\.、\)]|[（(]\d+[）)])\s*",
        r"^第(?:[一二三四五六七八九十]+|\d+)步\s*[:：、.]?\s*",
    )
    changed = True
    while changed and text:
        changed = False
        for pattern in patterns:
            updated = re.sub(pattern, "", text, count=1)
            if updated != text:
                text = updated.strip()
                changed = True
    return text


def number_steps(steps, original: str = ""):
    """Render step markers without colliding with circled sentence numbers in the stem."""
    if not isinstance(steps, (list, tuple)):
        return steps
    circled = "①②③④⑤⑥⑦⑧⑨⑩"
    use_arabic = bool(re.search(r"[①②③④⑤⑥⑦⑧⑨⑩]", original or ""))
    numbered = []
    for step in steps:
        cleaned = _strip_step_prefix(step)
        if not cleaned:
            continue
        index = len(numbered)
        marker = f"{index + 1}." if use_arabic or index >= len(circled) else circled[index]
        numbered.append(f"{marker} {cleaned}")
    return numbered


def clean_error_cards(cases: list, meta_by_ref: dict, subject: str) -> list[dict]:
    cards = []
    for index, case in enumerate(cases, 1):
        meta = meta_by_ref.get(case.id, {})
        label = clean(meta.get("label"), 20) or (case.topic or "典型错题")
        title = clean(meta.get("headline"), 30) or clean(case.topic, 30) or f"典型错题 {index}"
        tag = clean(meta.get("tag"), 80) or f"{case.source}｜{case.topic or '知识点'}｜{case.diagnosis[:44]}"
        steps = case.steps if isinstance(case.steps, list) else [str(case.steps)]
        cards.append({
            "no": f"{index:02d}",
            "label": label,
            "title": title,
            "tag": tag,
            "source": case.source,
            "original": case.stem,
            "mine": case.original or "未见清晰作答（待核对原卷）。",
            "diagnosis": case.diagnosis or "这一步需要结合原卷再核对。",
            "steps": [s for s in steps if s] or ["先独立重做，再对照原解检查每一步。"],
            "answer": case.answer or "待核对",
            "answer_fix": clean(meta.get("answer_note"), 120),
            "check_label": "检验与迁移",
            "check": case.check or "换一道同类题独立完成，并说出判断依据。",
        })
    return cards


def section_numbers(doc_data: dict) -> dict[str, str]:
    """Assign consecutive section numbers based on the sections actually present."""
    order = (
        ("overview", doc_data.get("overview") is not None),
        ("errors", bool(doc_data.get("errors"))),
        ("manual_review", bool(doc_data.get("manual_review"))),
        ("modules", bool(doc_data.get("modules"))),
        ("practice", bool(doc_data.get("practice"))),
        ("study", bool(doc_data.get("study"))),
        ("parent", bool(doc_data.get("parent"))),
    )
    result: dict[str, str] = {}
    number = 0
    for key, present in order:
        if present:
            number += 1
            result[key] = f"{number:02d}"
    result["answers"] = "附"
    return result


def build_manual_review(questions: list, cases: list, selected: list) -> list[dict]:
    """Lossless complement of detailed teaching; never publish rejected reasoning."""
    selected_keys = {(c.question.ref, c.part) for c in selected}
    by_ref = defaultdict(list)
    for case in cases:
        by_ref[case.question.ref].append(case)
    items = []
    seen = set()
    for question in questions:
        reviewed = by_ref.get(question.ref, [])
        approved = getattr(question, "human_review", {}) or {}
        if approved.get("status") == "correct":
            continue
        for case in reviewed or [None]:
            key = (question.ref, case.part if case else "")
            if key in selected_keys or key in seen:
                continue
            marked_wrong = question.teacher_mark in {"incorrect", "corrected"}
            unresolved = case is None or case.status in {"uncertain", "unanswered"}
            wrong = case is not None and case.status == "incorrect"
            if not (marked_wrong or unresolved or wrong or (case and case.conflict)):
                continue
            seen.add(key)
            # Prefer original recognition over a rejected model rewrite.
            stem = question.question or (case.stem if case else "")
            context = getattr(question, "context", "") or ""
            diagram = getattr(question, "diagram", "") or ""
            items.append({
                "no": f"{len(items) + 1:02d}",
                "source": case.source if case else question.source,
                "original": stem,
                "mine": question.student_answer or "卷面作答未辨清，请结合原卷人工核对。",
                "context": context,
                "diagram": diagram,
                "question_ref": question.ref,
                "source_image": question.image,
            })
            if answer := clean(approved.get("answer"), 500):
                items[-1]["answer"] = answer
            if steps := clean_list(approved.get("steps"), 8, 500):
                items[-1]["steps"] = steps
            manual_group = clean(approved.get("manual_group"), 100)
            if not manual_group and case and case.part:
                manual_group = f"question:{question.ref}"
            if manual_group:
                items[-1]["manual_group"] = manual_group
    grouped = []
    group_positions = {}
    for item in items:
        group = item.get("manual_group")
        if not group:
            grouped.append(item)
            continue
        key = (item.get("source_image"), group)
        if key not in group_positions:
            group_positions[key] = len(grouped)
            grouped.append(item)
            continue
        target = grouped[group_positions[key]]
        target["original"] = "\n".join(filter(None, [target.get("original"), item.get("original")]))
        target["mine"] = "\n".join(filter(None, [target.get("mine"), item.get("mine")]))
        target["answer"] = "\n".join(filter(None, [target.get("answer"), item.get("answer")]))
        target["steps"] = (target.get("steps") or []) + (item.get("steps") or [])
    return grouped


def attach_manual_source_images(material: MaterialData, task: dict) -> None:
    """Keep diagrams and handwriting printable; never reintroduce English audio pages."""
    if not material.manual_review or task.get("subject") == "英语":
        return
    import base64
    from io import BytesIO
    from pathlib import Path
    from PIL import Image, ImageOps

    root = Path(task.get("source_folder") or "").resolve()
    pictures = []
    for name in dict.fromkeys(item.get("source_image", "") for item in material.manual_review):
        path = (root / name).resolve()
        if not name or path.parent != root or not path.is_file():
            continue
        try:
            with Image.open(path) as original:
                image = ImageOps.exif_transpose(original).convert("RGB")
                image.thumbnail((2200, 3000))
                buffer = BytesIO()
                image.save(buffer, format="JPEG", quality=90)
            pictures.append({"name": name, "width_cm": min(17.8, 23 * image.width / image.height),
                             "data_uri": "data:image/jpeg;base64," +
                             base64.b64encode(buffer.getvalue()).decode("ascii")})
        except (OSError, ValueError):
            continue
    material.manual_review_sources = pictures
    if material.premium:
        material.premium["manual_review_sources"] = pictures


def manual_only_material(task: dict, questions: list, cases: list) -> MaterialData:
    """An unavailable explanation must not prevent printing the original questions."""
    items = build_manual_review(questions, cases, [])
    subject = task.get("subject") or ""
    premium = {
        "grade": task.get("grade") or "小学", "subject": subject,
        "date": task.get("source_date") or "",
        "theme": theme_for(task.get("grade"), subject),
        "source": "、".join(dict.fromkeys(q.image for q in questions)),
        "preflight": PREFLIGHT.get(subject, ""),
        "cover": {"title": "作业人工核查题单",
                  "grade_subject": f"{task.get('grade') or ''} · {subject}",
                  "issue": date_label(task)[1],
                  "blurb": "本次未取得可发布的错题精讲，保留题目、卷面答案及可用的参考思路供人工核查。"},
        "overview": {"letter": ["本次保留原题、卷面记录，以及可用的参考答案与正确思路，供人工核查。"]},
        "manual_review": items,
    }
    return MaterialData(
        title="作业人工核查题单", student=task.get("student_id") or "",
        grade=task.get("grade") or "小学", subject=subject,
        date_name=task.get("source_date") or "",
        overview="本次未取得可发布的错题精讲，保留题目及可用的参考答案和思路供人工核查。",
        manual_review=items, premium=premium,
        sources=list(dict.fromkeys(q.image for q in questions)),
    )


def build_pending(cases: list, failures: list[str], extra: list[str] | None = None) -> list[str]:
    pending = []
    for case in cases:
        if case.status in {"uncertain", "unanswered"}:
            pending.append(
                f"{case.source}：{case.uncertainty or ('原图可见作答处留白，请先独立补做。' if case.status == 'unanswered' else '作答、图示或计算仍需核对。')}"
            )
    pending.extend(f"{name}：未取得可用的图片识别结果。" for name in failures)
    pending.extend(extra or [])
    return list(dict.fromkeys(pending))


def finalize_material(
    *,
    task: dict,
    premium: dict,
    subject: str,
    student: str,
    sources: list[str],
    overview_text: str,
    weak_points: list[str],
    wrong_questions: list[dict],
    pending_review: list[str],
    strengths: list[str],
    knowledge_modules: list[dict],
    exercises: dict,
    study_suggestion: str,
    study_steps: list[str],
    parent_guidance: str,
    parent_checklist: list[str],
) -> MaterialData:
    return MaterialData(
        title=f"{task.get('grade') or '学生'}{subject}｜周末补习教材",
        student=student,
        grade=task.get("grade") or "小学",
        subject=subject,
        date_name=task.get("source_date") or "",
        overview=overview_text,
        weak_points=weak_points,
        wrong_questions=wrong_questions,
        examples=[],
        exercises=exercises,
        parent_guidance=parent_guidance,
        study_suggestion=study_suggestion,
        sources=sources,
        strengths=strengths,
        pending_review=pending_review,
        knowledge_modules=knowledge_modules,
        study_steps=study_steps,
        parent_checklist=parent_checklist,
        premium=premium,
    )


def premium_from_math(
    *, task: dict, recognized: list[dict], failures: list[str], questions: list, cases: list,
    teaching: dict, modules: list[dict], exercises: dict, chosen: list, pending: list[str],
    readable=None,
) -> dict | None:
    """Return premium document data when the model produced the enriched shape.

    Older/simple model output falls back to the legacy renderer.  This is also
    why existing mocked tests keep producing the legacy document shape.
    """
    enriched = any(key in teaching for key in ("tagline", "weak_points", "study_rounds", "habits", "parent_plan", "errors"))
    if not enriched:
        return None
    readable = readable or (lambda value: str(value or ""))
    grade = task.get("grade") or "小学"
    subject = task.get("subject") or "数学"
    theme = theme_for(grade, subject)
    confirmed_incorrect = [c for c in chosen if c.status == "incorrect"]
    wrong_by_ref = {c.id: c for c in chosen}
    meta = {}
    for item in (teaching.get("errors") or []):
        if isinstance(item, dict) and clean(item.get("ref")) in wrong_by_ref:
            meta[clean(item["ref"])] = item
    cards = clean_error_cards(confirmed_incorrect, meta, subject)
    for card, case in zip(cards, confirmed_incorrect):
        if card.get("answer_fix"):
            card["answer"] = f"{card['answer']}（{card['answer_fix']}）"
    # enrich from deterministic case fields, never from internal refs in prose
    strengths_raw = []
    for item in (teaching.get("strengths") or []):
        if isinstance(item, dict) and clean(item.get("text")):
            strengths_raw.append([clean(item.get("title"), 24) or "本周闪光点", clean(readable(item.get("text")), 220)])
    if not strengths_raw:
        for case in cases:
            if case.status == "correct" and not case.conflict:
                strengths_raw.append([clean(case.topic, 20) or "掌握较稳", f"{case.source}：{clean(case.diagnosis or '作答思路清楚，结论正确。', 120)}"])
    strengths_raw = strengths_raw[:5]
    error_map = {case.id: f"{i:02d}" for i, case in enumerate(confirmed_incorrect, 1)}
    radar = []
    for item in (teaching.get("weak_points") or []):
        if isinstance(item, dict) and clean(item.get("point")):
            radar.append([
                clean(item.get("point"), 22),
                clean(readable(item.get("evidence")), 130),
                clean(readable(item.get("reason")), 130),
                clean(readable(item.get("action")), 100),
            ])
    if not radar:
        for case in confirmed_incorrect[:5]:
            radar.append([clean(case.topic, 22) or "典型卡点", clean(readable(case.diagnosis), 130), "这一步的思路或书写需要补稳。", f"重做错题并复述检验方法。"])
    goals = [clean(readable(x), 180) for x in (teaching.get("goals") or []) if clean(x)]
    if not goals:
        goals = [clean(readable(m.get("goal")), 180) or f"掌握「{clean(m.get('title'), 30)}」的方法并独立完成同类题。" for m in modules]
    if not goals:
        goals = ["能独立重做本周典型错题，并说出每一步的依据。"]
    module_data = []
    for module in modules:
        module_data.append({
            "title": clean(readable(module.get("title")), 48),
            "idea": clean(readable(module.get("idea") or module.get("goal")), 170),
            "bullets": clean_list([readable(x) for x in module.get("rules", [])], 8, 260),
            "error_refs": clean_list(module.get("error_refs", []), 24, 24),
            "table": module.get("table") if isinstance(module.get("table"), dict) else None,
            "examples": [
                {"title": clean(ex.get("title"), 50) or f"针对性例题 {i}", "q": clean(readable(ex.get("prompt")), 500),
                 "hint": clean(readable(ex.get("explanation")), 500), "a": clean(readable(ex.get("answer")), 500)}
                for i, ex in enumerate(module.get("examples", []), 1) if isinstance(ex, dict)
            ],
        })
    # tables only if shape is valid
    clean_modules = []
    for mod in module_data:
        if mod["table"]:
            tb = mod["table"]
            headers = clean_list(tb.get("headers"), 4, 30)
            body = rows(tb.get("rows"), 6, len(headers) or 4)
            body = [r + [""] * (len(headers) - len(r)) for r in body if len(r) <= len(headers)]
            mod["table"] = {"headers": headers, "rows": body} if len(headers) >= 2 and body else None
        mod["examples"] = mod["examples"][:2]
        if mod["title"] and mod["bullets"] and mod["examples"]:
            clean_modules.append(mod)
    if not clean_modules:
        return None
    practice_tiers = []
    answer_tiers = []
    labels = (("基础", "基础篇｜跟我走", "约 12 分钟"), ("巩固", "巩固篇｜自己过关", "约 18 分钟"), ("挑战", "挑战篇｜我是数学小达人", "约 18 分钟"))
    answer_items = []
    for (key, title, mins) in labels:
        items = exercises.get(key, [])
        if not items:
            continue
        practice_tiers.append({
            "title": title, "meta": mins, "hint": "先独立完成，写清步骤、单位和答句；做完后再核对答案。",
            "sections": [{"heading": "解决问题与计算", "items": [{"q": f"{i}. {ex.prompt}", "lines": max(1, ex.work_lines)} for i, ex in enumerate(items, 1)]}],
        })
        for i, ex in enumerate(items, 1):
            answer_items.append({"label": f"{key}{i}", "text": f"{ex.answer}　思路：{ex.explanation}" if ex.explanation else ex.answer})
    # group answers by level: one item per level for clean rendering
    answer_groups = []
    for key, title, _ in labels:
        items = exercises.get(key, [])
        if items:
            joined = "　".join(f"{i}. {ex.answer}" + (f"（{ex.explanation}）" if ex.explanation else "") for i, ex in enumerate(items, 1))
            answer_groups.append({"title": title.split("｜")[0], "items": [{"label": "答案与思路", "text": joined}]})
    def string_rows(raw, width: int, max_rows: int, fallback: list[list[str]]):
        out = []
        if isinstance(raw, list):
            for row in raw[:max_rows]:
                if isinstance(row, list) and len(row) >= min(2, width):
                    cleaned = [clean(readable(cell), 260) for cell in row[:width]]
                    if cleaned[0] and any(cleaned[1:]):
                        out.append(cleaned)
        return out or fallback

    study_rounds = string_rows(teaching.get("study_rounds"), 4, 3, [
        ["第一次", "读第 1—2 章，重做典型错题；完成基础篇。", "25 分钟", "□"],
        ["第二次", "读第 3 章，完成巩固篇并订正。", "25 分钟", "□"],
        ["第三次", "完成挑战篇，隔天重测错题。", "30 分钟", "□"],
    ])
    habits = string_rows(teaching.get("habits"), 2, 5, [
        ["先想再算", "圈关键词，给每一步写名称和单位。"], ["做完就验", "用另一种方法、逆运算或代入情境检查。"],
        ["错题回炉", "隔天遮住答案重做一次。"], ["说计算理", "给家长讲清每一步为什么这样算。"],
    ])
    parent_plan = string_rows(teaching.get("parent_plan"), 3, 4, [
        ["第一次", "25 分钟", "听孩子讲典型错题的思路。"], ["第二次", "25 分钟", "完成巩固练习，只看过程。"], ["第三次", "30 分钟", "挑战题与隔天重测。"],
    ])
    parent_week = string_rows(teaching.get("parent_week"), 2, 5, [
        ["当天", "订正典型错题，完成基础篇。"], ["隔一天", "遮住答案重做错题。"], ["三天后", "重做巩固篇错题。"], ["一周后", "换数字再做挑战题。"],
    ])
    total_exercises = sum(len(exercises.get(k, [])) for k in ("基础", "巩固", "挑战"))
    overview = clean(readable(teaching.get("overview")), 1000)
    letter = [f"亲爱的小同学：{overview}" if overview else "亲爱的小同学：本周我们先把会做的做稳，再把卡住的一步讲清楚。",
              f"本册依据 {len(recognized) + len(failures)} 张作业照片整理；提取 {len(questions)} 条题目记录，选出 {len(cards)} 个典型小题精讲。数字不代表整卷正确率，空白和不确定项单独列为待核对。"]
    premium = {
        "theme": theme,
        "grade": grade, "subject": subject, "date": task.get("source_date") or "",
        "source": build_source_line(task, recognized, failures),
        "preflight": PREFLIGHT[subject],
        "cover": build_cover(task, subject, clean(readable(teaching.get("tagline")), 60) or "读懂卷面　·　找准错因　·　写完验算",
                             clean(readable(teaching.get("subtitle")), 160) or "把本周的错题变成可迁移的方法，再独立完成同类题。",
                             base_stats(len(recognized) + len(failures), len(cards), len(clean_modules), total_exercises)),
        "overview": {
            "subtitle": clean(readable(teaching.get("subtitle")), 180) or "计算底子不错，常规题有方法；把失分点收回到读准、算细、验算。",
            "letter": letter, "strengths": strengths_raw,
            "coverage": build_coverage(recognized, cases, clean_modules, subject, error_map),
            "radar_note": "按本周典型错题与知识模块归因；● 为优先攻下的卡点。",
            "radar": radar[:6],
            "criteria": "只有答案与过程均有清晰证据、并经独立复核的条目用于错题精讲；卷面批改与独立解题冲突时保留待核对。",
            "goals": goals[:5],
        },
        "errors_title": ERROR_TITLES[subject], "errors_intro": "先遮住思路，试着说出“卡在哪一步”，再对照正确方法与检验。",
        "errors": cards,
        "modules_intro": "把方法变成可执行的步骤，再用针对性例题检验。",
        "modules": clean_modules,
        "practice": {
            "subtitle": "基础计算 · 关系应用 · 迁移挑战　｜　练习从新的一页开始，可整份单独打印。",
            "note": ["先独立完成，再翻到书末核对答案；每题写清步骤、单位和答句。"],
            "tiers": practice_tiers,
        },
        "answers_note": ["先核对结果，再追问每一步求什么。", "错题只改错因对应的那一步。", "隔天遮住答案重做同一题。"],
        "answers": answer_groups,
        "study": {
            "subtitle": clean(readable(teaching.get("study_suggestion")), 120) or "先画图想明白，再列式算准确。",
            "intro": [clean(readable(x), 220) for x in (teaching.get("study_intro") or []) if clean(x)] or [clean(readable(teaching.get("study_suggestion")), 220)],
            "rounds": study_rounds,
            "habits": habits,
            "media_title": clean(teaching.get("media_title"), 60) or "本次不附外部链接｜用课本、实物和纸笔更合适",
            "media": clean_list([readable(x) for x in teaching.get("media", [])], 5, 260) or ["没有把外部链接硬放进来；优先使用学校配套微课、课本和动手操作。", "看后回到纸面独立完成同类题。"],
            "challenge": clean_list([readable(x) for x in teaching.get("challenge", [])], 4, 260) or ["周末微项目｜给家长讲一道错题", "选一道错题，遮住答案给家长讲清每一步；", "记录家长追问的一个问题，第二天再独立做一次。"],
        },
        "parent": {
            "subtitle": "先让孩子讲每一步求什么，再看答案对不对。",
            "intro": clean_list([readable(x) for x in teaching.get("parent_intro", [])], 4, 260) or [clean(readable(teaching.get("parent_guidance")), 260) or "建议分三次完成，每次 25 分钟左右。"],
            "plan": parent_plan,
            "check": clean_list([readable(x) for x in teaching.get("parent_checklist", [])], 7, 220) or ["能否说清下一步求什么。", "单位、答句是否完整。", "能否用另一种方法检验。"],
            "week": parent_week,
            "quote": [clean(readable(teaching.get("parent_quote_title")), 60) or "把“又粗心”换成“你的依据是什么”", clean(readable(teaching.get("parent_quote")), 360) if isinstance(teaching.get("parent_quote"), str) else " ".join(clean(readable(x), 240) for x in (teaching.get("parent_quote") or []) if clean(x)) or "多问一句“这一步为什么这样算”，帮助孩子把错误归到可练的小动作上。"],
        },
    }
    # Reuse the already audited math legacy fields to populate the legacy view.
    weak_points = [f"{row[0]}｜{row[1]}：{row[2]}" for row in radar if len(row) >= 4]
    wrong_dicts = [{
        "question_number": card["title"], "source": case.source, "question_text": case.stem,
        "student_answer_raw": case.original, "error_reason": case.diagnosis,
        "solution": "\n".join(case.steps), "correct_answer": case.answer, "check": case.check,
        "note": " ".join(filter(None, ("卷面批改与独立解题不一致，请结合原卷复核。" if case.conflict else "", case.uncertainty))),
        "teacher_correction": case.correction,
    } for card, case in zip(cards, confirmed_incorrect)]
    legacy_modules = [{"title": m["title"], "goal": m["idea"], "rules": m["bullets"],
                       "examples": [{"title": ex["title"], "prompt": ex["q"], "answer": ex["a"], "explanation": ex["hint"]} for ex in m["examples"]]} for m in clean_modules]
    legacy_exercises = {}
    for key, title, _ in labels:
        items = exercises.get(key, [])
        legacy_exercises[key] = [type(items[0])(ex.prompt, ex.answer, ex.level, ex.explanation, ex.work_lines) for ex in items] if items else []
    premium["_legacy"] = {
        "overview_text": "\n".join(letter),
        "weak_points": weak_points, "wrong_questions": wrong_dicts, "pending_review": pending,
        "strengths": [f"{a}：{b}" for a, b in strengths_raw],
        "knowledge_modules": legacy_modules, "exercises": legacy_exercises,
        "study_suggestion": premium["study"]["subtitle"],
        "study_steps": [f"{clean(r[0])}：{clean(r[1])}" for r in study_rounds if isinstance(r, list) and len(r) >= 2],
        "parent_guidance": " ".join(premium["parent"]["intro"]),
        "parent_checklist": premium["parent"]["check"],
    }
    return premium
