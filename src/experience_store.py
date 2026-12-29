"""持续成长的解析与识别经验库。

两类经验持久化保存在 SQLite：
- rule：人工核查或独立审校修订沉淀的规则；
- exemplar：已通过独立审校的错题解析范例。

每次任务开始前，按学科、年级和当前题目关键词检索相关经验注入提示词；
每次任务成功并完成审校后，把通过审校的解析范例自动写回经验库。
"""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing
from pathlib import Path
from typing import Any

from .config import DATABASE_PATH


DEFAULT_EXPERIENCES = (
    ("语文", "", "句子排序", "语文·句子排序解析要写出具体的承接词和意象对应，如“塘水清如明镜”直接对应“水里倒映着蓝天白云”，不能只写“水里承接塘水”这类不完整理由。"),
    ("通用", "", "排版", "题目本身使用①②③序号标识句子时，正确思路的步骤编号必须使用 1. 2. 3.，不要再用圆圈序号，避免与题目序号混淆。"),
    ("语文", "", "病句辨析", "语文病句题逐项检查动宾搭配、成分残缺（如“读了……使……”缺主语）和“使、并、被、把、的、地、得”等单字，不能把正确项改坏。"),
    ("通用", "", "批改痕迹", "识别卷面时：2 条及以上短划线是学生自改；1 条长划线（包括像长尾巴的勾）是老师判错；原答案旁无划线的答案是订正。"),
    ("语文", "四年级", "老师批改习惯", "四年级语文老师批改错误用单条红色长划线划过答案；旁边无划线的答案常是订正，2 条以上短划线是学生自改。"),
    ("数学", "三年级", "老师批改习惯", "三年级数学老师批改错误用红色叉号×标记；整页常见的红色短斜线/长斜线是逐题打勾表示正确，不是判错。看到红叉×、圈出得数加箭头等才判错，不能把普通红色斜线当成错题。"),
    ("通用", "", "填空题", "识别填空题时：字母紧贴横线如 a____ 是首字母提示；字母与横线之间有空格如 in a ____ 才是冠词加名词空格。"),
    ("通用", "", "审校修订", "独立审校退回答案或解析时，先独立重解并针对退回原因修订，修订后重新审校；仍不通过才降级为待核对。"),
    ("数学", "", "多小题大题", "口算、圈答案、比大小等一道大题包含多个独立小题时，必须按小题拆开逐条识别、逐条判定，不能整题合并掩盖个别错题。"),
    ("数学", "", "看图题", "看图/高度图/线段图先写清每个数字或箭头标注的起点和终点、谁比谁高/长（较高-较低=高度差；已知低和差求高用加，已知高和差求低用减），不能把高度差当成物体高度，也不能把线段图的括号端点错位。"),
    ("数学", "", "作答完整性", "计算列式和结果正确但漏写单位、漏写答句并被老师明确圈出/判错时，应作为表达不完整错题纳入精讲，不能因独立答案相同就当成无错。"),
    ("通用", "", "步骤编号", "正确思路的 steps 每项不要自带①②③或1. 2.编号；排版前先去掉模型自带编号再统一生成一种编号，不能出现“① 1.”重复编号。"),
)


class ExperienceStore:
    def __init__(self, database_path: str | Path | None = None) -> None:
        self.path = Path(database_path or DATABASE_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ensure_schema()
        self.seed_defaults()

    def _connect(self):
        import sqlite3

        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def ensure_schema(self) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS recognition_experience (
                    experience_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content_hash TEXT NOT NULL UNIQUE,
                    subject TEXT NOT NULL,
                    grade TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    source_task_id TEXT,
                    quality INTEGER NOT NULL DEFAULT 1,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    last_used_at TEXT
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_recognition_experience_lookup "
                "ON recognition_experience(kind, subject, grade)"
            )
            connection.commit()

    def _insert(self, *, content_hash: str, subject: str, grade: str, kind: str,
                category: str, title: str, content: str, source_task_id: str | None,
                quality: int = 1) -> bool:
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO recognition_experience(
                    content_hash, subject, grade, kind, category, title, content,
                    source_task_id, quality
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (content_hash, subject or "通用", grade or "", kind, category or "",
                 title or "", content, source_task_id, int(quality)),
            )
            connection.commit()
            return cursor.rowcount > 0

    def seed_defaults(self) -> int:
        inserted = 0
        for subject, grade, category, rule in DEFAULT_EXPERIENCES:
            inserted += int(self.add_rule(
                subject, rule, category=category, grade=grade, source_task_id="seed",
            ))
        return inserted

    def add_rule(self, subject: str, rule: str, *, category: str = "通用",
                 grade: str = "", source_task_id: str | None = None, quality: int = 1) -> bool:
        text = (rule or "").strip()
        if len(text) < 8:
            return False
        content_hash = hashlib.sha256(
            f"rule|{subject}|{grade}|{category}|{text}".encode("utf-8")
        ).hexdigest()[:32]
        return self._insert(
            content_hash=content_hash, subject=subject or "通用", grade=grade,
            kind="rule", category=category or "通用", title=category or "经验规则",
            content=text, source_task_id=source_task_id, quality=quality,
        )

    def add_audit_lesson(self, *, subject: str, grade: str, category: str,
                         rejection_reason: str, corrected_diagnosis: str,
                         source_task_id: str | None = None) -> bool:
        reason = (rejection_reason or "").strip()
        corrected = (corrected_diagnosis or "").strip()
        if not reason:
            return False
        rule = f"审校曾指出：{reason[:120]}"
        if corrected:
            rule += f"；正确做法参考：{corrected[:150]}"
        return self.add_rule(subject, rule, category=category or "审校修订",
                             grade=grade, source_task_id=source_task_id, quality=2)

    def record_exemplar(self, *, subject: str, grade: str, category: str,
                        question: str, student_answer: str | None, answer: str,
                        diagnosis: str, steps: list[str], check: str = "",
                        question_type: str = "", source_task_id: str | None = None) -> bool:
        payload = {
            "question": (question or "").strip()[:500],
            "student_answer": (student_answer or "").strip()[:300],
            "answer": (answer or "").strip()[:300],
            "diagnosis": (diagnosis or "").strip()[:420],
            "steps": [str(item).strip()[:220] for item in (steps or [])][:4],
            "check": (check or "").strip()[:200],
            "question_type": (question_type or "").strip()[:30],
        }
        if not payload["question"] or not payload["answer"] or not payload["diagnosis"]:
            return False
        content = json.dumps(payload, ensure_ascii=False)
        normalized = re.sub(r"\s+", "", f"{subject}|{payload['question']}|{payload['answer']}")
        content_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]
        return self._insert(
            content_hash=content_hash, subject=subject or "通用", grade=grade or "",
            kind="exemplar", category=category or payload["question_type"] or "综合",
            title=category or payload["question_type"] or "解析范例",
            content=content, source_task_id=source_task_id, quality=1,
        )

    @staticmethod
    def _terms(value: str) -> set[str]:
        value = (value or "").lower()
        terms = set(re.findall(r"[a-z0-9]+", value))
        for chunk in re.findall(r"[\u4e00-\u9fff]+", value):
            for index in range(max(0, len(chunk) - 1)):
                terms.add(chunk[index:index + 2])
        return terms

    def build_experience_prompt(self, *, subject: str, grade: str | None = None,
                                query: str = "", limit_rules: int = 5,
                                limit_examples: int = 3) -> str:
        query_terms = self._terms(query)
        with closing(self._connect()) as connection:
            rules = connection.execute(
                """
                SELECT experience_id, subject, grade, category, content, source_task_id, quality, use_count
                FROM recognition_experience
                 WHERE kind = 'rule' AND (subject = ? OR subject IN ('通用', '*'))
                   AND (grade = '' OR grade IS NULL OR grade = ?)
                 ORDER BY quality DESC, use_count ASC, experience_id DESC LIMIT 80
                """,
                (subject, grade or "__none__"),
            ).fetchall()
            exemplars = connection.execute(
                """
                SELECT experience_id, subject, grade, category, title, content, use_count
                FROM recognition_experience
                 WHERE kind = 'exemplar' AND subject = ?
                 ORDER BY experience_id DESC LIMIT 120
                """,
                (subject,),
            ).fetchall()

        def rule_score(row) -> tuple:
            overlap = len(query_terms & self._terms(row["content"] + row["category"]))
            same_grade = 1 if grade and row["grade"] == grade else 0
            return (same_grade, overlap, row["quality"], -row["use_count"], row["experience_id"])

        chosen_rules = sorted(rules, key=rule_score, reverse=True)[:limit_rules]
        scored_examples = []
        for row in exemplars:
            try:
                payload = json.loads(row["content"])
            except (json.JSONDecodeError, TypeError):
                continue
            overlap = len(query_terms & self._terms(row["content"]))
            same_grade = 1 if grade and row["grade"] == grade else 0
            scored_examples.append((
                overlap * 2 + same_grade,
                -row["use_count"],
                row["experience_id"],
                payload,
            ))
        chosen_examples = [item[3] for item in sorted(scored_examples, reverse=True)[:limit_examples]]
        chosen_ids = [row["experience_id"] for row in chosen_rules]
        if chosen_examples:
            chosen_ids.extend(
                row["experience_id"] for row in exemplars
                if json.loads(row["content"]) in chosen_examples
            )
        if chosen_ids:
            placeholders = ",".join("?" for _ in chosen_ids)
            with closing(self._connect()) as connection:
                connection.execute(
                    f"UPDATE recognition_experience SET use_count = use_count + 1, "
                    f"last_used_at = CURRENT_TIMESTAMP WHERE experience_id IN ({placeholders})",
                    chosen_ids,
                )
                connection.commit()
        if not chosen_rules and not chosen_examples:
            return ""
        lines_out = ["历史积累经验（来自以往任务与人工核查，仅供参考，必须以当前题目原文为准，不能照抄历史答案）："]
        if chosen_rules:
            lines_out.append("【经验规则】")
            for row in chosen_rules:
                scope = "·".join(part for part in (row["grade"], row["subject"]) if part)
                lines_out.append(f"- [{scope + '·' if scope else ''}{row['category']}] {row['content'][:220]}")
        if chosen_examples:
            lines_out.append("【历史解析范例】")
            for index, payload in enumerate(chosen_examples, 1):
                steps_text = "；".join(payload.get("steps") or [])[:260]
                lines_out.append(
                    f"{index}. 题目：{payload.get('question', '')[:160]}"
                    f"｜学生答案：{payload.get('student_answer') or '未作答'}"
                    f"｜正确答案：{payload.get('answer', '')[:100]}"
                    f"｜诊断：{payload.get('diagnosis', '')[:180]}"
                    + (f"｜步骤：{steps_text}" if steps_text else "")
                )
        return "\n".join(lines_out)[:2400]

    def stats(self, subject: str | None = None) -> dict[str, int]:
        with closing(self._connect()) as connection:
            if subject:
                rows = connection.execute(
                    "SELECT kind, COUNT(*) AS count FROM recognition_experience "
                    "WHERE subject = ? GROUP BY kind", (subject,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT kind, COUNT(*) AS count FROM recognition_experience GROUP BY kind"
                ).fetchall()
        result = {"rule": 0, "exemplar": 0}
        for row in rows:
            result[row["kind"]] = int(row["count"])
        result["total"] = result["rule"] + result["exemplar"]
        return result
