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
import tempfile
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
from .recognition_experience import (
    CONTINUATION_RULES, FILL_BLANK_RULES, MARKING_TRACE_RULES, OCR_FIDELITY_RULES,
    READING_RULES, REVIEW_COMPLETENESS_RULES,
)
from .verifier import normalize_answer
from .question_scope import exclude_english_listening, is_listening_question
from .premium_builder import build_manual_review, manual_only_material
from .human_language_review import apply_approved_language_reviews, human_answer_matches
from .evidence import crop_question, merge_image_result, question_evidence, resolve_text_contexts


LANGUAGE_MATERIAL_VERSION = "weekly-language-v2"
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
1. 必须逐题复核并返回所有输入题目的 case，不得只挑典型而漏题；错题要包含拼写/字形、词语搭配、古诗默写、标点、词形、句法、阅读概括、表达不完整等，也如实记录正确案例。所有确认错题都要返回，最后排版阶段才挑选精讲数量。
2. 只按证据判断：evidence_status不清、题干缺失、批改与学生笔迹混淆、无法确认原作答或填空是否空白时用uncertain/unanswered并列image_review_refs，不硬判。
3. 红勾红叉只记观察；老师批改与独立判断冲突时 teacher_mark 写观察结果，status按独立判断，并在 uncertainty 说明。
4. 区分“旁注订正”与“学生独立掌握”；student_answer 不抄订正；学生自改（2条以上短划线）后的最终答案才是 student_answer。
5. 不改写学生原话，不补全缺页，不编造分数，不用Markdown。语言答案要符合小学教材与规范用法。
6. steps 每项只写思路内容，不自带①、②或1.、2.等步骤编号；若题目用①②③标识句子，引用原句序号时保留原序号即可，不要用圆圈序号当步骤编号。任何“因为/所以/承接”的理由都要写完整具体，写出具体词句对应，不能写成“水里承接塘水”这类半句话。
7. 英语听力题已在输入前排除。即使输入中混入听力、听写或Listening题，也必须跳过，不解析，不返回case，不据此生成例题或练习。
8. human_review是用户核查原图后给出的事实：原题、卷面作答、对错和答案不得改写。它不代表解析已审核；你仍需写出具体、完整、可审校的诊断与思路。若不能解释或发现疑点，记uncertain，不得把用户确认的原答改成订正答案，不得虚构卷面旁注订正。
""" + MARKING_TRACE_RULES + OCR_FIDELITY_RULES + FILL_BLANK_RULES + CONTINUATION_RULES + READING_RULES + REVIEW_COMPLETENESS_RULES + """
学科解析规则：
1. 语文选择题必须逐项核对，答案、解析、排除理由必须一致；解析里说“排除”的选项不能又是正确答案，不能把正确项改坏。
2. 病句题逐项检查：搭配不当（动宾/主谓/定中）、成分残缺（如“读了……使……”滥用介词导致缺主语）、语序不当、重复赘余、关联词搭配、一面与两面、否定失当。特别注意选项中的“使、并、被、把、的、地、得、只有、才、不、没”等单字；如果某个选项看起来搭配不成立，先怀疑图片识别漏字，按输入原文不能确定时放入 image_review_refs，不要硬造病因。
3. 句子排序题：先找总起句和总结句，再按空间、时间或逻辑顺序逐句衔接；空间方位词（村前/村后/塘里/水里）和指代词要对应，逐项验证四个选项，不能只凭一个局部衔接定答案。排序题选项是①②③数字序列，图片识别容易错位，必须把题号列入 image_review_refs 让原图复核重新抄准四个选项序号后再作答。
4. 语段概括题：选择覆盖全文主要内容和主旨的选项，排除只覆盖局部细节的选项；递进句、抒情议论句（“也让我们看到……”）常点明中心。
5. 字形/错别字题：只指出确定错误的字形，不臆造部件解释；不确定时标待核对。
6. 答案、解析、步骤、检验必须自洽；解析中每个错误项要写具体错因和规范改法，正确项要说明为什么成立。
9. 审题要求：先标出题目要求（选正确/不正确、填什么、改什么），数清小题数量逐个核对；阅读题先回原文定位关键词句；写完后回读是否回答了所问问题，避免漏题、漏问和答非所问。
7. 病句题容易出现识别漏掉单字（如“学习并发扬”漏“并”、“读了……使……”漏“使”），必须列入 image_review_refs 看原图逐字核对后再判断，不能按缺字版本硬造病因。
8. 按要求写句子、写话、口语交际等主观表达题：如果老师没有红笔判错痕迹，学生表达基本合理就判 correct，不要因为语气/句式和某个参考答案不同而硬判 incorrect；有争议标 uncertain。
9. 图片匹配/看图判断题：不要只凭选项字母或“同上一题”的图片说明猜答案；看不清图片内容时不要直接判错，列入 image_review_refs 看原图核对。学生已改写的答案（如括号内字母被学生自己划掉后在旁边重写）以最终答案为准。
10. 翻译/书面表达等主观题：老师没有红笔批改时仍要独立逐句检查语法和拼写；有明确错误的按 incorrect 记录并给出规范表达，不能因为卷面没有红笔就一律降为待核对。
11. 书面表达题头印刷的称呼或已写内容不是学生漏写；先核对题头示例和图片要求，再区分明确漏项、重复表达和可接受的不同表达。参考范文不是唯一答案，不能把语法允许的变体称为绝对错误。
12. 首字母提示题必须分开读取印刷前缀（a____ 中的a）、学生横线内手写、老师或学生订正。a____旁写utumn是补成autumn；不得因目标词首字母不是a就删掉印刷a。
13. 英语短文翻译可能跨两张照片续写；先检查上一张底部和下一张顶部连续行，不得诊断为只写前两句。逐句对比中文，区分确错和可接受变体。
14. 学生自改链、老师批改和订正按时间顺序写入 answer_trace；最终原答须使用用户人工核查确认的版本，不能反过来按订正或模型预期改写。
"""

REPAIR_PROMPT = """
你是独立的小学语文/英语教材修订老师。下面项目的答案或解析被独立审校退回，请重新独立解题并修订，只返回JSON：
{"errors":[{"id":"错题01","answer":"修订后的正确答案","diagnosis":"修订后的错因与解析","steps":["2至4步思路"],"check":"检验或迁移一句"}],
"examples":[{"id":"例题1.1","title":"例题标题","q":"完整题干","hint":"思路导航","a":"完整答案与解析"}]}
要求：
1. 只修订输入 items 中列出的项目，id 原样返回；未列出的不要返回。
2. 先独立重新解题，再针对 audit_reason 修正；逐项核对题干、选项、学生作答和答案，禁止把正确项改错或编造搭配/字形解释。
3. 语文病句题要逐项写清病因和规范改法；排序/概括题要说明判断依据，排序题必须写出相邻句的具体承接词或意象对应（如“塘水清如明镜”直接对应“水里倒映着蓝天白云”），不能写不完整的半句理由；答案必须与解析、步骤完全一致。
4. steps 每一项只写思路内容，不要自带①②③或1. 2. 编号；题干用①②③序号时，步骤编号由排版使用不同编号，避免混淆。
5. 例题不得照抄原题，必须改写情境或句子并给出完整正确答案和清晰思路。
6. 不要Markdown，不要编造题干中不存在的字词。
"""

IMAGE_REVIEW_PROMPT = """
面对这张作业原图，只复核 JSON 指定的编号。逐项看题干、学生原始笔迹、旁注订正和批改划线；保留小题号，独立给出正确答案。看不清或原笔迹与订正无法区分时 status=uncertain 并说明。只有看清作答区确实留白才标 unanswered；若本图是上一张照片的续写或题干在相邻照片，要说明并依据原图完整作答。
这是一张分页切片：如果本张图里找不到指定题号、作答区或题目所需图片，必须返回 visible_on_image=false、status=uncertain 并在 uncertainty 写“本页未显示该题”，不能根据输入里的旧题干或旧答案直接判 correct/incorrect；只有在本图看清题目、学生作答和批改痕迹时才能判 correct 或 incorrect 并设 visible_on_image=true。
原图复核必须从照片重新逐字核对题干和选项，不能照抄输入中可能漏字/错位的文字：每条 case 都必须在返回的 question 字段写出从原图重新转录的完整题干和全部选项（包括输入未提供的题也要完整返回 question）。发现输入文本漏字、错字或选项序号错位时，以原图为准校正。排序题要逐项抄出四个选项的①②③序号序列再判断；病句题要检查每个选项里的“使、并、被、把、的、地、得、只有、才、不、没”等单字。
老师答案位置有红笔长斜线/长横线划过时判错；只有红勾或没有红笔判错痕迹时，不要仅凭独立判断把老师判对的题改列为错题；如果独立判断与卷面明显冲突，先按卷面批改记为 correct 或 uncertain 并说明。
区分红笔与铅笔：红笔写在括号内/题号旁/选项旁的字母、叉号、长斜线是老师批改或订正，不能误当成学生自改；括号内答案被长斜线划过时记 teacher_mark=incorrect，旁边红笔字母写入 teacher_correction；铅笔短划线才是学生自改，学生改在旁边的答案作为最终 student_answer。特别注意括号内才是学生原答，写在括号外/题号左侧的字母是订正或批注，不要反过来说成“原写括号外的字母，划掉后改括号内”；例如原图写作“A（B）”且长斜线划过括号内 B 时，必须记 student_answer=B、answer=A、teacher_mark=incorrect。
首字母提示题要分清印刷提示和横线上的学生手写：横线上学生写的第一个字母不是印刷提示，不能抄进题干；题干应保留印刷的空格/首字母。图片匹配/看图题必须逐一辨认图注 A/B/C/D/E 的画面内容（动物、季节、景物）再与句子核对；看不清图片时标 uncertain，不能只凭字母序号把正确匹配判错；学生匹配与画面一致时，即使没有红勾也判 correct。
""" + MARKING_TRACE_RULES + OCR_FIDELITY_RULES + FILL_BLANK_RULES + READING_RULES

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
英语只生成非听力内容，不生成听录音、听写、Listening练习或解析。
{"modules":[{"title":"方法卡主题","idea":"一句核心方法","bullets":["4至5条：原理、正误对比、易错点、检查或记忆口诀"],
"table":{"headers":["3至4个短表头"],"rows":[["3至5行简明对比/易错例"]]},
"examples":[{"title":"针对性例题 x｜主题","q":"完整题干，不照抄原题或作业","hint":"一句思路导航","a":"完整解答与检验"}]}]}
要求：共生成 requested_modules 个不同主题模块，覆盖主要薄弱点与知识领域；每个模块按小学教材边界、不猜教材版本；table 3至5行、每行与表头等长，用简短中文/英文；每个模块2道例题（基础迁移+容易踩的变式），英语保留完整英文句子和中文解释，语文答案符合规范字形与表述；不编造未提供的事实，不出现内部ref。不要Markdown。
"""

PRACTICE_PROMPT = """
你是小学语文/英语老师。根据传入的 modules 编写可打印的分层练习，只返回JSON：
英语只生成非听力内容，不生成听录音、听写、Listening练习或解析。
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
你是独立的小学语文/英语教材审校员。逐项独立作答并核对题干、答案、解析、错因和规则，只报告明确的事实错误：答案错、字形/拼写/语法错、搭配不成立、古诗文原文错误、选项矛盾、题干条件不足、错因与答案不一致。解析中的因果/承接理由必须写完整并点出具体词句依据；出现空泛半句理由（如只写“水里承接塘水”而没有说明“清如明镜”对应“倒映蓝天白云”）也算解析不合格。不因风格偏好拒绝。只返回JSON：
{"checked":["全部已审项目id"],"rejected":[{"id":"不合格项目id","reason":"一句话说明"}]}
必须检查全部项目，正确项目不放进rejected。
"""


def _image_series_key(name: str) -> str:
    stem = Path(name or "").stem
    return re.sub(r"[\s_\-]*\d+$", "", stem).strip()


def _continuation_question(question: Any, previous: Any) -> bool:
    if question.continuation:
        return True
    if not previous or question.image == previous.image:
        return False
    if _image_series_key(question.image) != _image_series_key(previous.image):
        return False
    stem = (question.question or "").strip()
    return not stem or "无印刷题干" in stem or "承接上一张" in stem or "续写" in stem


def _merge_continuation_questions(questions: list) -> list:
    """把跨照片续写合并到上一题，保留续写内容与所有订正痕迹。"""
    merged: list = []
    for question in questions:
        if merged and _continuation_question(question, merged[-1]):
            previous = merged[-1]
            values = [previous.student_answer, question.student_answer]
            previous.student_answer = "\n".join(value for value in values if value) or None
            for attribute in ("teacher_correction", "student_edit", "marking_evidence"):
                left = getattr(previous, attribute, "")
                right = getattr(question, attribute, "")
                if right:
                    combined = "\n".join(value for value in (left, right) if value)
                    setattr(previous, attribute, combined)
            previous.steps = list(dict.fromkeys((previous.steps or []) + (question.steps or [])))
            previous.source_images = list(dict.fromkeys(
                (previous.source_images or [previous.image]) + (question.source_images or [question.image])
            ))
            previous.answer_trace.extend(question.answer_trace)
            if question.teacher_mark == "incorrect" and previous.teacher_mark not in {"incorrect", "corrected"}:
                previous.teacher_mark = "incorrect"
            if question.evidence == "clear" and previous.evidence != "clear":
                previous.evidence = "clear"
            note = "续页：" + question.image
            previous.marking_evidence = "\n".join(
                value for value in (previous.marking_evidence, note) if value
            )
            continue
        merged.append(question)
    return merged


def _leading_choice(value: str) -> str:
    match = re.match(r"^\s*[（(]?([A-Ea-e])(?:[）)]|[\s\.、,，:：（(]|$)", value or "")
    return match.group(1).upper() if match else ""


def _needs_text_verification(question: Any) -> bool:
    """依赖小字读音/字形/搭配/虚词/序号的题，OCR 易错一字，需从原图重新读取。"""
    stem = question.question or ""
    if ("读音" in stem or "搭配不恰当" in stem) and (question.student_answer or ""):
        return True
    return ("没有语病" in stem or "病句" in stem or "排序" in stem) and (
        "①" in stem or "A." in stem or "A．" in stem or "A、" in stem
    )


SUBJECTIVE_PATTERN = re.compile(r"翻译|作文|习作|写话|书面表达|仿写|续写|改写|表达")


def _is_subjective_language_question(question: Any) -> bool:
    combined = " ".join((
        str(getattr(question, "section", "") or ""),
        str(getattr(question, "number", "") or ""),
        str(getattr(question, "question_type", "") or ""),
        str(getattr(question, "question", "") or "")[:160],
    ))
    return bool(SUBJECTIVE_PATTERN.search(combined))


def _strip_spurious_hint(stem: str, original: str | None, answer: str, correction: str) -> str:
    """Compatibility hook: an answer is never evidence for deleting printed text."""
    return stem


def _is_listening(question: Any) -> bool:
    return is_listening_question(question)


def _correction_conflicts(answer: str, correction: str) -> bool:
    """旁注订正与独立答案明显不一致时返回 True，用于触发复核。"""
    answer = (answer or "").strip()
    correction = (correction or "").strip()
    if not answer or not correction:
        return False
    descriptive = ("蓝笔修改", "红笔", "未见", "批改", "插入", "划掉", "涂改", "修改为")
    if any(token in correction for token in descriptive):
        return False
    corr_choice, ans_choice = _leading_choice(correction), _leading_choice(answer)
    if corr_choice and ans_choice and len(correction) <= 16 and (
        len(correction) == 1 or re.match(r"^[（(]?[A-Ea-e][）)]?[\s\.、,，]", correction)
    ):
        return corr_choice != ans_choice
    has_chinese = any("\u4e00" <= char <= "\u9fff" for char in correction)
    if len(correction) <= 24 and not has_chinese and " " not in correction:
        corr_norm, ans_norm = _norm(correction), _norm(answer)
        if corr_norm and ans_norm:
            return corr_norm not in ans_norm and ans_norm not in corr_norm
    return False


CIRCLED_SEQUENCE = re.compile(r"[①②③④⑤⑥⑦⑧⑨⑩⑪⑫]{3,}")


def _sync_sorting_options(stem: str, answer: str, diagnosis: str, steps: list[str]) -> str:
    """Compatibility hook: never rewrite options to agree with a model answer."""
    return stem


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
    observed_mark = getattr(question, "teacher_mark", "") or ""
    if observed_mark == "corrected":
        observed_mark = "incorrect"
    observed_correction = getattr(question, "teacher_correction", "") or ""
    mark = text(raw.get("teacher_mark"))
    if mark == "corrected":
        mark = "incorrect"
    if mark not in {"correct", "incorrect", "unknown"} or (
        mark == "unknown" and observed_mark in {"correct", "incorrect"}
    ):
        mark = observed_mark if observed_mark in {"correct", "incorrect", "unknown"} else "unknown"
    correction = text(raw.get("teacher_correction"))
    if not correction and observed_correction:
        correction = observed_correction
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
        elif _correction_conflicts(answer, correction):
            status = "uncertain"
            uncertainty = uncertainty or "卷面旁注订正与独立答案不一致，需核对原卷。"
        elif status == "incorrect" and mark != "incorrect" and not correction:
            trusted_subjective = observed_mark == "none" and _is_subjective_language_question(question)
            if mark == "correct" or not trusted_subjective:
                status = "uncertain"
                uncertainty = uncertainty or (
                    "没有明确老师红笔判错痕迹，独立判断与卷面不一致，需核对原卷批改痕迹。"
                )
    elif status == "unanswered":
        missing_page = re.search(
            r"裁切|未显示|未出现|缺页|看不到|本页只显示",
            f"{getattr(question, 'uncertainty', '') or ''} {uncertainty}",
        )
        if not image_reviewed or original or question.evidence != "clear" or missing_page:
            status = "uncertain"
            uncertainty = uncertainty or "缺少可见空白证据，不判未作答。"
    else:
        status = "uncertain"
        uncertainty = uncertainty or "仍需核对。"
    stem = _sync_sorting_options(
        text(raw.get("question")) or question.question, answer, diagnosis, steps,
    )
    stem = _strip_spurious_hint(stem, original, answer, correction)
    if not image_reviewed and stem != question.question:
        stem = question.question
        status = "uncertain"
        uncertainty = "纯文本复核改写了原题，需原图确认转录。"
    if image_reviewed and stem != question.question:
        question.transcription_versions.append({
            "source": "image_review", "original": question.question, "observed": stem,
        })
    approved = getattr(question, "human_review", None)
    if approved:
        if (
            status != approved["status"]
            or (original and _norm(original) != _norm(approved["student_answer"]))
            or not human_answer_matches(answer, approved)
            or (mark in {"correct", "incorrect"} and mark != approved["status"])
            or approved.get("answer_key_doubt")
        ):
            status = "uncertain"
            uncertainty = approved.get("answer_key_doubt") or "模型解析与人工核查事实不一致，已保留原题和卷面答案供人工讲解。"
        stem = approved["question"]
        original = approved["student_answer"]
        mark = approved["status"]
        correction = approved.get("teacher_correction") or ""
    return LanguageCase(
        question, "" if approved else text(raw.get("part"))[:30], headline, label,
        stem,
        original if image_reviewed or _source_answer_matches(question, original) else question.student_answer,
        status, topic, answer, diagnosis, steps, check, text(raw.get("evidence")),
        mark, correction, uncertainty, image_reviewed,
    )


def _review_batch(gateway: ModelGateway, route: str | None, subject: str, grade: str,
                  batch: list, feedback: str = "", extra_prompt: str = "") -> dict:
    instructions = LANGUAGE_REVIEW_PROMPT + ("\n" + extra_prompt if extra_prompt else "")
    data = {
        "subject": subject, "grade": grade, "batch_hint": feedback,
        "questions": [question.model_data() for question in batch],
    }
    try:
        return gateway.generate_json(route, instructions, data)
    except ModelGatewayError as exc:
        application_logger.warning("%s分批复核失败：%s–%s，%s，改为小批重试", subject, batch[0].ref, batch[-1].ref, exc)
        result = {"cases": [], "image_review_refs": []}
        if len(batch) > 6:
            for start in range(0, len(batch), 6):
                try:
                    part = gateway.generate_json(route, instructions, {
                        "subject": subject, "grade": grade,
                        "questions": [q.model_data() for q in batch[start:start + 6]],
                    })
                    result["cases"].extend(objects(part.get("cases")))
                    result["image_review_refs"].extend(lines(part.get("image_review_refs")))
                except ModelGatewayError as error:
                    application_logger.warning("%s分批复核未完成：%s", subject, error)
        return result


def _page_half_paths(image_path: Path, directory: Path, layout_text: str = "") -> list[Path]:
    """把并排两页/三页照片切成页面切片，提升原图复核时的小字/序号识别清晰度。"""
    try:
        from PIL import Image
    except ImportError:
        return []
    if not image_path.is_file():
        return []
    try:
        with Image.open(image_path) as image:
            width, height = image.size
            if width < height * 1.15:
                return []
            if re.search(r"三栏|三页|三列|3栏|3页|3列", layout_text):
                boxes = (
                    (0, 0, int(width * 0.36), height),
                    (int(width * 0.32), 0, int(width * 0.68), height),
                    (int(width * 0.64), 0, width, height),
                )
            else:
                boxes = (
                    (0, 0, int(width * 0.52), height),
                    (int(width * 0.48), 0, width, height),
                )
            outputs = []
            for index, box in enumerate(boxes, 1):
                target = directory / f"{image_path.stem}-page{index}{image_path.suffix or '.jpg'}"
                crop = image.crop(box)
                scale = min(2.0, 2600 / max(crop.width, crop.height))
                if scale > 1.05:
                    crop = crop.resize(
                        (int(crop.width * scale), int(crop.height * scale)),
                        Image.Resampling.LANCZOS,
                    )
                crop.save(target, quality=95)
                outputs.append(target)
            return outputs
    except (OSError, ValueError):
        return []


def _text_recheck_case(gateway: ModelGateway, task: dict, question: Any,
                       case: "LanguageCase") -> "LanguageCase | None":
    """原图复核与老师批改痕迹冲突时，用校正后的题干再做一次纯文本复核。"""
    model_question = question.model_data()
    model_question["question"] = case.stem
    model_question["context"] = getattr(question, "context", "") or None
    model_question["student_answer"] = case.original or question.student_answer
    model_question["observed_teacher_mark"] = "incorrect"
    model_question["observed_marking_evidence"] = getattr(question, "marking_evidence", "") or None
    model_question["evidence"] = "clear"
    try:
        response = gateway.generate_json(
            gateway.routing.review or gateway.routing.material,
            LANGUAGE_REVIEW_PROMPT,
            {"subject": task["subject"], "grade": task.get("grade") or "小学",
             "questions": [model_question]},
        )
    except Exception as exc:
        application_logger.warning(
            "%s复核冲突再解未完成：%s %s", task.get("subject", "学科"),
            getattr(question, "number", ""), exc,
        )
        return None
    for raw in objects(response.get("cases")):
        if text(raw.get("ref")) == question.ref:
            corrected = dict(raw)
            corrected["question"] = text(raw.get("question")) or case.stem
            parsed = parse_language_case(corrected, question, image_reviewed=True)
            if parsed.status in {"correct", "incorrect"}:
                return parsed
    return None


def review_language(gateway: ModelGateway, task: dict, recognized: list[dict],
                     experience_store=None) -> tuple[list, list[LanguageCase]]:
    recognized = exclude_english_listening(recognized, task["subject"])
    questions = _merge_continuation_questions(collect_questions(recognized))
    apply_approved_language_reviews(task, questions, recognized)
    resolve_text_contexts(questions)
    if not questions:
        return [], []
    subject = task["subject"]
    grade = task.get("grade") or "小学"
    route = gateway.routing.review or gateway.routing.material
    experience_prompt = ""
    if experience_store is not None:
        query = " ".join(q.question[:200] for q in questions[:30])
        experience_prompt = experience_store.build_experience_prompt(
            subject=subject, grade=grade, query=query,
            question_types=[getattr(q, "question_type", "") for q in questions if getattr(q, "question_type", "")],
            task_id=task.get("task_id"),
        )
        stats = experience_store.stats(subject)
        application_logger.info(
            "%s经验库已加载：规则=%s条，范例=%s条，本次注入=%s字",
            subject, stats.get("rule", 0), stats.get("exemplar", 0), len(experience_prompt),
        )
    # Cover every question (up to a safety cap of 96) so later pages are never skipped.
    batches = [questions[i:i + 12] for i in range(0, len(questions), 12)]
    total_batches = len(batches)
    application_logger.info(
        "%s卷面分批复核开始：题目=%s道，分%s批",
        subject, len(questions), total_batches,
    )

    def run_review_batch(indexed: tuple[int, list]) -> dict:
        batch_no, batch = indexed
        application_logger.info(
            "%s卷面分批复核进行中：第%s/%s批（%s–%s，共%s题）",
            subject, batch_no, total_batches, batch[0].ref, batch[-1].ref, len(batch),
        )
        result = _review_batch(gateway, route, subject, grade, batch, extra_prompt=experience_prompt)
        returned = {text(raw.get("ref")) for raw in objects(result.get("cases"))}
        missing = [q for q in batch if q.ref not in returned]
        if missing:
            application_logger.warning("%s复核补缺：缺少%s题，单独重试", subject, len(missing))
            retry = _review_batch(gateway, route, subject, grade, missing,
                                  extra_prompt=experience_prompt)
            result.setdefault("cases", []).extend(objects(retry.get("cases")))
            result.setdefault("image_review_refs", []).extend(lines(retry.get("image_review_refs")))
        application_logger.info(
            "%s卷面分批复核完成：第%s/%s批，返回案例=%s，需看原图=%s",
            subject, batch_no, total_batches,
            len(objects(result.get("cases"))), len(lines(result.get("image_review_refs"))),
        )
        return result

    with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
        results = list(pool.map(run_review_batch, enumerate(batches, 1)))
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
    # 漏题与订正冲突补看原图：有卷面批改/旁注订正但未返回 case，或旁注订正与独立答案不一致时，
    # 加入原图复核，避免把老师已判错的题漏掉或把订正答案判反。
    recheck_refs: list[str] = []
    missing_refs = [
        question.ref for question in questions
        if question.ref not in proposed and (
            question.teacher_mark in {"incorrect", "corrected"} or question.teacher_correction
        )
    ]
    if missing_refs:
        application_logger.warning(
            "%s分批复核漏题，补入原图复核：%s道（%s）",
            subject, len(missing_refs), "、".join(missing_refs[:8]),
        )
    for ref, cases in proposed.items():
        question = by_ref[ref]
        if question.human_review:
            continue
        for case in cases:
            if (
                case.uncertainty.startswith("卷面旁注订正与独立答案不一致")
                or case.uncertainty.startswith("独立判断与卷面批改")
                or (question.teacher_correction and _correction_conflicts(case.answer, question.teacher_correction))
                or (question.teacher_mark == "incorrect" and case.status == "correct")
                or (question.teacher_mark == "correct" and case.status == "incorrect")
            ):
                recheck_refs.append(ref)
                break
            if (
                case.status == "uncertain"
                and not _is_listening(question)
                and re.search(r"需看原图|原图核对|识别有误|可能识别|看不清|核对原卷", case.uncertainty or "")
            ):
                recheck_refs.append(ref)
                break
    # 语文病句/排序题依赖单字虚词和序号顺序，文字识别极易漏字或错位，统一看原图核对题干和选项原文。
    for question in questions:
        if not question.human_review and _needs_text_verification(question):
            recheck_refs.append(question.ref)
    image_refs.extend(recheck_refs + missing_refs)
    # Vision re-review only for refs the reviewer asked to see or that need recheck; max 3 images.
    # Audio-only items cannot resolve answer correctness from the photo; their teacher marks are handled above.
    usable_refs = [ref for ref in dict.fromkeys(image_refs)
                   if not _is_listening(by_ref[ref]) and not by_ref[ref].human_review]
    image_groups: dict[str, list] = defaultdict(list)
    for ref in usable_refs:
        image_groups[by_ref[ref].image].append(by_ref[ref])
    selected = sorted(image_groups, key=lambda name: -len(image_groups[name]))
    if selected:
        application_logger.info(
            "%s原图复核开始：待看原图=%s张（%s）",
            subject, len(selected), "、".join(selected),
        )
    recheck_set = set(recheck_refs) | set(missing_refs)
    layout_by_image = {
        item.get("file"): text((item.get("parsed") or {}).get("layout_notes"))
        for item in recognized
    }
    for name in selected:
        group = sorted(
            image_groups[name],
            key=lambda q: (
                0 if q.ref in recheck_set else 1,
                0 if (q.teacher_mark in {"incorrect", "corrected"} or q.teacher_correction) else 1,
                0 if _needs_text_verification(q) else 1,
            ),
        )
        sensitive = [q for q in group if _needs_text_verification(q)]
        normal = [q for q in group if not _needs_text_verification(q)]
        image_path = Path(task["source_folder"]) / name
        layout_text = layout_by_image.get(name, "")
        side_by_side = any(
            token in layout_text
            for token in ("并排", "左右两页", "两页", "三栏", "三页", "三列", "从左到右分为")
        )
        refs = {q.ref for q in group}
        raw_by_ref: dict[str, dict] = {}

        def record_raws(response: dict) -> None:
            cases_raw = objects(response.get("cases"))
            application_logger.info(
                "%s原图复核完成：%s，复核案例=%s条",
                subject, name, len(cases_raw),
            )
            for raw in cases_raw:
                ref = text(raw.get("ref"))
                if ref not in refs:
                    continue
                status = text(raw.get("status"))
                question_text = text(raw.get("question"))
                diagnosis_text = text(raw.get("diagnosis"))
                headline_text = text(raw.get("headline"))
                combined_text = " ".join((
                    question_text, diagnosis_text, headline_text,
                    text(raw.get("uncertainty")), text(raw.get("evidence")),
                ))
                strong_missing = re.search(
                    r"本页未显示|本图未显示|未出现在本图|本页只显示|找不到.{0,6}题|不在本图",
                    combined_text,
                )
                if strong_missing:
                    continue
                missing_here = (
                    "本页未显示" in question_text or "未出现在本图" in diagnosis_text
                    or "题干缺失" in headline_text or "本页只显示" in diagnosis_text
                    or "裁切" in diagnosis_text or "看不到" in diagnosis_text
                )
                if status in {"uncertain", "unanswered"} and missing_here:
                    continue
                if raw.get("visible_on_image") is False:
                    continue
                raw_by_ref[ref] = merge_image_result(raw_by_ref.get(ref), raw)

        with tempfile.TemporaryDirectory() as temp_dir:
            halves = (
                _page_half_paths(image_path, Path(temp_dir), layout_text)
                if side_by_side else []
            )
            calls: list[tuple[list, list[dict], bool]] = []
            for start in range(0, len(sensitive), 2):
                chunk = sensitive[start:start + 2]
                payload = [{
                    "ref": q.ref, "source": q.source,
                    "note": "输入刻意不提供旧题干，请从原图定位该题号，重新逐字读取题干、全部选项、学生括号内答案和老师批改划线。"
                            "排序题注意‘塘水清如明镜’应紧接‘水里倒映蓝天白云’这类直接承接，不要被其他景色隔开。",
                } for q in chunk]
                calls.append((chunk, payload, bool(halves)))
            for start in range(0, len(normal), 4):
                chunk = normal[start:start + 4]
                calls.append((chunk, [q.model_data() for q in chunk], bool(halves)))
            located = [q for q in group if q.bbox]
            for q in located:
                target = crop_question(image_path, q.bbox, Path(temp_dir), q.ref)
                if target is None:
                    continue
                for i, (chunk, payload, use_halves) in enumerate(calls):
                    if q in chunk:
                        filtered = [(a, b) for a, b in zip(chunk, payload) if a is not q]
                        calls[i] = ([a for a, _ in filtered], [b for _, b in filtered], use_halves)
                try:
                    response = gateway.generate_json(
                        gateway.routing.vision_primary, IMAGE_REVIEW_PROMPT + LANGUAGE_REVIEW_PROMPT,
                        {"subject": subject, "grade": grade, "questions": [q.model_data()]}, image_path=target,
                    )
                    record_raws(response)
                except (ModelGatewayError, RuntimeError, OSError, TimeoutError) as exc:
                    application_logger.warning("题目定位复核失败，保留待核对：%s %s", q.ref, exc)
            for run_group, payload_questions, use_halves in calls:
                if not run_group:
                    continue
                targets = halves if use_halves else [image_path]
                for target in targets:
                    try:
                        application_logger.info(
                            "%s原图复核进行中：%s，题目=%s道",
                            subject, target.name, len(run_group),
                        )
                        response = gateway.generate_json(
                            gateway.routing.vision_primary,
                            IMAGE_REVIEW_PROMPT + LANGUAGE_REVIEW_PROMPT
                            + ("\n" + experience_prompt if experience_prompt else ""),
                            {"subject": subject, "grade": grade, "questions": payload_questions},
                            image_path=target,
                        )
                        record_raws(response)
                    except (ModelGatewayError, RuntimeError, OSError, TimeoutError) as exc:
                        application_logger.warning("%s原图复核未完成，保留待核对：%s %s", subject, target.name, exc)
        for ref, raw in raw_by_ref.items():
            case = parse_language_case(raw, by_ref[ref], image_reviewed=True)
            if raw.get("_conflict"):
                proposed[ref] = [case]
                continue
            if case.status == "correct" and case.mark == "incorrect":
                corrected = _text_recheck_case(gateway, task, by_ref[ref], case)
                if corrected and corrected.status in {"correct", "incorrect"}:
                    case = corrected
            if case.status in {"correct", "incorrect", "unanswered"}:
                proposed[ref] = [case]
                if ref in image_refs:
                    image_refs.remove(ref)
    cases: list[LanguageCase] = []
    for question in questions:
        seen = set()
        reviewed = proposed.get(question.ref, [])
        if not reviewed:
            reviewed = [parse_language_case({
                "status": "uncertain", "student_answer": question.student_answer,
                "uncertainty": "模型未返回该小题，保留原题供人工讲解。",
            }, question, image_reviewed=False)]
        for case in reviewed:
            if case.part in seen:
                continue
            seen.add(case.part)
            case.id = f"{question.ref}-{len(seen)}"
            cases.append(case)
    application_logger.info(
        "%s卷面复核完成：题目=%s道，复核案例=%s条（正确=%s，错题=%s，待核对=%s）",
        subject, len(questions), len(cases),
        sum(1 for c in cases if c.status == "correct"),
        sum(1 for c in cases if c.status == "incorrect"),
        sum(1 for c in cases if c.status not in {"correct", "incorrect"}),
    )
    return questions, cases


def question_records(task: dict, questions: list, cases: list[LanguageCase]) -> list[QuestionResult]:
    by_ref = defaultdict(list)
    for case in cases:
        by_ref[case.question.ref].append(case)
    records = []
    for question in questions:
        if task.get("subject") == "英语" and is_listening_question(question):
            continue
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
            approved = question.human_review
            if approved:
                safe_status = approved["status"]
                evidence = "clear"
            records.append(QuestionResult(
                question_record_id=f"{task['task_id']}-{question.ref}" + (f"-{case.id.rsplit('-', 1)[1]}" if case else ""),
                question_number=question.number + (f"（{case.part}）" if case and case.part else ""),
                question_text=approved["question"] if approved else (case.stem if case else question.question),
                student_answer_raw=approved["student_answer"] if approved else (case.original if case else question.student_answer),
                teacher_correction_raw=(approved.get("teacher_correction") if approved else (case.correction or None if case else None)),
                teacher_correction_status="clear" if (
                    approved.get("teacher_correction") if approved else case and case.correction) else "none",
                independent_retry_answer=None,
                correct_answer=approved["answer"] if approved else (
                    case.answer or None if case and case.status in {"correct", "incorrect"} else None),
                answer_status=safe_status, evidence_status=evidence,
                knowledge_point_id=f"lang-{topic_id}" if topic_id else None,
                knowledge_point_name=topic or None,
                uncertainty_reason=conflict_note or (case.uncertainty if case else "") or question.uncertainty
                or ("本次未确认原作答或未逐题复核。" if safe_status == "uncertain" else None),
                source_image=question.image, image_hash=question.image_hash,
                verification_source="human_review" if approved else (
                    "model_review_with_image" if case and case.image_reviewed else ("model_review" if case else "unreviewed")),
                verification_rule_version=LANGUAGE_MATERIAL_VERSION,
                calculation_steps=question.steps,
                analysis_status=case.audit_status if case else "unavailable",
                evidence_payload=question_evidence(question, analysis_status=case.audit_status if case else "unavailable"),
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
    experience_store=None,
) -> tuple[list[QuestionResult], "MaterialData"]:
    try:
        return _compile_language_pipeline(gateway, task, recognized, failures, experience_store)
    except (ModelGatewayError, ValueError) as exc:
        application_logger.warning("%s精讲未能发布，保留原题转人工讲解：%s", task["subject"], exc)
        recognized = exclude_english_listening(recognized, task["subject"])
        questions = _merge_continuation_questions(collect_questions(recognized))
        apply_approved_language_reviews(task, questions, recognized)
        resolve_text_contexts(questions)
        for q in questions:
            q.human_review = q.human_review or {}
        return question_records(task, questions, []), manual_only_material(task, questions, [])


def _compile_language_pipeline(
    gateway: ModelGateway, task: dict, recognized: list[dict], failures: list[str],
    experience_store=None,
) -> tuple[list[QuestionResult], "MaterialData"]:
    """Review + compile in one entry so a task pays for review only once."""
    subject = task["subject"]
    grade = task.get("grade") or "小学"
    recognized = exclude_english_listening(recognized, subject)
    questions, cases = review_language(
        gateway, task, recognized, experience_store=experience_store,
    )
    records = question_records(task, questions, cases)
    confirmed = [c for c in cases if c.status in {"correct", "incorrect"} and not c.conflict]
    wrong_cases = [c for c in confirmed if c.status == "incorrect" and not c.conflict]
    correct_cases = [c for c in confirmed if c.status == "correct" and not c.conflict]
    if not confirmed or not wrong_cases:
        for c in cases:
            c.audit_status = "not_selected"
        return question_records(task, questions, cases), manual_only_material(task, questions, cases)
    full_set = len(recognized) >= 3 and len(confirmed) >= 5
    run = gateway.routing.material
    module_count = 4 if full_set else 2
    error_min = min(len(wrong_cases), 2 if full_set else 1)
    shortlist = sorted(confirmed, key=lambda c: (0 if c.status == "incorrect" and not c.conflict else 1, 0 if c.status == "incorrect" else 1))[:14]
    application_logger.info(
        "%s教材内容编写开始：确认案例=%s条（错题=%s，正确=%s），模式=%s，知识卡=%s个",
        subject, len(confirmed), len(wrong_cases), len(correct_cases),
        "完整版" if full_set else "精简版", module_count,
    )
    base_context = {
        "subject": subject, "grade": grade, "date": task.get("source_date"),
        "confirmed_cases": [c.model_data() for c in shortlist],
        "data_note": "仅使用 confirmed_cases；不把待核对或空白项写成确定错题。",
    }
    # ---------- core: overview, strengths, radar, goals, study/parent ----------
    core: dict = {}
    core_error = ""
    application_logger.info("%s学习概况与教学建议生成开始", subject)
    for attempt in range(2):
        if attempt:
            application_logger.warning("%s学习概况第%s稿结构不完整，正在重试", subject, attempt)
        candidate = gateway.generate_json(run, CORE_PROMPT, {**base_context, "validation_feedback": core_error})
        if isinstance(candidate, dict) and clean(candidate.get("overview")):
            core = candidate
            break
        core_error = "上一稿缺少overview或JSON结构不完整，请严格按结构返回。"
    if not core:
        raise ValueError("学习概况与教学建议生成失败：模型未返回有效结构")
    application_logger.info("%s学习概况与教学建议生成完成", subject)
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
    application_logger.info("%s知识梳理模块生成开始：目标=%s个", subject, module_count)
    for attempt in range(2):
        if attempt:
            application_logger.warning("%s知识梳理模块第%s稿数量不足，正在重试", subject, attempt)
        response = gateway.generate_json(run, MODULES_PROMPT, {**module_prompt_context, "validation_feedback": module_error})
        modules = [
            m for raw in objects(response.get("modules"))
            if not (subject == "英语" and is_listening_question({"question_text": str(raw)}))
            if (m := _normalise_module(raw))
        ]
        if len(modules) >= (3 if full_set else 2):
            break
        module_error = f"上一稿只有 {len(modules)} 个合格模块，请补足 {module_count} 个模块，每个含4条bullet、对比表、2道例题。"
    if len(modules) < 2:
        raise ValueError("知识梳理模块未通过结构校验，无法生成讲义")
    modules = modules[:module_count]
    application_logger.info("%s知识梳理模块生成完成：合格=%s个", subject, len(modules))

    # ---------- audit errors + module examples ----------
    def build_error_items() -> list[dict]:
        return [{
            "id": f"错题{index:02d}", "ref": ref, "question": wrong_by_ref[ref].stem,
            "student_answer": wrong_by_ref[ref].original, "answer": wrong_by_ref[ref].answer,
            "human_review": wrong_by_ref[ref].question.human_review or None,
            "diagnosis": wrong_by_ref[ref].diagnosis, "steps": wrong_by_ref[ref].steps,
            "check": wrong_by_ref[ref].check,
        } for index, ref in enumerate(chosen_refs, 1)]

    def build_example_items() -> list[dict]:
        items = []
        for mi, module in enumerate(modules, 1):
            for ei, ex in enumerate(module["examples"], 1):
                items.append({
                    "id": f"例题{mi}.{ei}", "question": ex["q"],
                    "answer": ex["a"], "explanation": ex["hint"],
                })
        return items

    error_items = build_error_items()
    example_items = build_example_items()
    rejected: dict[str, str] = {}
    audit_note = ""
    application_logger.info(
        "%s错题与方法卡独立审校开始：错题=%s项，例题=%s项",
        subject, len(error_items), len(example_items),
    )
    try:
        rejected = _call_audit(gateway, task, error_items + example_items)
    except (ModelGatewayError, ValueError) as exc:
        application_logger.warning("%s独立审校未完成，采用结构与证据校验：%s", subject, exc)
        rejected = {item["id"]: "独立审校未完成，转人工讲解"
                    for item in error_items + example_items}
    if rejected:
        application_logger.warning("%s审校退回 %s 项：%s", subject, len(rejected), "；".join(f"{k}:{v}" for k, v in list(rejected.items())[:5]))
    else:
        application_logger.info("%s错题与方法卡独立审校完成：无退回项", subject)

    # 审校退回的答案/解析先尝试由模型修订并复审，避免因为唯一错题解析不稳直接任务失败。
    if rejected:
        repair_route = gateway.routing.material
        for repair_round in range(1, 3):
            rejected_errors = {k: v for k, v in rejected.items() if k.startswith("错题")}
            rejected_examples = {k: v for k, v in rejected.items() if k.startswith("例题")}
            if not rejected_errors and not rejected_examples:
                break
            error_payload = []
            for index, ref in enumerate(chosen_refs, 1):
                item_id = f"错题{index:02d}"
                if item_id not in rejected_errors:
                    continue
                case = wrong_by_ref[ref]
                error_payload.append({
                    "id": item_id, "ref": ref, "question": case.stem,
                    "context": getattr(case.question, "context", "") or None,
                    "student_answer": case.original,
                    "student_edit": getattr(case.question, "student_edit", "") or None,
                    "teacher_correction": case.correction or None,
                    "current_answer": case.answer, "current_diagnosis": case.diagnosis,
                    "current_steps": case.steps, "current_check": case.check,
                    "audit_reason": rejected_errors[item_id],
                    "human_review": case.question.human_review or None,
                })
            example_payload = []
            for mi, module in enumerate(modules, 1):
                for ei, example in enumerate(module["examples"], 1):
                    item_id = f"例题{mi}.{ei}"
                    if item_id not in rejected_examples:
                        continue
                    example_payload.append({
                        "id": item_id, "module_title": module["title"],
                        "idea": module["idea"], "bullets": module["bullets"],
                        "current_title": example["title"], "current_question": example["q"],
                        "current_hint": example["hint"], "current_answer": example["a"],
                        "audit_reason": rejected_examples[item_id],
                    })
            try:
                response = gateway.generate_json(
                    repair_route, REPAIR_PROMPT,
                    {"subject": subject, "grade": grade,
                     "errors": error_payload, "examples": example_payload},
                )
            except Exception as exc:
                application_logger.warning("%s解析修订第%s轮未完成，保留原审校退回项：%s", subject, repair_round, exc)
                break
            repaired_ids: set[str] = set()
            for raw in objects(response.get("errors")):
                item_id = text(raw.get("id"))
                matched = next(
                    ((index, ref) for index, ref in enumerate(chosen_refs, 1)
                     if f"错题{index:02d}" == item_id),
                    None,
                )
                if not matched or item_id not in rejected_errors:
                    continue
                ref = matched[1]
                case = wrong_by_ref[ref]
                answer = text(raw.get("answer"))
                diagnosis = text(raw.get("diagnosis"))
                steps = lines(raw.get("steps"))
                check = text(raw.get("check"))
                if not (answer and diagnosis and steps):
                    continue
                approved = case.question.human_review
                if approved and not human_answer_matches(answer, approved):
                    application_logger.warning("解析修订不得改变人工确认答案：题号=%s", case.question.number)
                    continue
                case.answer = answer
                case.diagnosis = diagnosis
                case.steps = steps
                if check:
                    case.check = check
                meta = error_meta.get(ref)
                if meta:
                    meta["tag"] = f"{case.source}｜{case.topic or subject}｜{clean(case.diagnosis, 54)}"
                repaired_ids.add(item_id)
            for raw in objects(response.get("examples")):
                item_id = text(raw.get("id"))
                matched = re.fullmatch(r"例题(\d+)\.(\d+)", item_id)
                if not matched or item_id not in rejected_examples:
                    continue
                mi, ei = int(matched.group(1)), int(matched.group(2))
                if not (1 <= mi <= len(modules)):
                    continue
                examples = modules[mi - 1]["examples"]
                if not (1 <= ei <= len(examples)):
                    continue
                q = clean(raw.get("q"), 500)
                a = clean(raw.get("a"), 700)
                if not q or not a:
                    continue
                example = examples[ei - 1]
                example["title"] = clean(raw.get("title"), 50) or example["title"]
                example["q"] = q
                example["hint"] = clean(raw.get("hint"), 500)
                example["a"] = a
                repaired_ids.add(item_id)
            if not repaired_ids:
                application_logger.warning("%s解析修订第%s轮未返回可应用的修订项", subject, repair_round)
                break
            application_logger.info("%s解析修订第%s轮完成：修订=%s项", subject, repair_round, len(repaired_ids))
            rebuilt = [
                item for item in build_error_items() + build_example_items()
                if item["id"] in repaired_ids
            ]
            try:
                re_rejected = _call_audit(gateway, task, rebuilt)
            except Exception as exc:
                application_logger.warning("%s解析修订复审未完成，保留原审校退回项：%s", subject, exc)
                break
            previous_rejected = dict(rejected)
            rejected = {k: v for k, v in rejected.items() if k not in repaired_ids}
            rejected.update(re_rejected)
            if experience_store is not None:
                for item_id in repaired_ids:
                    if item_id in re_rejected or item_id not in previous_rejected:
                        continue
                    matched = next(
                        ((index, ref) for index, ref in enumerate(chosen_refs, 1)
                         if f"错题{index:02d}" == item_id),
                        None,
                    )
                    if not matched:
                        continue
                    case = wrong_by_ref[matched[1]]
                    try:
                        experience_store.add_audit_lesson(
                            subject=subject, grade=grade, category=case.topic or "综合",
                            rejection_reason=previous_rejected[item_id],
                            corrected_diagnosis=case.diagnosis,
                            source_task_id=task.get("task_id"),
                            question_type=getattr(case.question, "question_type", "") or "",
                            topic=case.topic or "综合",
                        )
                    except Exception:
                        pass
            if re_rejected:
                application_logger.warning(
                    "%s解析修订后仍有 %s 项被退回：%s", subject, len(re_rejected),
                    "；".join(f"{k}:{v}" for k, v in list(re_rejected.items())[:4]),
                )
            else:
                application_logger.info("%s解析修订后复审通过：修订=%s项", subject, len(repaired_ids))
        if not rejected:
            application_logger.info("%s错题与方法卡独立审校完成：无退回项", subject)

    # drop rejected errors, keep enough
    kept_refs = []
    for index, ref in enumerate(chosen_refs, 1):
        if f"错题{index:02d}" in rejected:
            wrong_by_ref[ref].status = "uncertain"
            wrong_by_ref[ref].uncertainty = "精讲审核未通过，已转人工讲解。"
            continue
        kept_refs.append(ref)
    if not kept_refs:
        for c in cases:
            c.audit_status = "rejected" if c.status == "incorrect" else "not_selected"
        return question_records(task, questions, cases), manual_only_material(task, questions, cases)
    application_logger.info(
        "%s证据汇总：题目=%s，复核案例=%s，确认错题=%s，正确=%s，精讲=%s，知识卡=%s",
        subject, len(questions), len(cases), len(wrong_cases), len(correct_cases), len(kept_refs), len(modules),
    )
    chosen_cases = [wrong_by_ref[ref] for ref in kept_refs]
    # remove rejected examples
    for mi, module in enumerate(modules, 1):
        module["examples"] = [ex for ei, ex in enumerate(module["examples"], 1) if f"例题{mi}.{ei}" not in rejected]
    modules = [m for m in modules if m["examples"]]
    if len(modules) < 2:
        for c in cases:
            c.audit_status = "unavailable"
        return question_records(task, questions, cases), manual_only_material(task, questions, cases)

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
        application_logger.info(
            "%s分层练习生成开始：第%s稿，当前已有=%s，仍缺=%s",
            subject, attempt + 1, {k: len(v) for k, v in collected.items()}, missing,
        )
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
                    if subject == "英语" and is_listening_question({
                        "section_title": heading, "question_text": q,
                    }):
                        continue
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
        application_logger.info("%s分层练习独立审校开始：候选题目=%s道", subject, len(audit_items))
        try:
            bad = _call_audit(gateway, task, audit_items, quality=False)
        except (ModelGatewayError, ValueError) as exc:
            application_logger.warning("%s分层练习独立审校未完成，采用结构与去重校验：%s", subject, exc)
            bad = {}
        application_logger.info(
            "%s分层练习第%s稿整理完成：审校退回=%s道，当前合格=%s道",
            subject, attempt + 1, len(bad), {k: len(v) for k, v in collected.items()},
        )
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
    application_logger.info(
        "%s分层练习生成完成：题目数=%s",
        subject, {k: len(v) for k, v in collected.items()},
    )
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
        "manual_review": build_manual_review(questions, cases, chosen_cases),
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
    material.manual_review = premium["manual_review"]
    if experience_store is not None:
        added = 0
        for case in chosen_cases:
            if case.conflict:
                continue
            try:
                added += int(experience_store.record_exemplar(
                    subject=subject, grade=grade, category=case.topic or "综合",
                    question=case.stem, student_answer=case.original,
                    answer=case.answer, diagnosis=case.diagnosis,
                    steps=case.steps, check=case.check,
                    question_type=getattr(case.question, "question_type", "") or "",
                    source_task_id=task.get("task_id"),
                    topic=case.topic or "综合",
                ))
            except Exception:
                continue
        stats = experience_store.stats(subject)
        application_logger.info(
            "%s经验库更新完成：新增范例=%s条，当前规则=%s条、范例=%s条",
            subject, added, stats.get("rule", 0), stats.get("exemplar", 0),
        )
    chosen_ids = {id(c) for c in chosen_cases}
    rejected_ids = {id(wrong_by_ref[ref]) for index, ref in enumerate(chosen_refs, 1)
                    if f"错题{index:02d}" in rejected}
    for c in cases:
        c.audit_status = ("passed" if id(c) in chosen_ids else
                          "rejected" if id(c) in rejected_ids else "not_selected")
    application_logger.info(
        "%s教材排版数据组装完成：错题卡=%s，方法卡=%s，分层练习=%s道",
        subject, len(clean_cards), len(theme_modules), total_exercises,
    )
    return question_records(task, questions, cases), material


def _readable(value: Any, sources: dict[str, str]) -> str:
    return re.sub(r"Q\d{3}(?:-\d+)?", lambda m: sources.get(m.group(0), "相关卷面题"), str(value or ""))
