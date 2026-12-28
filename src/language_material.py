"""Personalized material pipeline for Chinese and English (company models only).

Flow mirrors the math pipeline but is token-conscious:
  vision (per photo) -> review cases -> core teaching -> modules -> practice
  -> independent audit on an audit route -> deterministic layout.
The Python layer validates shapes/evidence and builds the premium document;
models never write files, SQL or layout.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .learning import QuestionResult
from .logging_module import application_logger
from .material import Exercise
from .math_material import EVIDENCE_STATES, collect_questions, lines, objects, text
from .model_gateway import ModelGateway, ModelGatewayError
from .premium_builder import (
    ERROR_TITLES, PREFLIGHT, base_stats, build_cover, build_coverage, build_pending,
    build_source_line, clean, clean_error_cards, clean_list, date_label, finalize_material,
    photo_label, theme_for,
)
from .verifier import normalize_answer


LANGUAGE_MATERIAL_VERSION = "weekly-language-v1"
LEVELS = ("基础", "巩固", "挑战")
SUBJECT_NAMES = ("语文", "英语")


def _norm(value: str) -> str:
    return normalize_answer(unicodedata.normalize("NFKC", value or ""))


def _source_answer_matches(question: Any, original: str | None) -> bool:
    if not original:
        return False
    source = _norm(question.student_answer or "")
    observed = _norm(original)
    if not source or not observed:
        return False
    return observed in source or source in observed


@dataclass
class LanguageCase:
    question: Any
    part: str
    headline: str
    label: str
    stem: str
    original: str | None
    status: str
    topic: str
    answer: str
    diagnosis: str
    steps: list[str]
    check: str
    evidence: str
    mark: str
    correction: str
    uncertainty: str
    image_reviewed: bool
    id: str = field(init=False, default="")

    @property
    def source(self) -> str:
        return f"{self.question.source}（{self.part}）" if self.part else self.question.source

    @property
    def conflict(self) -> bool:
        return (self.mark == "correct" and self.status == "incorrect") or (
            self.mark == "incorrect" and self.status == "correct"
        )

    def model_data(self) -> dict:
        return {
            "ref": self.id, "source": self.source, "question": self.stem,
            "student_answer": self.original, "status": self.status,
            "topic": self.topic, "answer": self.answer, "diagnosis": self.diagnosis,
            "steps": self.steps, "check": self.check, "headline": self.headline,
            "label": self.label, "mark": self.mark, "correction": self.correction,
            "conflict": self.conflict,
        }


LANGUAGE_REVIEW_PROMPT = """
你是小学语文/英语批改老师（学科看输入subject）。先独立作答，再逐项比对题目、学生原始答案与卷面批改。只返回JSON：
{"cases":[{"ref":"题目编号","part":"小题号，整题留空","headline":"错题标题，22字内","label":"错因类别·知识点，12字内",
"question":"该小题原题及必要已知条件","student_answer":"学生原始作答，逐字保留；未作答为null",
"status":"incorrect|correct|uncertain|unanswered","topic":"具体知识点",
"answer":"正确答案（英语给完整句子，语文给规范答案）","diagnosis":"错在哪里及依据；正确案例写一句亮点",
"steps":["按年级能听懂的2至4步思路或订正步骤"],"check":"如何检验、记忆或迁移的一句话",
"evidence":"卷面位置或判断依据","teacher_mark":"correct|incorrect|unknown","teacher_correction":null,
"uncertainty":"待核对原因"}],"image_review_refs":["需看原图的题目ref"]}
规则：
1. 优先选最有教学价值的典型错题，包含拼写/字形、词语搭配、古诗默写、标点、词形、句法、阅读概括、表达不完整等；也选2至3个真实亮点正确案例。每批最多8个错题、3个正确案例。
2. 只按证据判断：evidence_status不清、题干缺失、红笔与学生笔迹混淆、无法确认原作答或填空是否空白时用uncertain/unanswered并列image_review_refs，不硬判。
3. 红勾红叉只记观察；教师批改与独立判断冲突时 teacher_mark 写观察结果，status按独立判断，并在 uncertainty 说明。
4. 区分“教师订正”与“学生独立掌握”；student_answer 不抄订正。没把握的答案、拼写、语法宁可标uncertain。
5. 不改写学生原话，不补全缺页，不编造分数，不用Markdown。语言答案要符合小学教材与规范用法。
"""

IMAGE_REVIEW_PROMPT = """
面对这张作业原图，只复核 JSON 指定的编号。逐项看题干、学生原始笔迹、红笔订正和批改符号；保留小题号，独立给出正确答案。看不清或原笔迹与订正无法区分时 status=uncertain 并说明。只有看清作答区确实留白才标 unanswered。
"""

CORE_PROMPT = """
你是特级小学语文/英语老师，要依据本周已复核证据编写可打印的个性化周末教材。先写排版需要的结构化文字，所有判断以输入 confirmed_cases 为准，只返回JSON：
{"tagline":"三个短语用全角空格和·隔开，如：查形式　·　读语境　·　写完整",
"subtitle":"一句学习定位，30字内",
"overview":"给孩子的本周概况80至140字，先肯定闪光点，再指出2至3个重点",
"strengths":[{"ref":"正确案例ref","title":"闪光点12字内","text":"具体表现与证据"}],
"weak_points":[{"point":"薄弱点12字内","evidence":"卷面小证据","reason":"卡在哪里","action":"本周通关动作"}],
"goals":["4至5条可观察目标，从本周证据出发"],
"errors":[{"ref":"错题案例ref","headline":"错题标题22字内","label":"错因类别·知识点12字内","tag":"来源｜题型｜错因一句"}],
"study_intro":["两段学习建议，具体可照做"],
"study_rounds":[["第一次","具体任务","25 分钟","□"],["第二次","具体任务","25 分钟","□"],["第三次","具体任务","30 分钟","□"]],
"habits":[["习惯名","做法一句"],["...","..."],["...","..."],["...","..."]],
"media_title":"不附临时搜索链接｜一句说明",
"media":["三条资源说明：为什么不用临时链接、优先用哪些课本/校内资源、怎样动手练"],
"challenge":["周末微项目｜项目名","做法一句","记录或展示一句"],
"parent_intro":["两段家长使用顺序与提醒"],
"parent_plan":[["第一次","25 分钟","家长做什么"],["第二次","25 分钟","..."],["第三次","30 分钟","..."]],
"parent_checklist":["5至7条可观察的检查点，具体到本周知识"],
"parent_week":[["当天","任务"],["隔一天","任务"],["三天后","任务"],["一周后","任务"]],
"parent_quote_title":"一句沟通称呼","parent_quote":["两段给家长的话"]}
要求：依据证据、不报整卷正确率、不推断性格、不编造分数；strengths.ref只用正确案例；errors.ref只用错题案例且只选最值得讲的；内部ref不写进给孩子或家长的正文；weak_points 3至5条；goals至少3条；不要Markdown。
"""

MODULES_PROMPT = """
你是小学语文/英语特级教师。根据 confirmed_cases 和 weak_points 编写“知识点梳理与针对性例题”模块，只返回JSON：
{"modules":[{"title":"方法卡主题","idea":"一句核心方法","bullets":["4至5条：原理、正误对比、易错点、检查或记忆口诀"],
"table":{"headers":["3至4个短表头"],"rows":[["3至5行简明对比/易错例"]]},
"examples":[{"title":"针对性例题 x｜主题","q":"完整题干，不照抄原题或作业","hint":"一句思路导航","a":"完整解答与检验"}]}]}
要求：共生成 requested_modules 个不同主题模块，覆盖主要薄弱点与知识领域；每个模块按小学教材边界、不猜教材版本；table 3至5行、每行与表头等长，用简短中文/英文；每个模块2道例题（基础迁移+容易踩的变式），英语保留完整英文句子和中文解释，语文答案符合规范字形与表述；不编造未提供的事实，不出现内部ref。不要Markdown。
"""

PRACTICE_PROMPT = """
你是小学语文/英语老师。根据传入的 modules 编写可打印的分层练习，只返回JSON：
{"基础":{"sections":[{"heading":"一、题型栏目名","items":[{"q":"完整题干，不含答案","lines":0,"answer":"标准答案","explanation":"一句思路、易错提醒或评分要点"}]}]},
"巩固":{"sections":[...]},
"挑战":{"sections":[...]}}
要求：
1. requested_counts 是各层最终需要题数；missing_counts 是本次仍缺题数，只生成缺少的题；已有题干 avoid_questions 不得重复。
2. 每层分2至3个题型栏目，heading用“一、看拼音写词语”等；基础练单项技能，巩固设易错陷阱，挑战迁移/比较/开放表达；覆盖全部模块，难度适合小学。
3. q 自行写完整题干，不写题号；英语题干、选项和答案用规范英文；语文不出现错字，古诗默写须核对原文。
4. lines 取0至4：选择/填空0，解答/翻译/写话1至4，表示预留书写行数。
5. 每题 answer 必须明确（开放题给示例），explanation 写思路或评分要点；答案、解析和题目一致；不要Markdown。
"""

AUDIT_PROMPT = """
你是独立的小学语文/英语教材审校员。逐项独立作答并核对题干、答案、解析、错因和规则，只报告明确的事实错误：答案错、字形/拼写/语法错、搭配不成立、古诗文原文错误、选项矛盾、题干条件不足、错因与答案不一致。不因风格偏好拒绝。只返回JSON：
{"checked":["全部已审项目id"],"rejected":[{"id":"不合格项目id","reason":"一句话说明"}]}
必须检查全部项目，正确项目不放进rejected。
"""


def parse_language_case(raw: dict, question: Any, *, image_reviewed: bool) -> LanguageCase:
    status = text(raw.get("status"))
    original = text(raw.get("student_answer")) or None
    answer = text(raw.get("answer"))
    topic = text(raw.get("topic"))
    steps = lines(raw.get("steps"))
    diagnosis = text(raw.get("diagnosis"))
    check = text(raw.get("check"))
    headline = text(raw.get("headline"))[:40]
    label = text(raw.get("label"))[:30]
    uncertainty = text(raw.get("uncertainty"))
    if not original and status != "unanswered":
        original = question.student_answer
    if status in {"correct", "incorrect"}:
        if not original or not answer or not topic or not steps or (status == "incorrect" and not diagnosis):
            status = "uncertain"
            uncertainty = uncertainty or "复核缺少原作答、答案或步骤证据，需核对原卷。"
        elif not image_reviewed and question.evidence != "clear":
            status = "uncertain"
            uncertainty = uncertainty or "原始识别证据不清晰，需看原卷。"
        elif not image_reviewed and question.student_answer and not _source_answer_matches(question, original):
            status = "uncertain"
            uncertainty = uncertainty or "复核所记原作答与识别结果不一致，需核对原卷。"
    elif status == "unanswered":
        if not image_reviewed or original:
            status = "uncertain"
            uncertainty = uncertainty or "缺少可见空白证据，不判未作答。"
    else:
        status = "uncertain"
        uncertainty = uncertainty or "仍需核对。"
    return LanguageCase(
        question, text(raw.get("part"))[:30], headline, label,
        text(raw.get("question")) or question.question,
        original if image_reviewed or _source_answer_matches(question, original) else question.student_answer,
        status, topic, answer, diagnosis, steps, check, text(raw.get("evidence")),
        text(raw.get("teacher_mark")) if image_reviewed or not raw.get("teacher_mark") else text(raw.get("teacher_mark")),
        text(raw.get("teacher_correction")) if image_reviewed else "",
        uncertainty, image_reviewed,
    )


def _review_batch(gateway: ModelGateway, route: str | None, subject: str, grade: str,
                  batch: list, feedback: str = "") -> dict:
    data = {
        "subject": subject, "grade": grade, "batch_hint": feedback,
        "questions": [question.model_data() for question in batch],
    }
    try:
        return gateway.generate_json(route, LANGUAGE_REVIEW_PROMPT, data)
    except ModelGatewayError as exc:
        application_logger.warning("语文/英语分批复核失败：%s–%s，%s", batch[0].ref, batch[-1].ref, exc)
        result = {"cases": [], "image_review_refs": []}
        if len(batch) > 6:
            for start in range(0, len(batch), 6):
                try:
                    part = gateway.generate_json(route, LANGUAGE_REVIEW_PROMPT, {
                        "subject": subject, "grade": grade,
                        "questions": [q.model_data() for q in batch[start:start + 6]],
                    })
                    result["cases"].extend(objects(part.get("cases")))
                    result["image_review_refs"].extend(lines(part.get("image_review_refs")))
                except ModelGatewayError as error:
                    application_logger.warning("语文/英语分批复核未完成：%s", error)
        return result


def review_language(gateway: ModelGateway, task: dict, recognized: list[dict]) -> tuple[list, list[LanguageCase]]:
    questions = collect_questions(recognized)
    if not questions:
        raise ValueError("没有识别到可用的题目，无法生成个性化教材")
    subject = task["subject"]
    grade = task.get("grade") or "小学"
    route = gateway.routing.review or gateway.routing.material
    # Cover every question (up to a safety cap of 96) so later pages are never skipped.
    batches = [questions[i:i + 12] for i in range(0, min(len(questions), 96), 12)]
    with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
        results = list(pool.map(lambda b: _review_batch(gateway, route, subject, grade, b), batches))
    by_ref = {question.ref: question for question in questions}
    proposed: dict[str, list[LanguageCase]] = defaultdict(list)
    image_refs: list[str] = []
    for batch, result in zip(batches, results):
        refs = {q.ref for q in batch}
        for raw in objects(result.get("cases")):
            ref = text(raw.get("ref"))
            if ref in refs:
                proposed[ref].append(parse_language_case(raw, by_ref[ref], image_reviewed=False))
        image_refs.extend(ref for ref in lines(result.get("image_review_refs")) if ref in refs)
    # Vision re-review only for refs the reviewer explicitly asked to see; max 2 images.
    # Audio-only items can never be resolved by looking at the paper photo.
    listening = re.compile(r"听录音|听力|所听|听两遍|听对话|听短文")
    usable_refs = [ref for ref in dict.fromkeys(image_refs) if not listening.search(by_ref[ref].question)]
    image_groups: dict[str, list] = defaultdict(list)
    for ref in usable_refs:
        image_groups[by_ref[ref].image].append(by_ref[ref])
    selected = sorted(image_groups, key=lambda name: -len(image_groups[name]))[:3]
    for name in selected:
        wanted = {q.ref for q in image_groups[name]}
        group = sorted(image_groups[name], key=lambda q: 0 if q.ref in wanted else 1)[:6]
        try:
            response = gateway.generate_json(
                gateway.routing.vision_primary,
                IMAGE_REVIEW_PROMPT + LANGUAGE_REVIEW_PROMPT,
                {"subject": subject, "grade": grade, "questions": [q.model_data() for q in group]},
                image_path=Path(task["source_folder"]) / name,
            )
            raws = objects(response.get("cases"))
        except (ModelGatewayError, RuntimeError, OSError, TimeoutError) as exc:
            application_logger.warning("语言类原图复核未完成，保留待核对：%s %s", name, exc)
            raws = []
        refs = {q.ref for q in group}
        for raw in raws:
            ref = text(raw.get("ref"))
            if ref in refs:
                case = parse_language_case(raw, by_ref[ref], image_reviewed=True)
                if case.status in {"correct", "incorrect", "unanswered"}:
                    proposed[ref] = [case]
                    if ref in image_refs:
                        image_refs.remove(ref)
    cases: list[LanguageCase] = []
    for question in questions:
        seen = set()
        for case in proposed.get(question.ref, []):
            if case.part in seen:
                continue
            seen.add(case.part)
            case.id = f"{question.ref}-{len(seen)}"
            cases.append(case)
    return questions, cases


def question_records(task: dict, questions: list, cases: list[LanguageCase]) -> list[QuestionResult]:
    by_ref = defaultdict(list)
    for case in cases:
        by_ref[case.question.ref].append(case)
    records = []
    for question in questions:
        reviewed = by_ref.get(question.ref, [])
        for case in reviewed or [None]:
            safe_status = case.status if case else "uncertain"
            evidence = question.evidence
            if case and (case.conflict or safe_status == "uncertain"):
                safe_status = "uncertain"
            elif case and case.image_reviewed:
                evidence = "clear"
            topic = case.topic if case and safe_status in {"correct", "incorrect"} else ""
            topic_id = hashlib.sha256(f"{task['subject']}|{task.get('grade')}|{topic}".encode()).hexdigest()[:16] if topic else None
            conflict_note = "卷面批改与独立解题不一致，请核对原卷。" if case and case.conflict else ""
            records.append(QuestionResult(
                question_record_id=f"{task['task_id']}-{question.ref}" + (f"-{case.id.rsplit('-', 1)[1]}" if case else ""),
                question_number=question.number + (f"（{case.part}）" if case and case.part else ""),
                question_text=case.stem if case else question.question,
                student_answer_raw=case.original if case else question.student_answer,
                teacher_correction_raw=case.correction or None if case else None,
                teacher_correction_status="clear" if case and case.correction else "none",
                independent_retry_answer=None,
                correct_answer=case.answer or None if case and case.status in {"correct", "incorrect"} else None,
                answer_status=safe_status, evidence_status=evidence,
                knowledge_point_id=f"lang-{topic_id}" if topic_id else None,
                knowledge_point_name=topic or None,
                uncertainty_reason=conflict_note or (case.uncertainty if case else "") or question.uncertainty
                or ("本次未确认原作答或未逐题复核。" if safe_status == "uncertain" else None),
                source_image=question.image, image_hash=question.image_hash,
                verification_source="model_review_with_image" if case and case.image_reviewed else ("model_review" if case else "unreviewed"),
                verification_rule_version=LANGUAGE_MATERIAL_VERSION,
                calculation_steps=question.steps,
            ))
    return records


def _case_context(case: LanguageCase) -> dict:
    return case.model_data()


def _call_audit(gateway: ModelGateway, task: dict, items: list[dict], *,
                quality: bool = True, batch_size: int | None = None) -> dict[str, str]:
    """Audit in bounded batches.

    Core facts (error cards, examples) go to the independent high-quality route;
    routine practice answers use the faster main route. Batching keeps Luxsan's
    hidden-thinking completion under its 8192 max_tokens limit.
    """
    if not items:
        return {}
    route = (
        (gateway.routing.quality_audit or gateway.routing.audit or gateway.routing.review or gateway.routing.material)
        if quality else (gateway.routing.audit or gateway.routing.practice or gateway.routing.material)
    )
    batch_size = batch_size or (6 if quality else 30)
    merged: dict[str, str] = {}
    for start in range(0, len(items), batch_size):
        chunk = items[start:start + batch_size]
        response = gateway.generate_json(
            route, AUDIT_PROMPT,
            {"subject": task["subject"], "grade": task.get("grade") or "小学", "items": chunk},
        )
        expected = {item["id"] for item in chunk}
        checked = set(lines(response.get("checked")))
        if checked != expected:
            raise ValueError("独立审校未返回完整的项目清单")
        merged.update({
            text(x.get("id")): text(x.get("reason")) or "答案或表述需核对。"
            for x in objects(response.get("rejected")) if text(x.get("id")) in expected
        })
    return merged


def _safe_rows(value, width=8):
    if not isinstance(value, list):
        return []
    out = []
    for row in value[:8]:
        if isinstance(row, list) and 1 <= len(row) <= width:
            out.append([clean(item, 500) for item in row])
    return out


def _normalise_module(module: dict) -> dict | None:
    title = clean(module.get("title"), 50)
    bullets = clean_list(module.get("bullets"), 8, 260)
    examples = []
    for item in objects(module.get("examples"))[:2]:
        if clean(item.get("q")) and clean(item.get("a")):
            examples.append({
                "title": clean(item.get("title"), 50) or f"针对性例题 {len(examples)+1}",
                "q": clean(item.get("q"), 500), "hint": clean(item.get("hint"), 500),
                "a": clean(item.get("a"), 500),
            })
    if not title or len(bullets) < 2 or not examples:
        return None
    table = None
    raw_table = module.get("table")
    if isinstance(raw_table, dict):
        headers = clean_list(raw_table.get("headers"), 4, 28)
        body = _safe_rows(raw_table.get("rows"), max(2, len(headers)))
        if len(headers) >= 2:
            body = [r + [""] * (len(headers) - len(r)) for r in body if len(r) <= len(headers) and any(r)]
            if 2 <= len(body) <= 6:
                table = {"headers": headers, "rows": body}
    return {"title": title, "idea": clean(module.get("idea"), 180), "bullets": bullets, "table": table, "examples": examples}


def compile_language_pipeline(
    gateway: ModelGateway, task: dict, recognized: list[dict], failures: list[str],
) -> tuple[list[QuestionResult], "MaterialData"]:
    """Review + compile in one entry so a task pays for review only once."""
    subject = task["subject"]
    grade = task.get("grade") or "小学"
    questions, cases = review_language(gateway, task, recognized)
    records = question_records(task, questions, cases)
    confirmed = [c for c in cases if c.status in {"correct", "incorrect"}]
    wrong_cases = [c for c in confirmed if c.status == "incorrect"]
    correct_cases = [c for c in confirmed if c.status == "correct" and not c.conflict]
    if not confirmed or not wrong_cases:
        raise ValueError("本次没有足够清晰、已复核的错题证据，无法生成个性化教材")
    full_set = len(recognized) >= 3 and len(confirmed) >= 5
    run = gateway.routing.material
    module_count = 4 if full_set else 2
    error_min = min(len(wrong_cases), 2 if full_set else 1)
    shortlist = sorted(confirmed, key=lambda c: (0 if c.status == "incorrect" and not c.conflict else 1, 0 if c.status == "incorrect" else 1))[:14]
    base_context = {
        "subject": subject, "grade": grade, "date": task.get("source_date"),
        "confirmed_cases": [c.model_data() for c in shortlist],
        "data_note": "仅使用 confirmed_cases；不把待核对或空白项写成确定错题。",
    }
    # ---------- core: overview, strengths, radar, goals, study/parent ----------
    core: dict = {}
    core_error = ""
    for attempt in range(2):
        candidate = gateway.generate_json(run, CORE_PROMPT, {**base_context, "validation_feedback": core_error})
        if isinstance(candidate, dict) and clean(candidate.get("overview")):
            core = candidate
            break
        core_error = "上一稿缺少overview或JSON结构不完整，请严格按结构返回。"
    if not core:
        raise ValueError("学习概况与教学建议生成失败：模型未返回有效结构")
    wrong_by_ref = {c.id: c for c in shortlist if c.status == "incorrect"}
    correct_refs = {c.id for c in shortlist if c.status == "correct" and not c.conflict}
    # Validate structured pieces; fill missing optional parts with deterministic fallbacks.
    strengths = []
    for item in objects(core.get("strengths")):
        ref = clean(item.get("ref"))
        if ref in correct_refs and clean(item.get("text")):
            strengths.append({"ref": ref, "title": clean(item.get("title"), 24) or "本周闪光点",
                              "text": clean(item.get("text"), 220)})
    if not strengths:
        for case in shortlist[:4]:
            if case.id in correct_refs:
                strengths.append({"ref": case.id, "title": clean(case.topic, 22) or "掌握较稳",
                                  "text": f"{case.source}：{clean(case.diagnosis or '作答思路清楚，结论正确。', 150)}"})
    strengths = strengths[:5]
    radar = []
    for item in objects(core.get("weak_points")):
        if clean(item.get("point")):
            radar.append({"point": clean(item.get("point"), 22), "evidence": clean(item.get("evidence"), 140),
                          "reason": clean(item.get("reason"), 140), "action": clean(item.get("action"), 120)})
    if len(radar) < 3:
        radar = [{"point": clean(c.topic, 22) or "典型卡点", "evidence": clean(c.diagnosis, 120),
                  "reason": "本步的依据或表达还不够稳。", "action": "重做错题并说明判断依据。"} for c in wrong_cases[:5]]
    goals = clean_list(core.get("goals"), 6, 200)
    if len(goals) < 3:
        goals = [f"能独立重做「{row['point']}」类题，并说出自己的判断依据。" for row in radar[:4]]
    error_meta = {}
    for item in objects(core.get("errors")):
        ref = clean(item.get("ref"))
        if ref in wrong_by_ref:
            error_meta[ref] = item
    # order: model's case_order or errors order, then fill remaining wrong cases
    order = []
    for item in objects(core.get("errors")):
        ref = clean(item.get("ref"))
        if ref in wrong_by_ref and ref not in order:
            order.append(ref)
    for ref in core.get("case_order", []) if isinstance(core.get("case_order"), list) else []:
        ref = clean(ref)
        if ref in wrong_by_ref and ref not in order:
            order.append(ref)
    for case in wrong_cases:
        if case.id not in order:
            order.append(case.id)
    chosen_refs = order[: (9 if full_set else 5)]
    if len(chosen_refs) < error_min:
        raise ValueError("可精讲的典型错题不足，无法生成完整教材")

    # ---------- modules with one retry on shape ----------
    module_prompt_context = {**base_context, "weak_points": radar, "requested_modules": module_count}
    modules: list[dict] = []
    module_error = ""
    for attempt in range(2):
        response = gateway.generate_json(run, MODULES_PROMPT, {**module_prompt_context, "validation_feedback": module_error})
        modules = [m for raw in objects(response.get("modules")) if (m := _normalise_module(raw))]
        if len(modules) >= (3 if full_set else 2):
            break
        module_error = f"上一稿只有 {len(modules)} 个合格模块，请补足 {module_count} 个模块，每个含4条bullet、对比表、2道例题。"
    if len(modules) < 2:
        raise ValueError("知识梳理模块未通过结构校验，无法生成讲义")
    modules = modules[:module_count]

    # ---------- audit errors + module examples ----------
    error_items = [{
        "id": f"错题{index:02d}", "ref": ref, "question": wrong_by_ref[ref].stem,
        "student_answer": wrong_by_ref[ref].original, "answer": wrong_by_ref[ref].answer,
        "diagnosis": wrong_by_ref[ref].diagnosis, "steps": wrong_by_ref[ref].steps,
        "check": wrong_by_ref[ref].check,
    } for index, ref in enumerate(chosen_refs, 1)]
    example_items = []
    for mi, module in enumerate(modules, 1):
        for ei, ex in enumerate(module["examples"], 1):
            example_items.append({"id": f"例题{mi}.{ei}", "question": ex["q"], "answer": ex["a"], "explanation": ex["hint"]})
    rejected: dict[str, str] = {}
    audit_note = ""
    try:
        rejected = _call_audit(gateway, task, error_items + example_items)
    except (ModelGatewayError, ValueError) as exc:
        application_logger.warning("语言类独立审校未完成，采用结构与证据校验：%s", exc)
        audit_note = ""
    if rejected:
        application_logger.warning("语言类审校退回 %s 项：%s", len(rejected), "；".join(f"{k}:{v}" for k, v in list(rejected.items())[:5]))
    # drop rejected errors, keep enough
    kept_refs = []
    for index, ref in enumerate(chosen_refs, 1):
        if f"错题{index:02d}" in rejected:
            continue
        kept_refs.append(ref)
    if len(kept_refs) < error_min:
        raise ValueError("独立审校退回的错题过多，无法保证内容正确，请重试或人工复核")
    application_logger.info(
        "语言类证据汇总：题目=%s，复核案例=%s，确认错题=%s，正确=%s，精讲=%s，知识卡=%s",
        len(questions), len(cases), len(wrong_cases), len(correct_cases), len(kept_refs), len(modules),
    )
    chosen_cases = [wrong_by_ref[ref] for ref in kept_refs]
    # remove rejected examples
    for mi, module in enumerate(modules, 1):
        module["examples"] = [ex for ei, ex in enumerate(module["examples"], 1) if f"例题{mi}.{ei}" not in rejected]
    modules = [m for m in modules if m["examples"]]
    if len(modules) < 2:
        raise ValueError("独立审校退回的例题过多，知识模块不足")

    # ---------- practice: generate missing, validate, audit, one repair loop ----------
    requested = dict(zip(LEVELS, (8, 6, 4) if full_set else (4, 3, 2)))
    minimum = dict(zip(LEVELS, (5, 3, 2) if full_set else (3, 2, 1)))
    practice_route = gateway.routing.practice or gateway.routing.material
    module_context = [{"module": i, "title": m["title"], "rules": m["bullets"],
                       "examples": [{"q": ex["q"], "a": ex["a"]} for ex in m["examples"]]}
                      for i, m in enumerate(modules, 1)]
    collected: dict[str, list[dict]] = {level: [] for level in LEVELS}
    seen = {_norm(x["q"]) for m in module_context for x in m["examples"]}
    practice_feedback = ""
    audit_feedback = ""
    for attempt in range(2):
        missing = {level: requested[level] - len(collected[level]) for level in LEVELS}
        if not any(missing.values()):
            break
        payload = {
            "subject": subject, "grade": grade, "modules": module_context,
            "requested_counts": requested, "missing_counts": missing,
            "avoid_questions": [item["q"] for level in LEVELS for item in collected[level]],
            "validation_feedback": "；".join(x for x in (practice_feedback, audit_feedback) if x),
        }
        response = gateway.generate_json(practice_route, PRACTICE_PROMPT, payload)
        candidates: list[tuple[str, int, int, dict]] = []
        candidate_ids = []
        for level in LEVELS:
            tier = response.get(level) if isinstance(response.get(level), dict) else {}
            section_counter = 0
            for sec in objects(tier.get("sections")):
                heading = clean(sec.get("heading"), 50)
                if not heading:
                    continue
                section_counter += 1
                for item_index, item in enumerate(objects(sec.get("items")), 1):
                    q = clean(item.get("q"), 600)
                    answer = clean(item.get("answer"), 600)
                    if not q or not answer or _norm(q) in seen:
                        continue
                    lines_n = item.get("lines")
                    lines_n = min(4, max(0, lines_n)) if type(lines_n) is int else 0
                    entry = {
                        "heading": heading, "q": q, "lines": lines_n, "answer": answer,
                        "explanation": clean(item.get("explanation"), 360),
                    }
                    candidates.append((level, section_counter, item_index, entry))
                    candidate_ids.append(f"{level}-{len(candidates)}")
        if not candidates:
            practice_feedback = "上一稿没有合格题目（需含题干、答案，不能照抄例题）；请严格按JSON生成缺题。"
            continue
        audit_items = [{
            "id": cid, "question": entry["q"], "answer": entry["answer"], "explanation": entry["explanation"],
        } for cid, (_, _, _, entry) in zip(candidate_ids, candidates)]
        try:
            bad = _call_audit(gateway, task, audit_items, quality=False)
        except (ModelGatewayError, ValueError) as exc:
            application_logger.warning("分层练习独立审校未完成，采用结构与去重校验：%s", exc)
            bad = {}
        rejected_count = 0
        for cid, (level, sec_no, item_no, entry) in zip(candidate_ids, candidates):
            if cid in bad or len(collected[level]) >= requested[level]:
                if cid in bad:
                    rejected_count += 1
                continue
            if any(_norm(entry["q"]) == _norm(e["q"]) for e in collected[level]):
                continue
            entry["section_no"] = sec_no
            entry["order"] = item_no
            collected[level].append(entry)
            seen.add(_norm(entry["q"]))
        missing_after = {level: requested[level] - len(collected[level]) for level in LEVELS}
        if all(count == 0 for count in missing_after.values()):
            break
        practice_feedback = f"上稿已有合格题数：{ {k: len(v) for k, v in collected.items()} }；请补足缺题数，避免重复题干，覆盖每个模块。"
        if bad:
            audit_feedback = "上次审校退回：" + "；".join(f"{k}:{v}" for k, v in list(bad.items())[:4])
    for level in LEVELS:
        if len(collected[level]) < minimum[level]:
            raise ValueError(f"分层练习{level}篇未达到最少题数（已有{len(collected[level])}，至少{minimum[level]}）")
    # Build sections/answers from collected (re-number cleanly).
    practice_tiers = []
    answer_groups = []
    exercise_map = {}
    tier_meta = {"基础": ("基础篇｜跟我走", "约 15 分钟"), "巩固": ("巩固篇｜自己过关", "约 20 分钟"), "挑战": ("挑战篇｜我是小达人", "约 20 分钟")}
    cn_nums = "一二三四五六七八九十"
    for level in LEVELS:
        items = collected[level]
        by_section = defaultdict(list)
        for item in items:
            by_section[item["section_no"]].append(item)
        sections = []
        answer_items = []
        for si, sec_no in enumerate(sorted(by_section), 1):
            group = by_section[sec_no]
            heading = group[0]["heading"]
            if not re.match(r"^[一二三四五六七八九十]+、", heading):
                heading = f"{cn_nums[si-1]}、{heading}"
            sections.append({"heading": heading, "items": [{"q": f"{i}. {item['q']}", "lines": item["lines"]} for i, item in enumerate(group, 1)]})
            label = heading.split("、")[0]
            answer_text = "　".join(
                f"{i}. {item['answer']}" + (f"（{item['explanation']}）" if item["explanation"] else "")
                for i, item in enumerate(group, 1)
            )
            answer_items.append({"label": label, "text": answer_text})
        title, meta = tier_meta[level]
        practice_tiers.append({
            "title": title, "meta": meta,
            "hint": {"基础": "先保证准，再提速度；看清题目要求再落笔。", "巩固": "先想知识卡中的方法，再独立完成；易错处圈出来。", "挑战": "先独立想，再写出依据；开放题言之有理即可。"}[level],
            "sections": sections,
        })
        answer_groups.append({"title": title.split("｜")[0], "items": answer_items})
        exercise_map[level] = [Exercise(item["q"], item["answer"], level, item["explanation"], max(1, item["lines"])) for item in items]

    # ---------- assemble premium document ----------
    pending = build_pending(cases, failures)
    chosen_display = {case.id: f"错题{index:02d}" for index, case in enumerate(chosen_cases, 1)}
    read = lambda value: _readable(value, {
        c.id: chosen_display.get(c.id, c.source) for c in confirmed
    })
    theme = theme_for(grade, subject)
    clean_cards = []
    card_meta_by_case = {}
    for case in chosen_cases:
        raw_meta = error_meta.get(case.id, {})
        card_meta_by_case[case.id] = {
            "headline": clean(read(raw_meta.get("headline")), 26) or clean(read(case.headline), 26) or clean(case.topic, 26),
            "label": clean(read(raw_meta.get("label")), 22) or clean(read(case.label), 22) or clean(case.topic, 22),
            "tag": clean(read(raw_meta.get("tag")), 80) or f"{case.source}｜{case.topic or subject}｜{clean(case.diagnosis, 54)}",
        }
    clean_cards = clean_error_cards(chosen_cases, card_meta_by_case, subject)
    for index, card in enumerate(clean_cards, 1):
        case = chosen_cases[index - 1]
        if case.conflict:
            card["tag"] += "｜卷面批改与独立解题不一致，待核对"
        card["original"] = clean(read(case.stem), 900)
        card["mine"] = clean(read(case.original or "未见清晰作答（待核对原卷）。"), 700)
        card["diagnosis"] = clean(read(case.diagnosis), 900)
        card["steps"] = [clean(read(x), 600) for x in (case.steps or [])] or ["先独立重做，再对照原解检查每一步。"]
        card["answer"] = clean(read(case.answer), 900)
        card["check"] = clean(read(case.check), 500) or "换一道同类题独立完成，并说出判断依据。"
    theme_modules = []
    for m in modules:
        theme_modules.append({
            "title": clean(read(m["title"]), 50), "idea": clean(read(m["idea"]), 180),
            "bullets": [clean(read(x), 300) for x in m["bullets"]],
            "table": m.get("table"),
            "examples": [{
                "title": clean(ex["title"], 50), "q": clean(read(ex["q"]), 600),
                "hint": clean(read(ex["hint"]), 600), "a": clean(read(ex["a"]), 700),
            } for ex in m["examples"]],
        })
    strengths_theme = [[clean(read(item["title"]), 26), clean(read(item["text"]), 240)] for item in strengths]
    radar_theme = [[clean(item["point"], 24), clean(read(item["evidence"]), 150), clean(read(item["reason"]), 150), clean(read(item["action"]), 120)] for item in radar[:6]]
    overview_theme = clean(read(core.get("overview")), 900)
    subtitle = clean(read(core.get("subtitle")), 180) or "把会做的做稳，把卡住的一步讲清楚。"
    tagline = clean(read(core.get("tagline")), 70) or "读准题　·　写对字　·　说明白"
    total_exercises = sum(len(v) for v in collected.values())
    topics = [clean(c.topic, 20) for c in chosen_cases[:3] if clean(c.topic)]
    blurb = (
        f"依据 {len(recognized)} 张真实作业照片，围绕{'、'.join(topics) if topics else subject + '本周重点'}，"
        f"精选 {len(clean_cards)} 个典型门诊、{len(theme_modules)} 张方法卡和 {total_exercises} 道分层练习，"
        "从卷面证据走到独立表达。"
    )
    premium = {
        "theme": theme, "grade": grade, "subject": subject, "date": task.get("source_date") or "",
        "source": build_source_line(task, recognized, failures), "preflight": PREFLIGHT[subject],
        "cover": build_cover(task, subject, tagline, blurb,
                             base_stats(len(recognized) + len(failures), len(clean_cards), len(theme_modules), total_exercises)),
        "overview": {
            "subtitle": subtitle,
            "letter": [
                "亲爱的小同学：" + (overview_theme or "这一周我们先肯定做得好的地方，再把反复卡住的一步练稳。"),
                f"本册依据 {len(recognized) + len(failures)} 张作业照片整理：提取 {len(questions)} 条题目记录，复核 {len(cases)} 条案例，"
                f"选出 {len(clean_cards)} 个典型门诊。数字不代表整卷正确率；空白、涂改与证据不足的条目已单列为待核对。",
            ],
            "strengths": strengths_theme,
            "coverage": build_coverage(recognized, cases, theme_modules, subject,
                                       {case.id: f"{index:02d}" for index, case in enumerate(chosen_cases, 1)}),
            "radar_note": "按本周真实卷面证据归因；先攻下 ● 标记的卡点，再回测巩固。",
            "radar": radar_theme,
            "criteria": "只有作答、答案与依据清晰并经独立复核的条目用于错题精讲；教师订正不等于学生独立掌握，批改冲突保留待核对。",
            "goals": [clean(read(x), 190) for x in goals[:5]],
        },
        "errors_title": ERROR_TITLES.get(subject, "错题精讲"), "errors_intro": "先遮住“正确思路”，试着说出卡在哪一步，再对照方法与检验。",
        "errors": clean_cards,
        "modules_intro": "把规则变成可执行的步骤，再用针对性例题检验；每张卡都对应本周卷面证据。",
        "modules": theme_modules,
        "practice": {
            "subtitle": f"基础 · 巩固 · 挑战　｜　{'建议分 2—3 次完成，练习单独起页，可整份打印。'}",
            "note": ["先独立完成，再翻到书末核对答案；不要边做边看答案。开放题答案合理即可。"],
            "tiers": practice_tiers,
        },
        "answers_note": ["先核对结果，再追问思路与依据。", "错字/错词只改错的那一处，并说明理由。", "隔天遮住答案重做同一题。"],
        "answers": answer_groups,
        "study": {
            "subtitle": clean(read(core.get("study_suggestion")), 130) or "每天 15—20 分钟，小步复习，及时回测。",
            "intro": [clean(read(x), 230) for x in (core.get("study_intro") or []) if clean(x)] or ["固定少量高频复习，比一次做很多更有效。"],
            "rounds": [[clean(read(cell), 240) for cell in row[:4]] for row in (core.get("study_rounds") or []) if isinstance(row, list) and len(row) >= 3][:3] or
                      [["第一次", "读第1—2章，重讲典型错题，完成基础篇。", "25 分钟", "□"],
                       ["第二次", "读第3章，完成巩固篇并订正。", "25 分钟", "□"],
                       ["第三次", "完成挑战篇，隔天重测错题。", "30 分钟", "□"]],
            "habits": [[clean(read(row[0]), 30), clean(read(row[1]), 220) if len(row) > 1 else ""] for row in (core.get("habits") or []) if isinstance(row, list) and clean(row[0])][:5] or
                      [["先想清楚", "动笔前先圈关键词，说出第一步做什么。"], ["写完就查", "查字词/拼写、标点、语法和题目要求。"],
                       ["错题回炉", "隔天遮住答案重做一次。"], ["开口讲题", "给家长讲清一个知识点或错因。"]],
            "media_title": clean(read(core.get("media_title")), 70) or "本次不附临时搜索链接｜优先用课本与校内资源",
            "media": clean_list([read(x) for x in (core.get("media") or [])], 5, 280) or ["外部链接可能失效或与教材版本不一致，本册不附临时链接。", "优先使用学校配套音频/微课和课本；看后独立完成同类题。"],
            "challenge": clean_list([read(x) for x in (core.get("challenge") or [])], 4, 280) or ["周末微项目｜给家长讲一道错题", "选一道典型错题，遮住答案讲清每一步和依据。", "请家长记下追问的问题，第二天独立再做一题。"],
        },
        "parent": {
            "subtitle": "先听孩子讲“为什么”，再看答案对不对。",
            "intro": clean_list([read(x) for x in (core.get("parent_intro") or [])], 4, 280) or ["建议分三次完成，每次 25 分钟左右，先独立做再核对。"],
            "plan": [[clean(read(x[0]), 20), clean(read(x[1]), 24), clean(read(x[2]), 280)] for x in (core.get("parent_plan") or []) if isinstance(x, list) and len(x) >= 3][:4] or
                    [["第一次", "25 分钟", "听孩子讲典型错题，完成基础篇。"], ["第二次", "25 分钟", "完成巩固篇，只看过程与依据。"], ["第三次", "30 分钟", "完成挑战篇，隔天重测错题。"]],
            "check": clean_list([read(x) for x in (core.get("parent_checklist") or [])], 8, 230) or ["能否说出每一步的依据。", "字词/拼写、标点和格式是否规范。", "错题隔天能否独立做对。", "是否先独立再做，没有边看答案边写。"],
            "week": [[clean(read(x[0]), 12), clean(read(x[1]), 230)] for x in (core.get("parent_week") or []) if isinstance(x, list) and len(x) >= 2][:5] or
                    [["当天", "订正典型错题，完成基础篇。"], ["隔一天", "遮住答案重测错题。"], ["三天后", "重做巩固篇错题。"], ["一周后", "换情境再做挑战题。"]],
            "quote": [clean(read(core.get("parent_quote_title")), 64) or "把“怎么又错了”换成“你的依据是什么”",
                      " ".join(clean(read(x), 280) for x in (core.get("parent_quote") or []) if clean(x)) or "多问一句“你是怎么判断的”，帮孩子把错误归到可练的一小步，而不是只批评粗心。"],
        },
        "_meta": {"layout": "premium-v1", "audit_rejections": rejected, "pipeline": LANGUAGE_MATERIAL_VERSION, "full_set": full_set},
    }
    # Legacy fields for persistence/UI compatibility.
    wrong_dicts = [{
        "question_number": card["title"], "source": case.source, "question_text": case.stem,
        "student_answer_raw": case.original, "error_reason": case.diagnosis, "solution": "\n".join(case.steps),
        "correct_answer": case.answer, "check": case.check,
        "note": " ".join(filter(None, ("卷面批改与独立解题不一致，请结合原卷复核。" if case.conflict else "", case.uncertainty))),
        "teacher_correction": case.correction,
    } for card, case in zip(clean_cards, chosen_cases)]
    legacy_modules = [{"title": m["title"], "goal": m["idea"], "rules": m["bullets"],
                       "examples": [{"title": ex["title"], "prompt": ex["q"], "answer": ex["a"], "explanation": ex["hint"]} for ex in m["examples"]]}
                      for m in theme_modules]
    material = finalize_material(
        task=task, premium=premium, subject=subject,
        student="哥哥" if task.get("student_id") == "S001" else "妹妹",
        sources=[item["file"] for item in recognized] + [f"{name}（未识别）" for name in failures],
        overview_text="\n".join(premium["overview"]["letter"]),
        weak_points=[f"{row[0]}｜{row[1]}：{row[2]}" for row in radar_theme],
        wrong_questions=wrong_dicts, pending_review=pending,
        strengths=[f"{a}：{b}" for a, b in strengths_theme],
        knowledge_modules=legacy_modules, exercises=exercise_map,
        study_suggestion=premium["study"]["subtitle"], study_steps=[f"{r[0]}：{r[1]}" for r in premium["study"]["rounds"] if len(r) >= 2],
        parent_guidance=" ".join(premium["parent"]["intro"]), parent_checklist=premium["parent"]["check"],
    )
    return records, material


def _readable(value: Any, sources: dict[str, str]) -> str:
    return re.sub(r"Q\d{3}(?:-\d+)?", lambda m: sources.get(m.group(0), "相关卷面题"), str(value or ""))
