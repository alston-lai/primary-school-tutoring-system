from __future__ import annotations

import hashlib
import re
import threading
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .learning import QuestionResult
from .logging_module import application_logger
from .material import Exercise, MaterialData
from .math_rules import solve_recognized
from .model_gateway import ModelGateway, ModelGatewayError
from .recognition_experience import (
    MARKING_TRACE_RULES, MATH_VISION_RULES, READING_RULES, REVIEW_COMPLETENESS_RULES,
)
from .verifier import answer_contains_checked_result, normalize_answer, verify_math_checks


MATH_MATERIAL_VERSION = "weekly-math-v2"
LEVELS = ("基础", "巩固", "挑战")
EVIDENCE_STATES = {"clear", "partial", "blurred", "missing_page", "covered", "contradictory", "unverified"}

CHECK_FORMAT = (
    'checks 为 [{"expression":"例如 (384-6)/18","kind":"exact","result":"21"}]。'
    "expression 只能用数字、四则运算及括号（不能用等式或结论常量代替推导）；result 不带单位。"
    "有余数的整除用 kind=remainder 和 result=29余15；求整数近似用 round；"
    "至少装箱等向上取整用 ceil，装满几箱等舍掉余数用 floor；比较先计算两量的差，用 compare 和 result=<、= 或 >。"
    "例题和练习的 answer 必须写出实际结果（不能只写选项字母），且至少一个 check 与最终答案对应；"
    "数值例题 checks 的最后一条必须直接算出 answer 中的最终数字结果，例如 answer 为“28张”，最后一条 check 的 result 必须是\"28\"。"
    "纯观察、图形辨认等结论题（answer 不含数字）可把 checks 留空。"
)

REVIEW_PROMPT = """
你是小学数学批改老师。独立解题，再逐项比对题意、学生原始答案和过程。只返回 JSON：
{"cases":[{"ref":"题目编号","part":"小题号，整题留空","question":"该小题原题及必要已知条件",
"student_answer":"逐字保留该小题学生作答，未作答为null","status":"incorrect|correct|uncertain|unanswered",
"topic":"具体知识点","answer":"正确答案含单位","diagnosis":"哪一步错了及依据",
"steps":["按四年级能听懂的步骤列式"],"check":"如何用另一种办法验算",
"checks":[{"expression":"(384-6)/18","kind":"exact","result":"21"}],
"teacher_mark":"correct|incorrect|unknown","teacher_correction":null,"uncertainty":"待核对的原因"}],
"image_review_refs":["需要看原图的题目编号"]}
必须逐题复核并逐一返回，不能只挑典型而漏题；所有错题都要返回，排版时再挑选。
大题有多个小题时拆开，并保留小题号；如果输入把口算、圈答案等多小题大题合并成一条，也要按小题拆分复核并逐个判定。
正确选项、原作答、老师批改、旁注订正严格分开。
输入中的 observed_teacher_mark、observed_teacher_correction、observed_student_edit、
observed_marking_evidence 是图片识别看到的卷面痕迹，必须参考，学生自改后的最终答案才是 student_answer。
看图/高度图/线段图题：必须先依据 diagram/context 写清每个数字或箭头/括号的起点和终点——它是某个物体本身的高度/长度，
还是两个对象之间的高度差/距离差，以及谁比谁高/谁比谁长。不能把高度差当成物体高度，也不能猜标注属于哪一段；关系式要写完整。
高度差计算方向：图中较高对象 - 较低对象 = 高度差；已知较低对象和差值求较高对象用加法，已知较高对象和差值求较低对象用减法
（例如“树高369厘米、长颈鹿头顶比树顶高72厘米”则长颈鹿高=369+72=441厘米；再由“小象头顶比长颈鹿头顶低205厘米”得小象高=441-205=236厘米）。
线段图先确认每个括号两端对应哪两个地点，再判断未知段等于总长减哪一段或分段相加，不能把重叠/待求关系当成简单三段相加。
如果文字识别没有写清数字对应哪一段或谁高谁低，先列入 image_review_refs 看原图，不硬算。
如果学生列式和结果正确但漏写单位或漏写答句、老师明确圈出/箭头标注或判错，应判为 status=incorrect、topic=“作答不完整”的错题并纳入，diagnosis 写清漏了单位/答句，不能因独立答案数字相同就当成无错、uncertain 或批改冲突。
算式两侧不等或学生抄成另一数字，要指出具体那一步。
如果识别未保留题图所需尺寸、笔迹不清、作答与批改可能混合，列入 image_review_refs，
status=uncertain；不能用学生自己算式中的长度当作题图已知。没有明确空白证据不能判未作答。
非 clear 的条目不可直接判对错。没有批改信息时 teacher_mark=unknown，不从颜色猜是谁写的。
红勾或红叉仅记录观察到的符号，不评价老师对错。diagnosis 只讲数学错误，
有疑问的笔迹写入 uncertainty；student_answer 只写确实看清的部分。
steps 每项只写思路内容，不要自带①②③或1. 2.编号。
数学页批改习惯：红色短斜线/长斜线/勾常是老师逐题打勾表示正确；红色叉号×、圈出得数加箭头/问号、或明确划掉才是判错，
不要把整页对勾斜线当成错题。若独立计算正确而卷面只有红斜线勾，按 correct 记录；只有出现明确叉号/圈箭头/划掉或答案本身错误才判 incorrect。
审题五步必须执行：① 先看清题目要求求什么/选正确还是不正确的，圈出关键词；② 数清有几个小题，每个小题逐一核对，漏一个小题也要返回；
③ 找全已知条件，区分总量、每份数、份数、差值，排除无关干扰条件；④ 看图题先读清图上标注对应的起止对象和方向，再列式；
⑤ 得出答案后回读原题，检查是否回答了所问对象、单位/答句是否齐全，并用逆运算或回代验算。
""" + MARKING_TRACE_RULES + REVIEW_COMPLETENESS_RULES

IMAGE_REVIEW_PROMPT = """
面对这张作业原图，只复核 JSON 里的指定编号。逐项看题干、图表尺寸、学生原始笔迹、
批改划线、旁注订正和勾叉。保留小题号；红勾红叉只记观察事实，独立算出标准答案。
看图/高度图/线段图必须从原图重新读出每个数字、箭头和括号的起点与终点（谁到谁的高度差/距离，谁是本身高度或总长），
不能照抄输入中可能被误读的标注；口算/圈答案等多小题大题如果输入合并成一条，请按小题拆开返回。
如果原笔迹与订正无法区分、题图看不清或只有部分答案能辨认，status=uncertain 并说明。
只有看清作答区确实留白才标 unanswered。校正原先识别时说明具体不一致之处。
""" + MARKING_TRACE_RULES + READING_RULES + MATH_VISION_RULES

TEACH_PROMPT = """
你是特级小学数学老师，要给小学生和家长写可打印的周末补习讲义。只返回 JSON：
{"tagline":"三短语用全角空格和·隔开，如：审题慢一点　·　过程写清楚　·　每步都验算",
"subtitle":"一句话学习定位（30字内）",
"overview":"基于本次已核对证据的学习概况，80至140字，先肯定再指出重点",
"strengths":[{"ref":"确实答对案例编号","title":"小标题12字内","text":"孩子本周哪里做得好及证据"}],
"weak_points":[{"point":"薄弱点12字内","evidence":"卷面小证据","reason":"这次卡在哪里","action":"本周通关动作"}],
"goals":["4至5条可观察的学习目标"],
"errors":[{"ref":"错题案例编号","headline":"错题标题22字内","label":"错因类别·知识点12字内","tag":"来源页/题｜题型｜错因一句"}],
"modules":[{"title":"知识卡主题","refs":["与主题直接相关的案例编号"],
"goal":"复习后应当会做什么","idea":"一句核心方法",
"rules":["4至5条原理、易错点、检查口诀"],
"table":{"headers":["3至4列对比项"],"rows":[["3至5行简明对比或正误例"]]},
"examples":[{"title":"针对性例题 x｜主题","prompt":"新的完整例题","answer":"标准答案含单位",
"explanation":"写出每步求什么、列式及检验","checks":[]}]}],
"case_order":["最值得精讲的错题案例编号，按主题排序"],
"study_suggestion":"学生可以照做的短建议",
"study_intro":["两段可执行学习建议"],
"study_rounds":[["第一次","具体任务","25 分钟","□"],["第二次","...","25 分钟","□"],["第三次","...","30 分钟","□"]],
"habits":[["习惯名","说明"],["...","..."]],
"media_title":"不附临时搜索链接｜标题",
"media":["三条关于课本、实物或校内微课的资源说明"],
"challenge":["周末微项目｜名称","做法一句","记录或展示一句"],
"parent_guidance":"什么时候做题、怎么看过程、怎么安排重测",
"parent_intro":["两段家长使用说明"],
"parent_plan":[["第一次","25 分钟","家长做什么"],["第二次","25 分钟","..."],["第三次","30 分钟","..."]],
"parent_checklist":["5至7条可观察的检查点"],
"parent_week":[["当天","任务"],["隔一天","任务"],["三天后","任务"],["一周后","任务"]],
"parent_quote_title":"一句沟通标题","parent_quote":["两段给家长的话"]}
这是一份个性化讲义。以本周真实证据为主，每个主题都必须引用提供的案例。
模块数量参照要求；每模块至少两个有步骤的例题，基础方法和易错迁移各一。
先讲规则为什么成立，再给孩子可执行的检查办法。使用题目涉及的课程内容，不猜教材版本，
不报整张卷正确率，不引用未提供的题号，不推断性格或动机，不提供外部链接。
内部编号仅放在 refs、ref 和 case_order、errors.ref 字段，不写进给孩子或家长看的正文。
weak_points、errors、study_*、parent_* 是给优化版排版用的结构化字段，要具体、短句化。
例题应和原题改变数字或条件，题干自足；数值和单位核对后再输出。不要写 Markdown。
"""

PRACTICE_PROMPT = """
你是小学数学老师。根据提供的知识卡和卷面错法编写周末分层练习，只输出 JSON：
{"基础":[{"module":1,"prompt":"完整题干，不含答案","answer":"标准答案含单位",
"explanation":"步骤、单位、检验或评分要点","checks":[],"work_lines":2}],"巩固":[],"挑战":[]}
module 是传入知识卡的序号。每层按要求出题，整套练习覆盖所有模块。
基础只练一项关键技能；巩固更换条件、设置学生容易踩的坑，要求写过程；
挑战组合技能、解释理由或比较方法，难度仍符合年级。不照抄作业或例题，不用纯换数字充数。
题干要独立可做，图形用文字给全条件，不依赖不可见的图；题号不写进题干。
每道数值练习都要提供至少一个对应答案的计算检查，计算过程和单位、答句自洽。
求最少/最多、最接近或取整边界时，检查选定值确实可行，再证明相邻值不符合条件。
只生成 requested_counts 中仍缺的题数。已有题干 avoid_questions 不得复用；
missing_modules 不为空时，优先为这些模块补题。
"""

AUDIT_PROMPT = """
你是独立的小学数学教材审校员。检查每个项目的数学事实：有题干的先独立求解，
再逐项核对最终答案、每个分问、单位、过程和所给条件。圈出答句和解析不一致、
极值边界漏检、近似数取整区间错误、解法不适合年级或题干不完整的问题。
不能因为已有算式等于其结果就接受答句。规则类项目检查公式、进率和试商方向是否正确、
是否讲清适用条件。不把风格偏好当错误。只输出 JSON：
{"checked":["全部已审项目的 id"],"rejected":[{"id":"不合格项目的 id","reason":"一句话说明"}]}。
必须检查全部项目，正确的项目不放在 rejected。
"""


def text(value: Any) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", value).strip() if isinstance(value, str) else ""


def objects(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def lines(value: Any) -> list[str]:
    return [cleaned for item in value if (cleaned := text(item))] if isinstance(value, list) else []


@dataclass
class MathQuestion:
    ref: str
    image: str
    image_hash: str
    index: int
    number: str
    question: str
    student_answer: str | None
    evidence: str
    uncertainty: str
    steps: list[str]
    context: str = ""
    teacher_mark: str = "unknown"
    teacher_correction: str = ""
    student_edit: str = ""
    marking_evidence: str = ""
    continuation: bool = False
    question_type: str = ""
    diagram: str = ""
    section: str = ""
    human_review: dict = field(default_factory=dict)
    raw_evidence: dict = field(default_factory=dict)
    bbox: list | None = None
    context_ref: str = ""
    context_source: str = ""
    source_images: list = field(default_factory=list)
    answer_trace: list = field(default_factory=list)
    transcription_versions: list = field(default_factory=list)
    printed_prefix: str = ""
    student_written_suffix: str = ""
    assembled_word: str = ""
    diagram_relations: list = field(default_factory=list)
    diagram_target: dict = field(default_factory=dict)

    @property
    def source(self) -> str:
        return f"{self.image} · {self.number}"

    def model_data(self) -> dict:
        return {
            "ref": self.ref, "source": self.source, "question": self.question,
            "section_title": self.section or None,
            "context": self.context or None,
            "diagram": self.diagram or None,
            "student_answer": self.student_answer, "evidence": self.evidence,
            "uncertainty": self.uncertainty, "steps": self.steps,
            "observed_teacher_mark": self.teacher_mark,
            "observed_teacher_correction": self.teacher_correction or None,
            "observed_student_edit": self.student_edit or None,
            "observed_marking_evidence": self.marking_evidence or None,
            "continuation_of_previous": self.continuation,
            "question_type": self.question_type or None,
            "human_review": self.human_review or None,
            "question_bbox": self.bbox, "context_ref": self.context_ref or None,
            "answer_trace": self.answer_trace, "printed_prefix": self.printed_prefix,
            "diagram_relations": self.diagram_relations, "diagram_target": self.diagram_target,
        }


@dataclass
class MathCase:
    question: MathQuestion
    part: str
    stem: str
    original: str | None
    status: str
    topic: str
    answer: str
    diagnosis: str
    steps: list[str]
    check: str
    numeric_checked: bool
    mark: str
    correction: str
    uncertainty: str
    image_reviewed: bool
    rule_verified: bool = False
    human_verified: bool = False
    audit_status: str = "unreviewed"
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
            "steps": self.steps, "check": self.check, "mark_conflict": self.conflict,
        }


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return text(value).lower() in {"true", "yes", "1", "是"}


def collect_questions(recognized: list[dict]) -> list[MathQuestion]:
    questions = []
    for item in recognized:
        for index, raw in enumerate(objects(item["parsed"].get("questions")), 1):
            question = text(raw.get("question_text"))
            continuation = _flag(raw.get("continuation_of_previous"))
            if not question and not continuation:
                continue
            if not question:
                question = "（承接上一张照片的续写）"
            original = raw.get("student_answer_raw")
            if type(original) in (int, float):
                original = str(original)
            evidence = text(raw.get("evidence_status"))
            number = raw.get("question_id")
            mark = text(raw.get("teacher_mark"))
            questions.append(MathQuestion(
                f"Q{len(questions) + 1:03}", item["file"], item["image_hash"], index,
                str(number) if type(number) is int else text(number) or str(index),
                question, text(original) or None,
                evidence if evidence in EVIDENCE_STATES else "unverified",
                text(raw.get("uncertainty_reason")), lines(raw.get("calculation_steps")),
                context=text(raw.get("context_text_raw")),
                teacher_mark=mark if mark in {"correct", "incorrect", "corrected", "none", "unknown"} else "unknown",
                teacher_correction=text(raw.get("teacher_correction_raw")),
                student_edit=text(raw.get("student_edit_raw")),
                marking_evidence=text(raw.get("marking_evidence")),
                continuation=continuation,
                question_type=text(raw.get("question_type")),
                diagram=text(raw.get("diagram_description")),
                section=text(raw.get("section_title")),
                raw_evidence=dict(raw),
                bbox=raw.get("question_bbox"),
                context_ref=text(raw.get("context_ref")),
                source_images=[item["file"]],
                answer_trace=objects(raw.get("answer_trace")),
                printed_prefix=text(raw.get("printed_prefix")),
                student_written_suffix=text(raw.get("student_written_suffix")),
                assembled_word=text(raw.get("assembled_word")),
                diagram_relations=objects(raw.get("diagram_relations")),
                diagram_target=raw.get("diagram_target") if isinstance(raw.get("diagram_target"), dict) else {},
            ))
    return questions


def parse_case(raw: dict, question: MathQuestion, *, image_reviewed: bool) -> MathCase:
    status = text(raw.get("status"))
    original = text(raw.get("student_answer")) or None
    answer = text(raw.get("answer"))
    topic = text(raw.get("topic"))
    steps = lines(raw.get("steps"))
    diagnosis = text(raw.get("diagnosis"))
    check = text(raw.get("check"))
    uncertainty = text(raw.get("uncertainty"))
    source_answer = normalize_answer(unicodedata.normalize("NFKC", question.student_answer or ""))
    extracted_answer = normalize_answer(unicodedata.normalize("NFKC", original or ""))
    answer_found = bool(extracted_answer and extracted_answer in source_answer)
    if image_reviewed and original and not answer_found and re.search(r"笔迹似|笔迹不清|数字看不清|笔迹模糊", diagnosis):
        agreed_lines = [
            line for line in original.splitlines() if normalize_answer(line) in source_answer
        ]
        original = "\n".join(agreed_lines) or None
        uncertainty = uncertainty or "答句笔迹需核对，原作答只记录两次识别一致的部分。"
    diagnosis = re.sub(r"[^。！？\n]*(?:教师|老师|红笔)[^。！？\n]*误判[^。！？\n]*[。！？]?", "", diagnosis).strip()
    checks = raw.get("checks")
    numeric_checked = verify_math_checks(checks)
    if question.diagram_relations and question.diagram_target:
        from .evidence import diagram_distance
        try:
            expected = diagram_distance(question.diagram_relations, question.diagram_target)
            number = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*(?:米|厘米|元|千克|袋|名)?\s*", answer)
            if expected is not None and number and abs(float(number.group(1)) - expected) > 1e-6:
                status = "uncertain"
                uncertainty = "答案与图示端点关系不一致，需核对原图。"
        except ValueError as exc:
            status = "uncertain"
            uncertainty = str(exc)
    if status in {"correct", "incorrect"}:
        if not image_reviewed and (question.evidence != "clear" or not answer_found):
            status = "uncertain"
            uncertainty = uncertainty or "原始答案无法在识别结果中独立确认，需核对原卷。"
        elif not (original and answer and topic and steps and check) or (status == "incorrect" and not diagnosis):
            status = "uncertain"
        elif checks and not numeric_checked:
            status = "uncertain"
            uncertainty = "解题所列算式未通过程序复算。"
    elif status != "unanswered" or not image_reviewed or original:
        status = "uncertain"
    raw_mark = text(raw.get("teacher_mark"))
    observed_mark = question.teacher_mark
    if raw_mark == "corrected":
        raw_mark = "incorrect"
    if observed_mark == "corrected":
        observed_mark = "incorrect"
    if not image_reviewed:
        mark = "unknown"
    elif raw_mark in {"correct", "incorrect"} and observed_mark in {"correct", "incorrect"} and raw_mark != observed_mark:
        # 两次视觉复核对批改符号判断相反时，不把误读的对勾/叉号当成批改冲突依据。
        mark = "unknown"
    elif raw_mark in {"correct", "incorrect"}:
        mark = raw_mark
    elif observed_mark in {"correct", "incorrect"}:
        mark = observed_mark
    else:
        mark = "unknown"
    return MathCase(
        question, text(raw.get("part"))[:40], text(raw.get("question")) or question.question,
        original if image_reviewed or answer_found else question.student_answer,
        status, topic, answer, diagnosis, steps, check, numeric_checked,
        mark,
        text(raw.get("teacher_correction")) if image_reviewed else "",
        uncertainty, image_reviewed,
    )


def _expand_grouped_math_questions(questions: list[MathQuestion]) -> list[MathQuestion]:
    """兜底拆分被识别成一条的口算/圈答案等多小题大题，避免个别错题被整题吞掉。"""
    expanded: list[MathQuestion] = []
    for question in questions:
        stem = question.question or ""
        answer = question.student_answer or ""
        segments = [part.strip() for part in re.split(r"[；;]", answer) if part.strip()]
        expressions = list(re.finditer(
            r"(\d+(?:\.\d+)?\s*[+\-−×÷]\s*\d+(?:\.\d+)?)\s*=?\s*(（[^）]*）|\([^)]*\))?",
            stem,
        ))
        if len(segments) < 2 or len(expressions) < 2 or len(segments) != len(expressions):
            expanded.append(question)
            continue
        mentions = question.marking_evidence or ""
        matched_indexes = {
            index for index, match in enumerate(expressions, 1)
            if match.group(1).replace(" ", "") in mentions.replace(" ", "")
            or (index <= len(segments) and segments[index - 1].split("圈")[-1].strip() in mentions)
        }
        if not matched_indexes and "×" not in mentions and "叉" not in mentions:
            matched_indexes = set()
        for index, (match, segment) in enumerate(zip(expressions, segments), 1):
            expression = match.group(1)
            options = match.group(2)
            new_stem = expression + (options if options else "=")
            value_match = re.search(rf"{re.escape(expression)}\s*=\s*(.+)$", segment)
            if value_match:
                value = value_match.group(1).strip()
            else:
                circled = re.search(r"圈\s*([0-9A-Za-z]+)", segment)
                value = circled.group(1) if circled else segment
            mark = question.teacher_mark
            if matched_indexes:
                mark = "incorrect" if index in matched_indexes else "correct"
            elif question.teacher_mark in {"incorrect", "corrected"}:
                mark = "unknown"
            expanded.append(MathQuestion(
                f"{question.ref}-{index}", question.image, question.image_hash,
                question.index, f"{question.number}-{index}", new_stem, value,
                question.evidence, question.uncertainty, [],
                context="", teacher_mark=mark,
                teacher_correction="", student_edit="",
                marking_evidence=mentions, continuation=False,
                question_type=question.question_type, diagram="", section=question.section,
            ))
    if len(expanded) != len(questions):
        application_logger.info(
            "数学多小题大题已拆分：原题=%s条，拆分后=%s条", len(questions), len(expanded),
        )
    return expanded


def _is_diagram_question(question: MathQuestion) -> bool:
    text_value = " ".join([question.question or "", question.context or "", question.diagram or ""])
    return bool(question.diagram) or any(
        token in text_value for token in ("看图", "线段图", "高度差", "示意图", "图示")
    )


def review_math(
    gateway: ModelGateway, task: dict, recognized: list[dict],
    experience_store=None,
) -> tuple[list[MathQuestion], list[MathCase]]:
    questions = _expand_grouped_math_questions(collect_questions(recognized))
    if not questions:
        raise ValueError("没有识别到可用的数学题目，无法生成个性化教材")
    from .human_math_review import approved_questions
    approved = approved_questions(task, questions)
    experience_prompt = ""
    if experience_store is not None:
        experience_prompt = experience_store.build_experience_prompt(
            subject="数学", grade=task.get("grade"),
            query=" ".join(q.question[:200] for q in questions[:30]),
            question_types=[q.question_type for q in questions if q.question_type],
            task_id=task.get("task_id"),
        )
        stats = experience_store.stats("数学")
        application_logger.info(
            "数学经验库已加载：规则=%s条，范例=%s条，本次注入=%s字",
            stats.get("rule", 0), stats.get("exemplar", 0), len(experience_prompt),
        )

    # 默认走快速 review 路由（GPUStack DeepSeek），Qwen3.5 作为备用。
    # 之前优先走 quality_audit（Qwen3.5）时，117题/20批要十余分钟且全程没有日志，
    # 看起来像任务卡死，并阻塞单线程队列里的后续任务。
    route = (
        gateway.routing.review
        or gateway.routing.material
        or gateway.routing.quality_audit
    )
    task_id = task.get("task_id") or "-"
    context = {"grade": task["grade"], "subject": "数学"}
    # 小批量：Qwen3.5 备用路由的隐藏 thinking 会占用 completion 预算，6题/批比12题更稳。
    automatic_questions = [q for q in questions if q.ref not in approved]
    batches = [automatic_questions[index:index + 6] for index in range(0, len(automatic_questions), 6)]
    application_logger.info(
        "数学分批复核：task_id=%s，题目=%s，批次数=%s，模型=%s",
        task_id, len(questions), len(batches), route,
    )
    progress = {"done": 0}
    progress_lock = threading.Lock()

    review_instructions = REVIEW_PROMPT + CHECK_FORMAT + (
        "\n" + experience_prompt if experience_prompt else ""
    )

    def review_batch(batch: list[MathQuestion]) -> dict:
        data = {**context, "questions": [question.model_data() for question in batch]}
        try:
            result = gateway.generate_json(route, review_instructions, data)
        except ModelGatewayError as exc:
            application_logger.warning("数学分批复核需重试：%s–%s，%s", batch[0].ref, batch[-1].ref, exc)
            result = {"cases": [], "image_review_refs": []}
            for start in range(0, len(batch), 4):
                try:
                    part = gateway.generate_json(
                        route, review_instructions + "\n逐题返回本批全部小题，不得只选典型题。",
                        {**context, "questions": data["questions"][start:start + 4]},
                    )
                    result["cases"].extend(objects(part.get("cases")))
                    result["image_review_refs"].extend(lines(part.get("image_review_refs")))
                except ModelGatewayError as error:
                    application_logger.warning("数学分批复核未完成：%s", error)
        with progress_lock:
            progress["done"] += 1
            application_logger.info(
                "数学分批复核进度：task_id=%s，已完成批次=%s/%s（%s–%s）",
                task_id, progress["done"], len(batches), batch[0].ref, batch[-1].ref,
            )
        returned = {text(raw.get("ref")) for raw in objects(result.get("cases"))}
        missing = [q for q in batch if q.ref not in returned and q.evidence == "clear"]
        if missing:
            try:
                retry = gateway.generate_json(route, review_instructions,
                                              {**context, "questions": [q.model_data() for q in missing]})
                result.setdefault("cases", []).extend(objects(retry.get("cases")))
                result.setdefault("image_review_refs", []).extend(lines(retry.get("image_review_refs")))
            except ModelGatewayError:
                application_logger.warning("数学复核补缺未完成，转人工：%s", [q.ref for q in missing])
        return result

    results = []
    if batches:
        with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
            results = list(pool.map(review_batch, batches))

    by_ref = {question.ref: question for question in questions}
    proposed = defaultdict(list)
    for ref, raw in approved.items():
        q = by_ref[ref]
        proposed[ref] = [MathCase(
            q, "", raw["question"], raw["student_answer"], "incorrect",
            raw["topic"], raw["answer"], raw["diagnosis"], raw["steps"],
            raw["check"], False, "incorrect", "", "", True,
            rule_verified=True, human_verified=True,
        )]
    image_refs = [
        q.ref for q in questions
        if q.ref not in approved and (("图形" in q.question and "周长和面积" in q.question)
        or (re.search(r"走\d+步.*?\d+秒", q.question) and "表格" in q.question and "保留整数" in q.question)
        or _is_diagram_question(q))
    ]
    for question in questions:
        if question.ref in approved:
            continue
        if question.evidence != "clear":
            continue
        for raw in solve_recognized(question.question, question.student_answer):
            case = parse_case(raw, question, image_reviewed=False)
            if case.status in {"correct", "incorrect"}:
                case.rule_verified = True
                proposed[question.ref].append(case)
                if case.topic == "最多与最少":
                    image_refs.append(question.ref)
    for batch, result in zip(batches, results):
        batch_refs = {question.ref for question in batch}
        for raw in objects(result.get("cases")):
            ref = text(raw.get("ref"))
            if ref in batch_refs and not any(case.rule_verified for case in proposed[ref]):
                proposed[ref].append(parse_case(raw, by_ref[ref], image_reviewed=False))
        image_refs.extend(ref for ref in lines(result.get("image_review_refs")) if ref in batch_refs)
    # 老师明确判错但还没有程序校验/图示复核的题，也要看原图确认学生作答和批改痕迹。
    for question in questions:
        if question.ref in approved:
            continue
        if question.teacher_mark in {"incorrect", "corrected"} and question.ref not in image_refs:
            if not any(case.rule_verified for case in proposed.get(question.ref, [])):
                image_refs.append(question.ref)

    # Verify an actual image for omitted diagrams or disputed handwriting, starting with
    # pages that can resolve several candidates. Leave the other candidates pending.
    image_groups = defaultdict(list)
    for ref in dict.fromkeys(image_refs):
        question = by_ref[ref]
        image_groups[question.image].append(question)
        for case in proposed[ref]:
            if not case.rule_verified:
                case.status = "uncertain"
                case.uncertainty = case.uncertainty or "识别结果缺少图示或笔迹证据，需看原卷。"
    mandatory = list(dict.fromkeys(by_ref[ref].image for ref in image_refs[:4]))
    selected = list(dict.fromkeys(mandatory + sorted(image_groups, key=lambda name: -len(image_groups[name]))))

    def review_image(name: str) -> tuple[list[MathQuestion], list[dict]]:
        ordered = image_groups[name]
        diagram_group = [q for q in ordered if _is_diagram_question(q)]
        normal_group = [q for q in ordered if not _is_diagram_question(q)]
        group = diagram_group + normal_group
        raw_cases: list[dict] = []
        image_path = Path(task["source_folder"]) / name

        def run_group(run_group: list[MathQuestion], payload: list[dict],
                      preferred_model: str | None) -> None:
            models_to_try = [preferred_model] if preferred_model else []
            if gateway.routing.vision_primary and gateway.routing.vision_primary not in models_to_try:
                models_to_try.append(gateway.routing.vision_primary)
            last_cases: list[dict] = []
            for model_name in models_to_try:
                try:
                    response = gateway.generate_json(
                        model_name, IMAGE_REVIEW_PROMPT + REVIEW_PROMPT + CHECK_FORMAT,
                        {**context, "questions": payload},
                        image_path=image_path,
                    )
                    cases = objects(response.get("cases"))
                    last_cases = cases or last_cases
                    if any(text(case.get("status")) in {"correct", "incorrect", "unanswered"} for case in cases):
                        raw_cases.extend(cases)
                        return
                except (ModelGatewayError, RuntimeError, OSError, TimeoutError):
                    application_logger.warning(
                        "数学原图复核模型失败：%s，模型=%s", name, model_name,
                    )
            if last_cases:
                raw_cases.extend(last_cases)
            else:
                application_logger.warning("数学原图复核未完成，保留待核对：%s", name)

        import tempfile
        from .evidence import crop_question
        crop_dir = tempfile.TemporaryDirectory()
        crop_paths = {}
        for q in ordered:
            if q.bbox:
                target = crop_question(image_path, q.bbox, Path(crop_dir.name), q.ref)
                if target:
                    crop_paths[q.ref] = target
        def review_crop(q):
            target = crop_paths.get(q.ref)
            if not target:
                return False
            try:
                response = gateway.generate_json(
                    gateway.routing.vision_primary,
                    IMAGE_REVIEW_PROMPT + REVIEW_PROMPT + CHECK_FORMAT,
                    {**context, "questions": [{**q.model_data(), "bbox_focus": True}]},
                    image_path=target,
                )
                cases = objects(response.get("cases"))
                if cases:
                    raw_cases.extend(cases)
                    return True
            except (ModelGatewayError, RuntimeError, OSError, TimeoutError):
                application_logger.warning("数学定位裁剪复核失败：%s", q.ref)
            return False
        diagram_group = [q for q in diagram_group if not review_crop(q)]
        normal_group = [q for q in normal_group if not review_crop(q)]
        if diagram_group:
            payload = [{
                "ref": q.ref, "source": q.source,
                "note": "输入不提供旧题干和旧图示文字，请从原图定位该题号，逐字读取题干、图中每个数字/箭头/括号的起点和终点、"
                        "谁比谁高/长、学生作答和老师批改痕迹。",
            } for q in diagram_group]
            # 图示题用视觉备用模型（Qwen3.5）更稳，读图更准确；失败再回退视觉主力。
            for start in range(0, len(diagram_group), 4):
                run_group(diagram_group[start:start + 4], payload[start:start + 4], gateway.routing.vision_fallback)
        for start in range(0, len(normal_group), 4):
            chunk = normal_group[start:start + 4]
            run_group(chunk, [q.model_data() for q in chunk], gateway.routing.vision_primary)
        crop_dir.cleanup()
        return group, raw_cases

    if selected:
        application_logger.info(
            "数学原图复核开始：task_id=%s，图片数=%s", task_id, len(selected),
        )
        with ThreadPoolExecutor(max_workers=min(2, len(selected))) as pool:
            for group, raws in pool.map(review_image, selected):
                refs = {question.ref for question in group}
                replacements = defaultdict(list)
                for raw in raws:
                    ref = text(raw.get("ref"))
                    if ref in refs:
                        replacements[ref].append(parse_case(raw, by_ref[ref], image_reviewed=True))
                for ref, updated in replacements.items():
                    if any(case.status in {"correct", "incorrect", "unanswered"} for case in updated):
                        proposed[ref] = updated
                    elif not any(
                        case.rule_verified or case.status in {"correct", "incorrect"}
                        for case in proposed[ref]
                    ):
                        proposed[ref] = updated

    cases = []
    for question in questions:
        seen = set()
        if not proposed[question.ref]:
            proposed[question.ref] = [parse_case({
                "status": "uncertain", "student_answer": question.student_answer,
                "uncertainty": "模型未返回该小题，保留原题供人工讲解。",
            }, question, image_reviewed=False)]
        for case in proposed[question.ref]:
            if case.part in seen:
                continue
            seen.add(case.part)
            case.id = f"{question.ref}-{len(seen)}"
            cases.append(case)
    missing_wrong = [
        question.number for question in questions
        if question.teacher_mark in {"incorrect", "corrected"}
        and not any(case.status == "incorrect" and case.question.ref == question.ref for case in cases)
    ]
    if missing_wrong:
        application_logger.warning(
            "数学复核完整性检查：老师判错题未形成错题案例，请核对：%s",
            "、".join(missing_wrong[:10]),
        )
    return questions, cases


def question_records(task: dict, questions: list[MathQuestion], cases: list[MathCase]) -> list[QuestionResult]:
    by_ref = defaultdict(list)
    for case in cases:
        by_ref[case.question.ref].append(case)

    records = []
    for question in questions:
        reviewed = by_ref[question.ref]
        for case in reviewed or [None]:
            safe_status = case.status if case else "uncertain"
            evidence = question.evidence
            if case and (case.conflict or safe_status == "uncertain"):
                safe_status = "uncertain"
            elif case and case.image_reviewed:
                evidence = "clear"
            topic = case.topic if case and safe_status in {"correct", "incorrect"} else ""
            topic_id = hashlib.sha256(
                f"数学|{task['grade']}|{topic}".encode()
            ).hexdigest()[:16] if topic else None
            source = "unreviewed"
            if case and case.human_verified:
                source = "human_review"
            elif case and case.rule_verified:
                source = "python_math_rule"
            elif case:
                source = "model_review_with_python_checks" if case.numeric_checked else "model_review"
            conflict_note = "卷面批改与独立解题不一致，请核对原卷。" if case and case.conflict else ""
            if case and case.human_verified:
                safe_status = "incorrect"
            records.append(QuestionResult(
                question_record_id=f"{task['task_id']}-{question.ref}"
                + (f"-{case.id.rsplit('-', 1)[1]}" if case else ""),
                question_number=question.number + (f"（{case.part}）" if case and case.part else ""),
                question_text=case.stem if case else question.question,
                student_answer_raw=case.original if case else question.student_answer,
                teacher_correction_raw=case.correction or None if case else None,
                teacher_correction_status="clear" if case and case.correction else "none",
                independent_retry_answer=None,
                correct_answer=question.human_review.get("answer") if case and case.human_verified else (
                    case.answer or None if case and case.status in {"correct", "incorrect"} else None),
                answer_status=safe_status, evidence_status=evidence,
                knowledge_point_id=f"math-{topic_id}" if topic_id else None,
                knowledge_point_name=topic or None,
                uncertainty_reason=conflict_note or (case.uncertainty if case else "") or question.uncertainty
                or ("本次未确认原作答或未逐题复核。" if safe_status == "uncertain" else None),
                source_image=question.image, image_hash=question.image_hash,
                verification_source=source, verification_rule_version=MATH_MATERIAL_VERSION,
                calculation_steps=question.steps,
                analysis_status=case.audit_status if case else "unavailable",
                evidence_payload=__import__("src.evidence", fromlist=["question_evidence"]).question_evidence(
                    question, analysis_status=case.audit_status if case else "unavailable"),
            ))
    return records


def example_problem(item: Any, *, allow_qualitative: bool = False) -> str:
    if not isinstance(item, dict):
        return "不是对象"
    if not text(item.get("prompt")):
        return "缺题干"
    answer = text(item.get("answer"))
    if not answer:
        return "缺答案"
    if not text(item.get("explanation")):
        return "缺解析"
    checks = item.get("checks")
    # 纯观察/图形类结论（答案不含数字）无法列算术 checks，由独立审校核对答案即可。
    if allow_qualitative and not re.search(r"\d", answer):
        return ""
    if not isinstance(checks, list) or not checks:
        return "缺checks"
    if not verify_math_checks(checks):
        return "checks复算未通过"
    if not answer_contains_checked_result(answer, checks):
        return "答案未包含check结果"
    return ""


def checked_example(item: dict, *, allow_qualitative: bool = False) -> bool:
    return not example_problem(item, allow_qualitative=allow_qualitative)


def audit_math_content(gateway: ModelGateway, grade: str, items: list[dict]) -> dict[str, str]:
    # 数学内容已有 Python checks 复算；审校走快速公司模型并按8项一批，
    # 避免 Luxsan 隐藏 thinking 在大输入下耗时过长。语言类核心内容另走 quality_audit。
    route = gateway.routing.audit or gateway.routing.review or gateway.routing.material
    rejected_all: dict[str, str] = {}
    for start in range(0, len(items), 8):
        chunk = items[start:start + 8]
        response = gateway.generate_json(route, AUDIT_PROMPT, {"grade": grade, "items": chunk})
        expected = {item["id"] for item in chunk}
        if set(lines(response.get("checked"))) != expected or not isinstance(response.get("rejected"), list):
            raise ValueError("独立审校未返回完整的项目清单，不能据此发布讲义")
        rejected_all.update({
            text(item["id"]): text(item.get("reason")) or "答案、题意或解析需核对。"
            for item in objects(response["rejected"]) if text(item.get("id")) in expected
        })
    return rejected_all


def compile_math_material(
    gateway: ModelGateway, task: dict, recognized: list[dict], failures: list[str],
    questions: list[MathQuestion], cases: list[MathCase],
    experience_store=None,
) -> MaterialData:
    try:
        return _compile_math_material(
            gateway, task, recognized, failures, questions, cases, experience_store,
        )
    except (ModelGatewayError, ValueError) as exc:
        from .premium_builder import manual_only_material
        for case in cases:
            case.audit_status = "unavailable"
        application_logger.warning("数学精讲未能发布，保留原题转人工讲解：%s", exc)
        return manual_only_material(task, questions, cases)


def _compile_math_material(
    gateway: ModelGateway, task: dict, recognized: list[dict], failures: list[str],
    questions: list[MathQuestion], cases: list[MathCase],
    experience_store=None,
) -> MaterialData:
    from .premium_builder import build_manual_review, manual_only_material
    confirmed = {case.id: case for case in cases if case.status in {"incorrect", "correct"}}
    if not confirmed:
        for case in cases:
            case.audit_status = "not_selected"
        return manual_only_material(task, questions, cases)
    grade = task["grade"] or "小学"
    context = {
        "grade": grade, "subject": "数学", "date": task["source_date"],
        "textbook": task["textbook_snapshot"], "reviewed_cases": [case.model_data() for case in confirmed.values()],
    }
    full_set = len(questions) >= 25 and len(confirmed) >= 6
    wrong = {ref: case for ref, case in confirmed.items()
             if case.status == "incorrect" and not case.conflict}
    if not wrong:
        return manual_only_material(task, questions, cases)
    minimum_cases = min(len(wrong), 5 if full_set else 2)
    minimum_modules = 3 if full_set and len({case.topic for case in confirmed.values()}) >= 3 else 1
    context["requirements"] = {
        "number_of_modules": f"{minimum_modules}至5",
        "number_of_wrong_cases": f"{minimum_cases}至{min(10, len(wrong))}",
    }
    route = gateway.routing.material
    module_data = []
    accepted_modules: list[tuple[dict, list[str], list[dict]]] = []
    accepted_titles: set[str] = set()
    error = ""
    module_diagnostics = []
    excluded_notes: list[str] = []
    audited_rejected: set[str] = set()
    task_id = task.get("task_id") or "-"
    for attempt in range(1, 4):
        application_logger.info("数学讲义生成尝试：task_id=%s，第%s/3次", task_id, attempt)
        teaching = gateway.generate_json(route, TEACH_PROMPT + CHECK_FORMAT, {**context, "validation_feedback": error})
        module_diagnostics = []
        for module in objects(teaching.get("modules"))[:5]:
            refs = [ref for ref in dict.fromkeys(lines(module.get("refs"))) if ref in confirmed]
            title = text(module.get("title"))
            rules = lines(module.get("rules"))
            raw_examples = objects(module.get("examples"))
            examples = [item for item in raw_examples if checked_example(item, allow_qualitative=True)]
            invalid_examples = [
                f"例题{index}：{problem}（answer={text(item.get('answer'))[:40]}；"
                f"checks={str(item.get('checks'))[:120]}）"
                for index, item in enumerate(raw_examples, 1)
                if (problem := example_problem(item, allow_qualitative=True))
            ]
            reason = ""
            if not title:
                reason = "缺title"
            elif title in accepted_titles:
                # 前几轮已通过校验的主题直接保留，不再要求本轮重复生成。
                continue
            elif not refs:
                reason = "refs未指向已复核案例"
            elif len(rules) < 2:
                reason = f"rules仅{len(rules)}条"
            elif len(examples) < 2:
                detail = f"；{ '，'.join(invalid_examples)}" if invalid_examples else ""
                reason = f"有效例题仅{len(examples)}/{len(raw_examples)}道{detail}"
            if not reason and len(accepted_modules) >= 5:
                continue
            if not reason:
                accepted_modules.append((module, refs, examples))
                accepted_titles.add(title)
            else:
                module_diagnostics.append(f"{title or '无标题'}：{reason}")
        module_data = accepted_modules
        # Model selects the most teaching-worthy order; Python pads remaining confirmed
        # wrong cases deterministically so one short list cannot block a good guide.
        order = [ref for ref in dict.fromkeys(lines(teaching.get("case_order"))) if ref in wrong]
        order.extend(ref for ref in wrong if ref not in order)
        order = order[:10]
        cited = {ref for _, refs, _ in module_data for ref in refs}
        study_items = teaching.get("study_rounds") if isinstance(teaching.get("study_rounds"), list) else lines(teaching.get("study_steps"))
        effective_min_cases = max(1, min(minimum_cases, len(wrong))) if wrong else 0
        checks = {
            "modules": len(module_data) >= minimum_modules,
            "cases": len(order) >= effective_min_cases,
            "cited": len(cited) >= min(2, minimum_modules),
            "overview": bool(text(teaching.get("overview"))),
            "study_suggestion": bool(text(teaching.get("study_suggestion"))),
            "parent_guidance": bool(text(teaching.get("parent_guidance"))),
            "study_steps": len(study_items) >= 2,
            "parent_checklist": len(lines(teaching.get("parent_checklist"))) >= 2,
        }
        if all(checks.values()):
            audit_items = []
            for index, (module, _, examples) in enumerate(module_data, 1):
                audit_items.append({
                    "id": f"知识卡{index}", "rules": lines(module["rules"]),
                })
                audit_items.extend({
                    "id": f"例题{index}.{number}", "question": example["prompt"],
                    "answer": example["answer"], "explanation": example["explanation"],
                } for number, example in enumerate(examples, 1))
            audit_items.extend({
                "id": f"错题{ref}", "question": wrong[ref].stem,
                "student_answer": wrong[ref].original, "answer": wrong[ref].answer,
                "explanation": wrong[ref].steps, "diagnosis": wrong[ref].diagnosis,
            } for ref in order)
            rejected = audit_math_content(gateway, grade, audit_items)
            if not rejected:
                break
            bad_error_refs = {ref for ref in order if f"错题{ref}" in rejected}
            other_rejected = {key: reason for key, reason in rejected.items() if not key.startswith("错题")}
            if bad_error_refs:
                audited_rejected.update(bad_error_refs)
                # 审校发现的是“复核错题本身的解析不实”，应剔除该错题并待核对，
                # 而不是让模型反复修改它无法改写的已有案例。
                for ref in bad_error_refs:
                    case = wrong.pop(ref)
                    reasoning = rejected.get(f"错题{ref}", "")
                    case.status = "uncertain"
                    case.uncertainty = "独立审校未通过，原错题解析待核对：" + reasoning
                    excluded_notes.append(f"{case.source}：{case.uncertainty}")
                order = [ref for ref in order if ref not in bad_error_refs]
                if not wrong:
                    for case in cases:
                        case.audit_status = ("rejected" if case.question.ref in audited_rejected
                                             else "not_selected")
                    return manual_only_material(task, questions, cases)
                filtered_modules = []
                for module, refs, examples in accepted_modules:
                    good_refs = [ref for ref in refs if ref not in bad_error_refs]
                    if good_refs:
                        filtered_modules.append((module, good_refs, examples))
                accepted_modules[:] = filtered_modules
                accepted_titles = {text(module.get("title")) for module, _, _ in accepted_modules}
                module_data = accepted_modules
                context["reviewed_cases"] = [case.model_data() for case in confirmed.values() if case.id not in bad_error_refs]
                context["requirements"]["number_of_wrong_cases"] = f"{max(1, min(minimum_cases, len(wrong)))}至{max(1, min(10, len(wrong)))}"
            # If only errors were removed and the remaining guide still meets shape/count
            # requirements, publish without spending another teaching call.
            effective_min_cases = max(1, min(minimum_cases, len(wrong))) if wrong else 0
            # 审校退回的是知识卡/例题时，丢弃对应主题并在下一轮补生成，不影响其他已通过主题。
            if other_rejected:
                rejected_indexes = set()
                for key in other_rejected:
                    match = re.match(r"(?:知识卡|例题)(\d+)", key)
                    if match:
                        rejected_indexes.add(int(match.group(1)) - 1)
                if rejected_indexes:
                    accepted_modules[:] = [
                        item for index, item in enumerate(accepted_modules)
                        if index not in rejected_indexes
                    ]
                    accepted_titles = {text(module.get("title")) for module, _, _ in accepted_modules}
                    module_data = accepted_modules
                    other_rejected = {
                        key: reason for key, reason in other_rejected.items()
                        if not re.match(r"(?:知识卡|例题)\d+", key)
                    }
            if (
                not other_rejected and len(module_data) >= minimum_modules
                and len(order) >= effective_min_cases
                and len({ref for _, refs, _ in module_data for ref in refs}) >= min(2, minimum_modules)
            ):
                break
            error = "请修正审校问题：" + "；".join(
                f"{key}：{reason}" for key, reason in list(other_rejected.items()) + [
                    (f"模块{index}", "其refs全部指向被审校退回的错题或未被接受，请改用其余已复核案例")
                    for index, _ in enumerate(module_data, 1)
                ][: (1 if len(module_data) < minimum_modules else 0)]
            )
            continue
        missing_groups = [name for name, passed in checks.items() if not passed]
        error = (
            f"通过检查的主题 {len(module_data)} 个（要求至少{minimum_modules}个）、错题 {len(order)} 道（要求至少{minimum_cases}道）；"
            f"未通过项：{', '.join(missing_groups)}。"
            "每主题需提供有效案例引用、至少两条规则和两道含有效 checks 的例题；"
            "数值例题 checks 的最后一条必须直接算出 answer 中的最终数字结果，result 必须与答案中的数字一致；"
            "纯观察/图形类结论题（答案不含数字）可把 checks 留空。"
            "补全概况、学习建议、分次安排和家长检查点。"
            + (" 模块未通过原因：" + "；".join(module_diagnostics[:5]) if module_diagnostics else "")
        )
        application_logger.warning("数学讲解校验未通过（第%s次）：%s", attempt, error)
    else:
        raise ValueError(f"教材讲解未通过完整性校验：{error}")

    modules = []
    weak_points = []
    practice_modules = []
    for index, (module, refs, examples) in enumerate(module_data, 1):
        title = text(module["title"])
        table = None
        raw_table = module.get("table")
        if isinstance(raw_table, dict):
            headers = [text(x)[:40] for x in (raw_table.get("headers") or [])[:4] if text(x)]
            raw_rows = raw_table.get("rows") if isinstance(raw_table.get("rows"), list) else []
            body = [[text(cell)[:500] for cell in row[:len(headers)]] for row in raw_rows[:6]
                    if isinstance(row, list) and 1 <= len(row) <= max(1, len(headers))]
            body = [row + [""] * (len(headers) - len(row)) for row in body if any(row)]
            if len(headers) >= 2 and 2 <= len(body) <= 6:
                table = {"headers": headers, "rows": body}
        modules.append({
            "title": title, "goal": text(module.get("goal")), "idea": text(module.get("idea")),
            "rules": lines(module["rules"]), "table": table,
            "examples": [{key: text(item[key]) for key in ("prompt", "answer", "explanation")} for item in examples],
        })
        cases_for_module = [confirmed[ref] for ref in refs]
        errors = [case for case in cases_for_module if case.status == "incorrect" and not case.conflict]
        if errors:
            weak_points.append(f"{title}｜{errors[0].source}：{errors[0].diagnosis}")
        practice_modules.append({
            "module": index, "title": title, "rules": lines(module["rules"]),
            "case_diagnoses": [case.diagnosis for case in cases_for_module if case.diagnosis],
            "used_questions": [item["prompt"] for item in examples] + [case.stem for case in cases_for_module],
        })

    counts = dict(zip(LEVELS, (8, 6, 4) if full_set else (3, 3, 2)))
    error = ""
    collected = {level: [] for level in LEVELS}
    used_stems = [stem for module in practice_modules for stem in module["used_questions"]]
    seen = {normalize_answer(stem) for stem in used_stems}
    accepted_practice = False
    for practice_attempt in range(3):
        covered = {module for chosen in collected.values() for module, _ in chosen}
        practice = gateway.generate_json(route, PRACTICE_PROMPT + CHECK_FORMAT, {
            "grade": grade, "modules": practice_modules,
            "requested_counts": {level: count - len(collected[level]) for level, count in counts.items()},
            "avoid_questions": used_stems,
            "missing_modules": sorted(set(range(1, len(modules) + 1)) - covered),
            "validation_feedback": error,
        })
        candidates = {}
        invalid_practice = []
        for level in LEVELS:
            for index, item in enumerate(objects(practice.get(level)), 1):
                module = item.get("module")
                prompt = normalize_answer(item.get("prompt"))
                problem = ""
                if type(module) is not int or not 1 <= module <= len(modules):
                    problem = f"module序号非法({module})"
                elif not prompt:
                    problem = "缺题干"
                elif prompt in seen:
                    problem = "题干重复"
                elif (problem := example_problem(item, allow_qualitative=True)):
                    pass
                if problem:
                    invalid_practice.append(
                        f"{level}{index}：{problem}（answer={text(item.get('answer'))[:40]}；"
                        f"checks={str(item.get('checks'))[:100]}）"
                    )
                    continue
                seen.add(prompt)
                used_stems.append(text(item["prompt"]))
                candidates[f"{level}{index}"] = (level, item)
        rejected = audit_math_content(gateway, grade, [{
            "id": item_id, "question": item["prompt"], "answer": item["answer"],
            "explanation": item["explanation"],
        } for item_id, (_, item) in candidates.items()]) if candidates else {}
        for item_id, (level, item) in candidates.items():
            if item_id in rejected or len(collected[level]) >= counts[level]:
                continue
            work_lines = item.get("work_lines")
            collected[level].append((item["module"], Exercise(
                text(item["prompt"]), text(item["answer"]), level, text(item["explanation"]),
                min(5, max(1, work_lines)) if type(work_lines) is int else 2,
            )))
        application_logger.info(
            "数学分层练习尝试：task_id=%s，第%s/3次，本轮候选=%s，格式拒绝=%s，审校退回=%s，累计=%s",
            task_id, practice_attempt + 1, len(candidates), len(invalid_practice), len(rejected),
            [len(collected[level]) for level in LEVELS],
        )
        if invalid_practice:
            application_logger.warning(
                "数学分层练习格式拒绝详情：task_id=%s，%s",
                task_id, "；".join(invalid_practice[:8]),
            )
        usage = Counter(module for chosen in collected.values() for module, _ in chosen)
        if all(len(collected[level]) == count for level, count in counts.items()):
            if len(usage) == len(modules):
                accepted_practice = True
                break
            for _ in range(len(modules) - len(usage)):
                # Free one slot for each uncovered topic without discarding its only exercise.
                for level in reversed(LEVELS):
                    candidates = collected[level]
                    redundant = next((i for i, (module, _) in enumerate(candidates) if usage[module] > 1), None)
                    if redundant is not None:
                        module, _ = candidates.pop(redundant)
                        usage[module] -= 1
                        break
            if len(usage) >= min(len(modules), 2):
                accepted_practice = True
                break
        # Do not throw away an otherwise good guide because one sub-question was
        # rejected by audit after three attempts: accept at most one missing item
        # per level when at least two knowledge modules are exercised.
        if practice_attempt == 2 and all(
            len(collected[level]) >= max(1, count - 1) for level, count in counts.items()
        ) and len(usage) >= min(len(modules), 2):
            application_logger.warning(
                "分层练习按容差通过：已有=%s，目标=%s，覆盖模块=%s/%s",
                [len(collected[level]) for level in LEVELS], [counts[level] for level in LEVELS],
                len(usage), len(modules),
            )
            accepted_practice = True
            break
        error = f"已有合格题数：{[len(items) for items in collected.values()]}；请补足剩余题目和未覆盖知识卡。"
        if rejected:
            error += "上次发现：" + "；".join(f"{key}：{reason}" for key, reason in rejected.items())
    if not accepted_practice:
        raise ValueError(f"分层练习未通过数量、覆盖或计算校验：{error}")
    exercises = {level: [exercise for _, exercise in items] for level, items in collected.items()}

    statuses = Counter(case.status for case in cases)
    pending = [
        f"{case.source}：{case.uncertainty or ('原图可见作答处留白，请先独立补做。' if case.status == 'unanswered' else '作答、图示或计算仍需核对。')}"
        for case in cases if case.status in {"uncertain", "unanswered"}
    ]
    pending.extend(f"{case.source}：卷面批改与独立解题不一致，建议核对原卷。" for case in confirmed.values() if case.conflict)
    pending.extend(excluded_notes)
    pending.extend(f"{name}：未取得可用的图片识别结果。" for name in failures)
    chosen = [wrong[ref] for ref in order]
    material_manual = build_manual_review(questions, cases, chosen)

    def readable(value: Any) -> str:
        return re.sub(
            r"\bQ\d{3}-\d+\b",
            lambda match: confirmed[match[0]].source if match[0] in confirmed else "相关卷面题",
            text(value),
        )

    material = MaterialData(
        title=f"{grade}数学｜周末补习教材",
        student="哥哥" if task["student_id"] == "S001" else "妹妹",
        grade=grade, subject="数学", date_name=task["source_date"],
        overview=(
            f"共读取 {len(recognized) + len(failures)} 张照片；{len(recognized)} 张取得题目识别结果，"
            f"提取 {len(questions)} 条题目记录。本册选取部分典型小题复核，"
            f"其中 {statuses['uncertain']} 项待核对、{statuses['unanswered']} 项可见空白。"
            "这些数字不代表整卷正确率。\n" + readable(teaching["overview"])
        ),
        sources=[item["file"] for item in recognized] + [f"{name}（未识别）" for name in failures],
        strengths=[
            f"{readable(item['text'])}（{confirmed[ref].source}）"
            for item in objects(teaching.get("strengths"))
            if (ref := text(item.get("ref"))) in confirmed and confirmed[ref].status == "correct"
            and not confirmed[ref].conflict and text(item.get("text"))
        ],
        weak_points=weak_points,
        pending_review=list(dict.fromkeys(pending)),
        wrong_questions=[{
            "question_number": case.topic, "source": case.source, "question_text": case.stem,
            "student_answer_raw": case.original, "error_reason": case.diagnosis,
            "solution": "\n".join(case.steps), "correct_answer": case.answer, "check": case.check,
            "note": " ".join(filter(None, (
                "卷面批改与独立解题不一致，答案及原作答请结合原卷复核。" if case.conflict else "",
                case.uncertainty,
            ))),
            "teacher_correction": case.correction,
        } for case in chosen],
        knowledge_modules=modules,
        exercises=exercises, study_suggestion=readable(teaching["study_suggestion"]),
        study_steps=(
            [readable(item) for item in lines(teaching.get("study_steps"))]
            or [f"{clean_row[0]}：{clean_row[1]}" for row in (teaching.get("study_rounds") or [])
                if isinstance(row, list) and len(row) >= 2
                for clean_row in [[readable(row[0]), readable(row[1])]]]
            or ["当天订正典型错题，完成基础篇。", "隔天遮住答案重测，完成巩固与挑战。"]
        ),
        parent_guidance=readable(teaching["parent_guidance"]),
        parent_checklist=[readable(item) for item in lines(teaching["parent_checklist"])],
        manual_review=material_manual,
    )
    # Upgraded company-model output produces the polished layout; older/simple
    # model responses keep the legacy layout (no extra model calls either way).
    from .premium_builder import premium_from_math
    premium = premium_from_math(
        task=task, recognized=recognized, failures=failures, questions=questions, cases=cases,
        teaching=teaching, modules=modules, exercises=exercises, chosen=chosen, pending=pending,
        readable=readable,
    )
    if premium:
        premium["manual_review"] = material_manual
        legacy = premium.pop("_legacy", None)
        if legacy:
            material.overview = legacy["overview_text"]
            material.weak_points = legacy["weak_points"]
            material.wrong_questions = legacy["wrong_questions"]
            material.pending_review = legacy["pending_review"]
            material.strengths = legacy["strengths"]
            material.knowledge_modules = legacy["knowledge_modules"]
            material.exercises = legacy["exercises"]
            material.study_suggestion = legacy["study_suggestion"]
            material.study_steps = legacy["study_steps"]
            material.parent_guidance = legacy["parent_guidance"]
            material.parent_checklist = legacy["parent_checklist"]
        material.premium = premium
    chosen_ids = {id(c) for c in chosen}
    for case in cases:
        case.audit_status = ("passed" if id(case) in chosen_ids else
                             "rejected" if case.question.ref in audited_rejected else
                             "not_selected")
    if experience_store is not None:
        added = 0
        for case in chosen:
            if case.conflict:
                continue
            try:
                added += int(experience_store.record_exemplar(
                    subject="数学", grade=grade, category=case.topic or "综合",
                    question=case.stem, student_answer=case.original,
                    answer=case.answer, diagnosis=case.diagnosis,
                    steps=case.steps, check=case.check,
                    question_type=getattr(case.question, "question_type", "") or "",
                    source_task_id=task.get("task_id"),
                    topic=case.topic or "综合",
                ))
            except Exception:
                continue
        stats = experience_store.stats("数学")
        application_logger.info(
            "数学经验库更新完成：新增范例=%s条，当前规则=%s条、范例=%s条",
            added, stats.get("rule", 0), stats.get("exemplar", 0),
        )
    return material
