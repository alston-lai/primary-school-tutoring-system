"""Deterministic review material generation for midterm / final / monthly snapshots.

No model is called here: every section is derived from the immutable review
snapshot and its source question records.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .config import HOMEWORK_WORKSPACE_ROOT
from .db import Database
from .document import generate_docx
from .logging_module import application_logger
from .material import Exercise, MaterialData
from .premium_builder import theme_for
from .review import (
    aggregate_knowledge_points,
    collect_review_questions,
    utc_timestamp,
)


REVIEW_TYPE_META = {
    "midterm": {
        "title": "期中复习资料",
        "short": "期中复习",
        "eyebrow": "MIDTERM REVIEW",
        "header": "阶段复习室   /   MIDTERM REVIEW",
        "overview_title": "期中复习概况与知识点回顾",
        "blurb": "汇总阶段已完成作业与题目证据，梳理已掌握和未掌握的知识点，配合分层查漏练习完成期中复习。",
        "tagline": "回看错题　·　查漏补缺　·　独立重做　·　讲清思路",
        "route": [
            ("定范围", "按学期起点到本次发起时间汇总。"),
            ("补漏洞", "重点回看未掌握知识点和错题。"),
            ("做查漏", "独立完成分层练习，遮住答案。"),
            ("再检验", "隔天重做错题并说清依据。"),
        ],
    },
    "final": {
        "title": "期末复习资料",
        "short": "期末复习",
        "eyebrow": "FINAL REVIEW",
        "header": "阶段复习室   /   FINAL REVIEW",
        "overview_title": "期末复习概况与知识点回顾",
        "blurb": "汇总全周期已完成作业与题目证据，区分已掌握、持续未掌握和期中后新增薄弱点，配合跨知识点查漏练习完成期末复习。",
        "tagline": "全周期回看　·　抓持续薄弱　·　综合检验　·　独立过关",
        "route": [
            ("连前后", "汇总全周期，对照期中后新增。"),
            ("抓持续", "优先处理持续未掌握的知识点。"),
            ("做综合", "完成跨知识点查漏练习。"),
            ("再检验", "考前遮住答案重做错题。"),
        ],
    },
    "monthly": {
        "title": "月度复习资料",
        "short": "月度复习",
        "eyebrow": "MONTHLY REVIEW",
        "header": "阶段复习室   /   MONTHLY REVIEW",
        "overview_title": "月度复习概况与知识点回顾",
        "blurb": "汇总本月已完成作业与题目证据，梳理本月已掌握和重点薄弱知识点，配合分层练习完成月度复习。",
        "tagline": "回看本月　·　查漏补缺　·　独立重做　·　讲清思路",
        "route": [
            ("看本月", "汇总本月已完成作业和题目证据。"),
            ("补薄弱", "重点回看本月未掌握知识点。"),
            ("做查漏", "独立完成分层练习。"),
            ("再检验", "隔天重做错题并说清依据。"),
        ],
    },
}
DEFAULT_REVIEW_META = REVIEW_TYPE_META["midterm"]


def review_type_meta(review_type: str) -> dict:
    return REVIEW_TYPE_META.get(review_type, DEFAULT_REVIEW_META)


def _clean(value, limit: int = 2000) -> str:
    if not isinstance(value, str):
        return ""
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", value)
    return value.strip()[:limit]


def _truncate(value, limit: int) -> str:
    text = _clean(value, limit + 1)
    return text if len(text) <= limit else text[: max(1, limit - 1)] + "…"


def _steps(question: dict) -> list[str]:
    raw = question.get("calculation_steps")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [raw]
    if not isinstance(raw, list):
        return []
    return [text for item in raw[:6] if (text := _clean(str(item), 260))]


def _format_range(period_start: str, period_end: str) -> str:
    return f"{str(period_start)[:10]} 至 {str(period_end)[:10]}"


def _period_issue(period_start: str, period_end: str) -> str:
    start = str(period_start)[:10]
    end = str(period_end)[:10]
    return f"{start[:4]} · {start[5:7]} / {start[8:10]} — {end[5:7]} / {end[8:10]}"


def _partition(items: list, limit: int = 12) -> tuple[list, list, list]:
    pool = items[:limit]
    n = len(pool)
    if n == 0:
        return [], [], []
    if n <= 3:
        return pool[:1], pool[1:2], pool[2:3]
    first = max(1, n // 3)
    second = max(1, (n - first) // 2)
    return pool[:first], pool[first:first + second], pool[first + second:]


class _ReviewBuilder:
    def __init__(self, database: Database, review_task_id: str) -> None:
        self.database = database
        self.review_task_id = review_task_id
        review = self._load()
        self.meta = review_type_meta(review["review_type"])

    def _load(self) -> dict:
        connection = self.database.connect()
        try:
            review = connection.execute(
                "SELECT * FROM review_tasks WHERE review_task_id = ?",
                (self.review_task_id,),
            ).fetchone()
            if not review:
                raise KeyError(f"复习任务不存在: {self.review_task_id}")
            review = dict(review)
            student = connection.execute(
                "SELECT display_name FROM students WHERE student_id = ?",
                (review["student_id"],),
            ).fetchone()
            snapshot_id = "snapshot-" + self.review_task_id[7:]
            source_tasks = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT tr.task_id, tr.source_date, tr.completed_at,
                           tr.source_folder, tr.image_total
                    FROM review_snapshot_tasks AS rst
                    JOIN task_records AS tr ON tr.task_id = rst.task_id
                    WHERE rst.snapshot_id = ?
                    ORDER BY tr.completed_at, tr.task_id
                    """,
                    (snapshot_id,),
                ).fetchall()
            ]
            task_ids = [task["task_id"] for task in source_tasks]
            questions = collect_review_questions(connection, task_ids)
            aggregated = aggregate_knowledge_points(questions)
            midterm_boundary = None
            if review["review_type"] == "final":
                boundary = connection.execute(
                    """
                    SELECT MAX(period_end) AS boundary
                    FROM review_tasks
                    WHERE student_id = ? AND grade = ? AND subject = ?
                      AND review_type = 'midterm'
                      AND review_task_id != ?
                      AND period_end <= ?
                      AND status != 'failed'
                    """,
                    (
                        review["student_id"],
                        review["grade"],
                        review["subject"],
                        self.review_task_id,
                        review["period_end"],
                    ),
                ).fetchone()
                midterm_boundary = boundary["boundary"] if boundary else None
        finally:
            connection.close()
        self.review = review
        self.student_name = student["display_name"] if student else review["student_id"]
        self.source_tasks = source_tasks
        self.questions = questions
        self.knowledge_points = aggregated
        self.midterm_boundary = midterm_boundary
        return review

    # ---------- derived views ----------
    def _sorted_kps(self) -> list[dict]:
        rank = {
            "persistent_weak": 0,
            "repeated_weak": 1,
            "weak": 2,
            "needs_verification": 3,
            "mastered": 4,
        }
        return sorted(
            self.knowledge_points,
            key=lambda item: (
                rank.get(item["severity"], 9),
                -item["independent_error_count"],
                -item["occurrence_count"],
                item["knowledge_point_name"],
            ),
        )

    def _weak_kps(self) -> list[dict]:
        return [
            item for item in self._sorted_kps()
            if item["independent_error_count"] > 0
        ]

    def _mastered_kps(self) -> list[dict]:
        return [
            item for item in self._sorted_kps()
            if item["answer_correct"] > 0 and item["independent_error_count"] == 0
        ]

    def _wrong_questions(self) -> list[dict]:
        ordered = []
        index = 0
        for kp in self._weak_kps():
            for question in kp["questions"]:
                if question.get("answer_status") == "incorrect":
                    index += 1
                    ordered.append(
                        {
                            **question,
                            "_kp_name": kp["knowledge_point_name"],
                            "_kp_errors": kp["independent_error_count"],
                            "_kp_attempts": kp["occurrence_count"],
                            "_order": index,
                        }
                    )
        return ordered

    def _uncertain_questions(self) -> list[dict]:
        items = []
        for kp in self._sorted_kps():
            for question in kp["questions"]:
                status = question.get("answer_status")
                if status in {"uncertain", "unanswered"}:
                    items.append(
                        {**question, "_kp_name": kp["knowledge_point_name"]}
                    )
        return items

    def _pending_notes(self) -> list[str]:
        notes = []
        for question in self._uncertain_questions()[:10]:
            date = question.get("source_date") or str(question.get("completed_at") or "")[:10]
            number = question.get("question_number") or "题目"
            reason = _clean(question.get("uncertainty_reason"), 160)
            if question.get("answer_status") == "unanswered":
                reason = reason or "原卷可见作答处留白，请先独立补做。"
            else:
                reason = reason or "作答、图示或批改仍需核对，暂不计入掌握结论。"
            notes.append(f"{date} · {number}：{reason}")
        if self.review["review_type"] == "final" and not self.midterm_boundary:
            notes.append("未找到期中复习快照，无法区分期中前后；本册按全周期汇总。")
        return list(dict.fromkeys(notes))

    def _new_weak_rows(self) -> list[list[str]]:
        if not self.midterm_boundary:
            return []
        boundary = self.midterm_boundary
        rows = []
        for kp in self._weak_kps():
            errors_after = [
                q for q in kp["questions"]
                if q.get("answer_status") == "incorrect"
                and str(q.get("completed_at") or "") > boundary
            ]
            errors_before = [
                q for q in kp["questions"]
                if q.get("answer_status") == "incorrect"
                and str(q.get("completed_at") or "") <= boundary
            ]
            if errors_after and not errors_before:
                rows.append(
                    [
                        kp["knowledge_point_name"],
                        f"{len(errors_after)} 道",
                        f"{kp['independent_error_count']} 道",
                    ]
                )
        return rows

    def _monthly_change_rows(self) -> list[list[str]]:
        try:
            start = datetime.fromisoformat(str(self.review["period_start"]).replace("Z", "+00:00"))
            end = datetime.fromisoformat(str(self.review["period_end"]).replace("Z", "+00:00"))
        except ValueError:
            return []
        middle = start + (end - start) / 2
        middle_text = middle.astimezone(timezone.utc).isoformat(timespec="seconds")
        rows = []
        for kp in self._sorted_kps():
            errors_before = sum(
                1 for q in kp["questions"]
                if q.get("answer_status") == "incorrect"
                and str(q.get("completed_at") or "") <= middle_text
            )
            errors_after = sum(
                1 for q in kp["questions"]
                if q.get("answer_status") == "incorrect"
                and str(q.get("completed_at") or "") > middle_text
            )
            if errors_before and not errors_after and kp["answer_correct"] > 0:
                trend = "改善"
            elif errors_after > errors_before:
                trend = "需关注"
            else:
                continue
            rows.append([kp["knowledge_point_name"], trend, f"前半段 {errors_before} / 后半段 {errors_after}"])
        return rows[:8]

    # ---------- material ----------
    def build(self) -> MaterialData:
        review = self.review
        meta = self.meta
        grade = review["grade"] or "小学"
        subject = review["subject"] or ""
        review_type = review["review_type"]
        theme = theme_for(grade, subject)
        period_start = str(review["period_start"])[:10]
        period_end = str(review["period_end"])[:10]
        range_text = _format_range(review["period_start"], review["period_end"])
        weak = self._weak_kps()
        mastered = self._mastered_kps()
        wrong = self._wrong_questions()
        uncertain = self._uncertain_questions()
        pending = self._pending_notes()
        task_count = len(self.source_tasks)
        question_count = len(self.questions)
        kp_count = len(self.knowledge_points)

        wrong_by_task = Counter(q["task_id"] for q in wrong)
        questions_by_task = Counter(q["task_id"] for q in self.questions)
        coverage = []
        for task in self.source_tasks[:14]:
            date = task.get("source_date") or str(task.get("completed_at") or "")[:10]
            coverage.append(
                [
                    _truncate(date, 18),
                    f"题目 {questions_by_task.get(task['task_id'], 0)} 道 · 错题 {wrong_by_task.get(task['task_id'], 0)} 道",
                    "已纳入本册",
                ]
            )

        # --- strengths / mastered knowledge points ---
        strengths = []
        for kp in mastered[:6]:
            strengths.append(
                [
                    _truncate(kp["knowledge_point_name"], 24),
                    f"本阶段共作答 {kp['occurrence_count']} 题，独立答对 {kp['answer_correct']} 题，未发现独立错误。",
                ]
            )
        if not strengths:
            strengths.append(
                [
                    "阶段作业已完成归档",
                    f"本阶段共 {task_count} 份已完成作业、{question_count} 条题目记录；暂未形成可确认的已掌握知识点，先把错题补稳。",
                ]
            )

        # --- radar rows ---
        radar = []
        for kp in weak[:6]:
            source_dates = "、".join(
                sorted(
                    {
                        str(q.get("source_date") or str(q.get("completed_at") or "")[:10])
                        for q in kp["questions"]
                        if q.get("answer_status") == "incorrect"
                    }
                )
            )
            if kp["severity"] == "persistent_weak":
                reason = "跨多次作业重复出错，需优先处理。"
            elif kp["repeated_error_count"]:
                reason = "阶段内重复出现独立错误。"
            else:
                reason = "阶段内出现独立错误，需要再练一次。"
            radar.append(
                [
                    _truncate(kp["knowledge_point_name"], 22),
                    _truncate(source_dates or "见原作业", 130),
                    reason,
                    "遮住答案重做错题，并完成本册对应练习。",
                ]
            )
        if not radar:
            radar.append(
                [
                    "暂未发现明确薄弱点",
                    f"本阶段 {question_count} 条题目记录",
                    "未发现独立的确定性错误",
                    "保持错题回看，完成本册查漏练习。",
                ]
            )

        # --- error cards ---
        errors = []
        for card_index, question in enumerate(wrong[:8], 1):
            date = question.get("source_date") or str(question.get("completed_at") or "")[:10]
            number = question.get("question_number") or f"错题 {card_index}"
            kp_name = question.get("_kp_name") or "综合应用"
            steps = _steps(question) or [
                "先回到原题，圈出已知条件和所求问题。",
                "遮住答案独立重做，并写下每一步的依据。",
                "对照正确答案检查结果、单位或答句是否完整。",
            ]
            correction = _clean(question.get("teacher_correction_raw"), 200)
            diagnosis = (
                f"本阶段「{kp_name}」共作答 {question.get('_kp_attempts', 0)} 题，"
                f"其中独立错误 {question.get('_kp_errors', 0)} 次。"
            )
            if correction:
                diagnosis += f"卷面订正：{correction}"
            errors.append(
                {
                    "no": f"{card_index:02d}",
                    "label": _truncate(kp_name, 18),
                    "title": _truncate(
                        question.get("question_text") or f"典型错题 {card_index}", 32
                    ),
                    "tag": f"{date} · {number} · {kp_name}",
                    "original": _clean(question.get("question_text"), 1500)
                    or "（原题文字未记录，请查看原卷）",
                    "mine": _clean(question.get("student_answer_raw"), 500) or "未作答 / 未见清晰作答",
                    "diagnosis": diagnosis,
                    "steps": steps,
                    "answer": _clean(question.get("correct_answer"), 500)
                    or "原记录未保存标准答案，请对照原作业批改和周末教材核对。",
                    "check_label": "检验与迁移",
                    "check": "隔天遮住答案再重做一次；换一个数字或同类题，确认方法已经掌握。",
                }
            )

        # --- knowledge point modules ---
        modules = []
        for kp in (weak + [k for k in self._sorted_kps() if k not in weak])[:6]:
            questions = kp["questions"]
            if not questions:
                continue
            bullets = []
            for question in questions[:4]:
                date = question.get("source_date") or str(question.get("completed_at") or "")[:10]
                number = question.get("question_number") or "题目"
                bullets.append(
                    f"{date} {number}：{_truncate(question.get('question_text') or '', 90)}"
                )
            bullets.append(
                f"本阶段数据：作答 {kp['occurrence_count']} 题，独立答对 {kp['answer_correct']}，"
                f"独立错误 {kp['independent_error_count']}，待核对 {kp['uncertain'] + kp['unanswered']}。"
            )
            examples = []
            example_source = [q for q in questions if q.get("answer_status") == "incorrect"] or questions
            for question in example_source[:2]:
                number = question.get("question_number") or "题目"
                examples.append(
                    {
                        "title": f"原题回看 · {number}",
                        "q": _clean(question.get("question_text"), 500) or "（原题文字未记录）",
                        "hint": f"我的作答：{_clean(question.get('student_answer_raw'), 200) or '未作答 / 未见清晰作答'}",
                        "a": _clean(question.get("correct_answer"), 500)
                        or "请对照原作业与老师批改核对。",
                    }
                )
            idea = (
                f"本阶段共作答 {kp['occurrence_count']} 题，独立答对 {kp['answer_correct']}，"
                f"独立错误 {kp['independent_error_count']}，待核对 {kp['uncertain'] + kp['unanswered']}。"
            )
            modules.append(
                {
                    "title": _truncate(kp["knowledge_point_name"], 48),
                    "idea": idea,
                    "bullets": bullets,
                    "examples": examples,
                }
            )

        # --- practice ---
        wrong_with_kp = wrong
        practice_pool = wrong_with_kp + [q for q in uncertain if q not in wrong_with_kp]
        if not practice_pool:
            practice_pool = [
                {
                    "question_text": "翻看本阶段完成的作业和周末教材，挑出曾经出错或犹豫的题目，遮住答案独立重做一遍，并给家长讲清每一步依据。",
                    "correct_answer": "以原作业、老师批改和周末教材为准；能独立做对并讲清方法才算过关。",
                    "question_number": "复习任务",
                    "source_date": period_end,
                    "completed_at": review["period_end"],
                    "_kp_name": "综合复习",
                }
            ]
        basic_items, consolidate_items, challenge_items = _partition(practice_pool)
        labels = (
            ("基础", "基础篇｜错题回炉", "约 15 分钟", basic_items, "错题重做", 2),
            ("巩固", "巩固篇｜同类过关", "约 20 分钟", consolidate_items, "专项巩固", 3),
            ("挑战", "挑战篇｜综合检验", "约 20 分钟", challenge_items, "综合挑战", 4),
        )
        practice_tiers = []
        answer_groups = []
        legacy_exercises: dict[str, list[Exercise]] = {"基础": [], "巩固": [], "挑战": []}
        total_exercises = 0
        for key, title, mins, items, heading, lines in labels:
            if not items:
                continue
            tier_items = []
            answer_parts = []
            for item_index, question in enumerate(items, 1):
                prompt = _clean(question.get("question_text"), 800) or "（原题文字未记录，请查看原周末教材或原卷）"
                tier_items.append({"q": f"{item_index}. {prompt}", "lines": lines})
                answer = _clean(question.get("correct_answer"), 500) or "原记录未保存标准答案，请对照原作业批改核对。"
                source_date = question.get("source_date") or str(question.get("completed_at") or "")[:10]
                number = question.get("question_number") or "—"
                origin = f"来源：{source_date} {number}"
                answer_parts.append(f"{item_index}. {answer}（{origin}）")
                legacy_exercises[key].append(
                    Exercise(prompt, answer, key, origin, lines)
                )
                total_exercises += 1
            practice_tiers.append(
                {
                    "title": title,
                    "meta": mins,
                    "hint": "先独立完成，再翻到书末核对答案；错题重做要求写出每一步依据。",
                    "sections": [
                        {
                            "heading": heading,
                            "items": tier_items,
                        }
                    ],
                }
            )
            answer_groups.append(
                {
                    "title": title.split("｜")[0],
                    "items": [{"label": "答案与思路", "text": "　".join(answer_parts)}],
                }
            )

        # --- goals, extra tables ---
        goals = [
            f"能独立重做「{_truncate(kp['knowledge_point_name'], 24)}」相关错题，并说清每一步依据。"
            for kp in weak[:4]
        ]
        if not goals:
            goals = ["保持已掌握知识点，限时完成本册查漏练习，并逐题自查。"]
        extra_tables = []
        if review_type == "final" and self.midterm_boundary:
            new_weak = self._new_weak_rows()
            extra_tables.append(
                {
                    "title": "期中后新增薄弱点",
                    "headers": ["知识点", "期中后独立错误", "阶段累计错误"],
                    "rows": new_weak
                    or [["暂未发现", "期中后未出现新的知识点错误", "—"]],
                    "widths": [5.8, 6.0, 6.0],
                }
            )
        if review_type == "monthly":
            change_rows = self._monthly_change_rows()
            if change_rows:
                extra_tables.append(
                    {
                        "title": "月内改善和退步",
                        "headers": ["知识点", "变化", "前半段 / 后半段错误"],
                        "rows": change_rows,
                        "widths": [6.2, 3.0, 8.6],
                    }
                )
        if review["review_type"] == "midterm":
            # Midterm keeps the same overview metric grid, no extra table required.
            pass

        # --- overview text ---
        letter = [
            f"亲爱的小同学：这次{meta['short']}汇总了 {range_text} 已完成的 {task_count} 份作业，"
            f"共整理 {question_count} 条题目记录、{kp_count} 个知识点。",
            "复习不是把整份卷子再做一遍：先回看错题，遮住答案独立重做；能把每一步依据讲给家长听，才算真正过关。",
        ]
        overview_subtitle = (
            f"{range_text} · 共 {task_count} 份已完成作业 · {question_count} 条题目证据"
        )
        if review_type == "final":
            subtitle_extra = "全周期汇总，重点区分持续未掌握与期中后新增薄弱点。"
        elif review_type == "midterm":
            subtitle_extra = "阶段汇总，先把未掌握知识点和错题补稳。"
        else:
            subtitle_extra = "月内汇总，回看已掌握与重点薄弱知识点。"
        blurb = meta["blurb"]
        stats = [
            (f"{task_count:02d}", "份已完成作业"),
            (f"{kp_count:02d}", "个覆盖知识点"),
            (f"{len(wrong):02d}", "道典型错题"),
            (f"{total_exercises:02d}", "道查漏练习"),
        ]
        source_line = (
            f"{grade}{subject} · {meta['short']}范围 {range_text}，共 {task_count} 份已完成作业"
            + (
                f"：{'、'.join(_truncate(t.get('source_date') or str(t.get('completed_at') or '')[:10], 16) for t in self.source_tasks[:8])}"
                if self.source_tasks else "。"
            )
        )
        if len(source_line) > 230:
            source_line = source_line[:227] + "…"

        rounds = [
            ["第一轮", "按「重点未掌握知识点」逐项回看错题，遮住答案重做基础篇。", "25 分钟", "□"],
            ["第二轮", "完成巩固篇，把仍然卡住的题讲给家长听。", "30 分钟", "□"],
            ["第三轮", "限时完成挑战篇，对照答案订正并整理考前易错清单。", "30 分钟", "□"],
        ]
        if review_type == "monthly":
            rounds[0][1] = "回看本月「重点薄弱知识点」的错题，遮住答案重做基础篇。"
            rounds[2][1] = "限时完成挑战篇，对照答案订正并整理下月重点。"
        study_intro = [
            f"距离{meta['short']}还有时间时，按三轮推进；时间紧就先做第一轮和第二轮。",
            "只做有依据的查漏：先看错题，再独立重做，最后讲清每一步依据。",
        ]
        study_steps = [
            f"{row[0]}：{row[1]}" for row in rounds
        ]
        parent_guidance = (
            "建议分三次完成，每次 25—30 分钟；先让孩子独立做，再一起核对答案。"
            "复习阶段多问“这一步为什么”，少问“怎么又错了”。"
        )
        parent_checklist = [
            "能否说清每一步求什么、依据是什么。",
            "单位、答句、标点或书写是否完整。",
            "隔天能否独立重做同一道错题。",
            "仍不确定的题是否单独标记并请教老师。",
        ]

        premium = {
            "theme": theme,
            "grade": grade,
            "subject": subject,
            "date": range_text,
            "source": source_line,
            "preflight": (
                "本册依据截止 "
                f"{str(review['period_end'])[:10]} 之前已完成且未删除的作业生成；"
                "证据不足或待核对的题目不计入掌握结论，复习前请结合原卷核对。"
            ),
            "layout": {
                "html_title": meta["title"],
                "document_title": f"{grade}{subject}{meta['title']}",
                "document_subject": f"{meta['short']}资料",
                "header": meta["header"],
                "footer": "回归课本  ·  查漏补缺  ·  错题重做  ·  独立过关",
                "cover_eyebrow": meta["eyebrow"],
                "cover_motto": "回归课本 · 查漏补缺 · 错题重做 · 独立过关",
                "route_title": "复 习 路 线",
                "overview_title": meta["overview_title"],
                "overview_strengths_title": "已掌握知识点",
                "overview_coverage_title": "来源作业与数据概况",
                "overview_radar_title": (
                    "重点未掌握知识点" if review_type != "final" else "持续未掌握与薄弱知识点"
                ),
                "overview_goals_title": "经过这次复习，我要做到",
                "overview_contract_title": "我的复习契约",
                "overview_reflection": [
                    "这次复习，我最有把握的一个方法是：",
                    "考试时遇到同类题，我先检查：",
                ],
                "practice_eyebrow": "PRINTABLE REVIEW PRACTICE  /  可单独打印",
                "practice_title": "分层查漏练习 · 独立闯关",
                "study_title": "复习建议与考前安排",
                "study_rounds_title": "三轮复习：把错题变成考前底气",
                "study_habits_title": "复习阶段要带走的几个好习惯",
                "study_media_title": "关于教学视频与音频资源",
                "study_challenge_title": "复习微项目（选做）",
                "parent_title": "给家长的复习陪伴说明",
                "parent_plan_title": "这份复习资料怎么用",
                "parent_check_title": "检查时看什么",
                "parent_week_title": "一周复习节奏",
                "parent_quote_title": "给家长的一句话",
                "answers_title": "分层查漏练习参考答案与思路提示",
                "answers_subtitle": "先独立完成，再对照订正；开放题鼓励有不同的合理表达。",
            },
            "cover": {
                "title": meta["title"],
                "grade_subject": f"{grade} · {subject}",
                "issue": _period_issue(review["period_start"], review["period_end"]),
                "tagline": meta["tagline"],
                "blurb": blurb,
                "stats": stats,
                "route": [
                    (f"{index:02d}", title, text)
                    for index, (title, text) in enumerate(meta["route"], 1)
                ],
            },
            "overview": {
                "subtitle": f"{overview_subtitle}　{subtitle_extra}",
                "letter": letter,
                "strengths": strengths,
                "coverage": coverage,
                "coverage_headers": ["来源作业 / 日期", "题目与错题", "本册对应"],
                "radar_note": (
                    "按本次复习快照汇总；只统计清晰、已核验的题目证据，● 为优先复习的薄弱点。"
                ),
                "radar": radar,
                "criteria": (
                    "已掌握仅指本阶段有清晰独立答对证据且未出现独立错误的知识点；"
                    "证据不足或待核对的题目不计入掌握结论。"
                ),
                "goals": goals[:5],
                "extra_tables": extra_tables,
                "pending_title": "证据不足与待核对事项",
                "pending": pending,
            },
            "errors_title": (
                "全周期重复错题专题" if review_type == "final" else "阶段重复错题专题"
            ),
            "errors_intro": "先遮住思路，说出“卡在哪一步”，再对照正确方法与检验要求重做。",
            "errors": errors,
            "modules_intro": "把本阶段出现过的题目按知识点归位，先看数据，再回看原题。",
            "modules": modules,
            "practice": {
                "subtitle": "错题重做 · 专项巩固 · 综合检验　｜　练习从新的一页开始，可整份单独打印。",
                "note": [
                    "先独立完成，再翻到书末核对答案；错题重做要求写出每一步依据。",
                    "标为“待核对”的题目先对照原卷或老师批改，确认后再动笔。",
                ],
                "tiers": practice_tiers,
                "workspace": True,
            },
            "answers_note": [
                "先核对结果，再追问每一步求什么。",
                "错题只改错因对应的那一步。",
                "隔天遮住答案重做同一题。",
            ],
            "answers": answer_groups,
            "study": {
                "subtitle": "按轮次完成复习，把错题真正变成会做的题。",
                "intro": study_intro,
                "rounds": rounds,
                "habits": [
                    ["先看错因", "每题先说出卡在哪一步，再动笔重做。"],
                    ["遮住答案", "独立完成后再核对，不边看答案边写。"],
                    ["隔天重做", "当天订正后，隔一天再独立做一次。"],
                    ["讲给家长", "能讲清每一步依据，才算真正掌握。"],
                ],
                "media_title": "不附临时外部链接｜用课本、课堂笔记和周末教材更合适",
                "media": [
                    "没有把临时搜索到的链接硬放进来；优先使用课本、课堂笔记、老师指定微课和各日期目录中的周末教材。",
                    "看后必须回到纸面，独立完成同类题 1—2 道。",
                ],
                "challenge": [
                    "复习微项目｜整理一张考前易错卡",
                    "从本册错题中选 5 道，每道写一句“我上次卡在哪一步”。",
                    "隔天遮住答案重做；全部能独立讲清后，把卡片交给家长抽查。",
                ],
            },
            "parent": {
                "subtitle": "先让孩子讲每一步求什么，再看答案对不对。",
                "intro": [
                    parent_guidance,
                    "关注孩子能否说清错因和依据，而不是只看最终答案。",
                ],
                "plan": [
                    ["第一次", "25 分钟", "回看重点未掌握知识点，完成基础篇。"],
                    ["第二次", "30 分钟", "完成巩固篇，听孩子讲错题思路。"],
                    ["第三次", "30 分钟", "挑战篇限时完成，隔天再测错题。"],
                ],
                "check": parent_checklist,
                "week": [
                    ["当天", "订正错题，完成基础篇。"],
                    ["隔一天", "遮住答案重做错题和巩固篇。"],
                    ["三天后", "重做仍出错的题。"],
                    ["一周后", "完成挑战篇，整理考前易错卡。"],
                ],
                "quote": [
                    "把“怎么又错了”换成“你的依据是什么”",
                    "复习阶段最有效的一句话，是请孩子讲清：这道题我上次卡在哪一步，这次为什么不会卡住。",
                ],
            },
        }

        legacy_wrong = [
            {
                "question_number": card["title"],
                "source": card["tag"],
                "question_text": card["original"],
                "student_answer_raw": card["mine"],
                "error_reason": card["diagnosis"],
                "solution": "\n".join(card["steps"]),
                "correct_answer": card["answer"],
                "check": card["check"],
                "note": "",
                "teacher_correction": "",
            }
            for card in errors
        ]
        legacy_modules = [
            {
                "title": module["title"],
                "goal": module["idea"],
                "rules": module["bullets"],
                "examples": [
                    {
                        "title": example["title"],
                        "prompt": example["q"],
                        "answer": example["a"],
                        "explanation": example["hint"],
                    }
                    for example in module["examples"]
                ],
            }
            for module in modules
        ]
        material = MaterialData(
            title=f"{grade}{subject}｜{meta['title']}",
            student=self.student_name,
            grade=grade,
            subject=subject,
            date_name=range_text,
            overview="\n".join(letter),
            weak_points=[
                f"{kp['knowledge_point_name']}｜错误 {kp['independent_error_count']}/{kp['occurrence_count']} 题"
                for kp in weak[:6]
            ],
            wrong_questions=legacy_wrong,
            examples=[],
            exercises=legacy_exercises,
            parent_guidance=parent_guidance,
            study_suggestion="按轮次完成复习，把错题真正变成会做的题。",
            sources=[
                f"{task.get('source_date') or str(task.get('completed_at') or '')[:10]}"
                for task in self.source_tasks
            ],
            strengths=[f"{a}：{b}" for a, b in strengths],
            pending_review=pending,
            knowledge_modules=legacy_modules,
            study_steps=study_steps,
            parent_checklist=parent_checklist,
            premium=premium,
        )
        material.review_meta = {
            "review_task_id": self.review_task_id,
            "review_type": review_type,
            "task_count": task_count,
            "question_count": question_count,
            "knowledge_point_count": kp_count,
            "wrong_count": len(wrong),
            "pending_count": len(uncertain),
        }
        return material


def build_review_material(database: Database, review_task_id: str) -> MaterialData:
    return _ReviewBuilder(database, review_task_id).build()


def _safe_filename(value: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", value).strip() or "复习资料"


def review_output_dir(
    grade: str, subject: str, *, root: Path | None = None, fallback: bool = False
) -> Path:
    base = Path(root) if root is not None else HOMEWORK_WORKSPACE_ROOT
    if fallback:
        return base / "输出"
    return base / "已完成" / (grade or "未分年级") / (subject or "未分学科") / "复习资料"


def generate_review_material(
    database: Database,
    review_task_id: str,
    *,
    output_root: str | Path | None = None,
) -> dict:
    connection = database.connect()
    try:
        row = connection.execute(
            "SELECT * FROM review_tasks WHERE review_task_id = ?",
            (review_task_id,),
        ).fetchone()
    finally:
        connection.close()
    if not row:
        raise KeyError(f"复习任务不存在: {review_task_id}")
    review = dict(row)
    meta = review_type_meta(review["review_type"])
    now = utc_timestamp()
    with database.transaction() as connection:
        connection.execute(
            "UPDATE review_tasks SET status = 'processing', error_message = NULL, "
            "updated_at = ? WHERE review_task_id = ?",
            (now, review_task_id),
        )
    application_logger.info(
        "复习资料生成开始：review_task_id=%s，类型=%s，学生=%s，学科=%s",
        review_task_id,
        review["review_type"],
        review["student_id"],
        review["subject"],
    )
    try:
        material = build_review_material(database, review_task_id)
        root = Path(output_root) if output_root is not None else None
        try:
            output_dir = review_output_dir(
                review["grade"] or "未分年级",
                review["subject"] or "未分学科",
                root=root,
            )
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            output_dir = review_output_dir(
                review["grade"] or "未分年级",
                review["subject"] or "未分学科",
                root=root,
                fallback=True,
            )
            output_dir.mkdir(parents=True, exist_ok=True)
        filename = _safe_filename(
            f"{meta['title']}_{material.student}_{review['grade'] or ''}_{review['subject'] or ''}_批{review['batch_no']}"
        )
        docx_path = output_dir / f"{filename}.docx"
        generate_docx(material, docx_path)
        completed_at = utc_timestamp()
        with database.transaction() as connection:
            connection.execute(
                "UPDATE review_tasks SET status = 'completed', docx_path = ?, "
                "pdf_path = NULL, error_message = NULL, completed_at = ?, updated_at = ? "
                "WHERE review_task_id = ?",
                (str(docx_path), completed_at, completed_at, review_task_id),
            )
        application_logger.info(
            "复习资料生成完成：review_task_id=%s，DOCX=%s",
            review_task_id,
            docx_path,
        )
        return {
            "success": True,
            "review_task_id": review_task_id,
            "docx_path": str(docx_path),
            "pdf_path": None,
            "error": None,
        }
    except Exception as exc:
        with database.transaction() as connection:
            connection.execute(
                "UPDATE review_tasks SET status = 'failed', docx_path = NULL, "
                "pdf_path = NULL, error_message = ?, updated_at = ? "
                "WHERE review_task_id = ?",
                (str(exc), utc_timestamp(), review_task_id),
            )
        application_logger.error(
            "复习资料生成失败：review_task_id=%s，错误=%s",
            review_task_id,
            str(exc),
        )
        return {
            "success": False,
            "review_task_id": review_task_id,
            "docx_path": None,
            "pdf_path": None,
            "error": str(exc),
        }
