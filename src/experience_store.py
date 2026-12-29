"""持续成长的解析与识别经验库（SQLite + 结构化检索 + FTS5 轻量 RAG）。

两类经验持久化保存在 SQLite：
- rule：人工核查或独立审校修订沉淀的规则；
- exemplar：已通过独立审校的错题解析范例。

每次任务开始前，按学科、年级、题型、知识点和关键词做
“结构化过滤 + SQLite FTS5 全文检索 + 关键词打分”的混合检索，
将最相关的少量规则和范例注入提示词；每次任务结束记录检索命中及
任务结果反馈，用于持续评估和优化经验质量。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from .config import DATABASE_PATH
from .question_scope import LISTENING_PATTERN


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
    ("数学", "三年级", "书写与单位", "得数被红圈且箭头指向等号，可能提醒结果要紧接等号；得数后有空括号，可能提醒补单位。数值、列式、书写位置和单位分开判断，不能因为有圈箭头就改掉计算正确的得数。"),
    ("数学", "", "数量关系与运算顺序", "每天多几应加到原来每天的数量上，不能加到总量上；同时检查混合运算是否先乘除后加减。移多补少先求移动后的平均量，原来移出方加回、移入方减去转移量；竖式数字必须与原题逐字核对，区分抄数错与计算错。"),
)


class ExperienceStore:
    def __init__(self, database_path: str | Path | None = None) -> None:
        self.path = Path(database_path or DATABASE_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fts_available = False
        self.ensure_schema()
        self.seed_defaults()

    def _connect(self):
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
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(recognition_experience)").fetchall()
            }
            legacy_table = "state" not in columns
            migrations = {
                "question_type": "TEXT NOT NULL DEFAULT ''",
                "topic": "TEXT NOT NULL DEFAULT ''",
                "error_type": "TEXT NOT NULL DEFAULT ''",
                "keywords": "TEXT NOT NULL DEFAULT ''",
                "success_count": "INTEGER NOT NULL DEFAULT 0",
                "failure_count": "INTEGER NOT NULL DEFAULT 0",
                "state": "TEXT NOT NULL DEFAULT 'pending'",
                "audit_status": "TEXT NOT NULL DEFAULT 'unreviewed'",
                "audit_version": "TEXT NOT NULL DEFAULT ''",
                "source_question_key": "TEXT NOT NULL DEFAULT ''",
                "quarantine_reason": "TEXT NOT NULL DEFAULT ''",
            }
            for column, definition in migrations.items():
                if column not in columns:
                    connection.execute(
                        f"ALTER TABLE recognition_experience ADD COLUMN {column} {definition}"
                    )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_recognition_experience_lookup "
                "ON recognition_experience(kind, subject, grade)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS experience_usage_logs (
                    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT,
                    experience_id INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    subject TEXT,
                    grade TEXT,
                    category TEXT,
                    question_type TEXT,
                    match_score REAL NOT NULL DEFAULT 0,
                    rank_index INTEGER NOT NULL DEFAULT 0,
                    outcome TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            usage_columns = {row["name"] for row in connection.execute("PRAGMA table_info(experience_usage_logs)")}
            if "quality_outcome" not in usage_columns:
                connection.execute("ALTER TABLE experience_usage_logs ADD COLUMN quality_outcome TEXT")
            connection.execute("UPDATE recognition_experience SET state='verified', audit_status='passed' WHERE source_task_id='seed'")
            if legacy_table:
                connection.execute(
                    "UPDATE recognition_experience SET state='verified', audit_status='legacy' "
                    "WHERE source_task_id IS NULL OR source_task_id != 'seed'"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_experience_usage_task "
                "ON experience_usage_logs(task_id)"
            )
            try:
                connection.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS recognition_experience_fts
                    USING fts5(experience_id UNINDEXED, search_text, tokenize='unicode61')
                    """
                )
                self.fts_available = True
            except sqlite3.OperationalError:
                self.fts_available = False
            if self.fts_available:
                fts_ids = {
                    int(row[0]) for row in connection.execute(
                        "SELECT experience_id FROM recognition_experience_fts"
                    ).fetchall()
                }
                rows = connection.execute(
                    """
                    SELECT experience_id, title, category, content, question_type,
                           topic, error_type, keywords
                    FROM recognition_experience
                    """
                ).fetchall()
                for row in rows:
                    if int(row["experience_id"]) in fts_ids:
                        continue
                    connection.execute(
                        "INSERT INTO recognition_experience_fts(experience_id, search_text) "
                        "VALUES (?, ?)",
                        (int(row["experience_id"]), self._search_text_from_row(row)),
                    )
            connection.commit()

    def _search_text_from_row(self, row: Any) -> str:
        parts = [
            row["title"] if "title" in row.keys() else "",
            row["category"] if "category" in row.keys() else "",
            row["content"] if "content" in row.keys() else "",
            row["question_type"] if "question_type" in row.keys() else "",
            row["topic"] if "topic" in row.keys() else "",
            row["error_type"] if "error_type" in row.keys() else "",
            row["keywords"] if "keywords" in row.keys() else "",
        ]
        return self._search_text(" ".join(parts))

    @classmethod
    def _search_text(cls, value: str) -> str:
        return " ".join(sorted(cls._terms(value)))

    def _insert(self, *, content_hash: str, subject: str, grade: str, kind: str,
                category: str, title: str, content: str, source_task_id: str | None,
                question_type: str = "", topic: str = "", error_type: str = "",
                keywords: str = "", quality: int = 1, audit_status: str = "unreviewed",
                audit_version: str = "", source_question_key: str = "") -> bool:
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO recognition_experience(
                    content_hash, subject, grade, kind, category, title, content,
                    source_task_id, quality, question_type, topic, error_type, keywords
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (content_hash, subject or "通用", grade or "", kind, category or "",
                 title or "", content, source_task_id, int(quality),
                 question_type or "", topic or "", error_type or "", keywords or ""),
            )
            inserted = cursor.rowcount > 0
            if inserted:
                connection.execute(
                    "UPDATE recognition_experience SET state=?, audit_status=?, audit_version=?, source_question_key=? WHERE experience_id=?",
                    ("verified" if source_task_id == "seed" else "pending",
                     "passed" if source_task_id == "seed" else audit_status,
                     audit_version, source_question_key, cursor.lastrowid),
                )
            if inserted and self.fts_available:
                row = {
                    "title": title or "", "category": category or "", "content": content,
                    "question_type": question_type or "", "topic": topic or "",
                    "error_type": error_type or "", "keywords": keywords or "",
                }
                connection.execute(
                    "INSERT INTO recognition_experience_fts(experience_id, search_text) "
                    "VALUES (?, ?)",
                    (int(cursor.lastrowid), self._search_text_from_row(row)),
                )
            connection.commit()
            return inserted

    def seed_defaults(self) -> int:
        inserted = 0
        for subject, grade, category, rule in DEFAULT_EXPERIENCES:
            inserted += int(self.add_rule(
                subject, rule, category=category, grade=grade, source_task_id="seed",
            ))
        return inserted

    def add_rule(self, subject: str, rule: str, *, category: str = "通用",
                 grade: str = "", source_task_id: str | None = None, quality: int = 1,
                 question_type: str = "", topic: str = "", error_type: str = "",
                  keywords: str = "", audit_status: str = "unreviewed",
                  audit_version: str = "") -> bool:
        text = (rule or "").strip()
        if len(text) < 8:
            return False
        content_hash = hashlib.sha256(
            f"rule|{subject}|{grade}|{question_type}|{topic}|{error_type}|{category}|{text}".encode("utf-8")
        ).hexdigest()[:32]
        return self._insert(
            content_hash=content_hash, subject=subject or "通用", grade=grade,
            kind="rule", category=category or "通用", title=category or "经验规则",
            content=text, source_task_id=source_task_id, quality=quality,
            question_type=question_type, topic=topic, error_type=error_type,
            keywords=keywords,
            audit_status=audit_status, audit_version=audit_version,
        )

    def add_audit_lesson(self, *, subject: str, grade: str, category: str,
                         rejection_reason: str, corrected_diagnosis: str,
                         source_task_id: str | None = None,
                         question_type: str = "", topic: str = "",
                         error_type: str = "") -> bool:
        reason = (rejection_reason or "").strip()
        corrected = (corrected_diagnosis or "").strip()
        if not reason:
            return False
        rule = f"审校曾指出：{reason[:120]}"
        if corrected:
            rule += f"；正确做法参考：{corrected[:150]}"
        return self.add_rule(subject, rule, category=category or "审校修订",
                             grade=grade, source_task_id=source_task_id, quality=2,
                             question_type=question_type, topic=topic or category,
                             error_type=error_type, audit_status="passed", audit_version="audit-v2")

    def record_exemplar(self, *, subject: str, grade: str, category: str,
                        question: str, student_answer: str | None, answer: str,
                        diagnosis: str, steps: list[str], check: str = "",
                        question_type: str = "", source_task_id: str | None = None,
                         topic: str = "", error_type: str = "",
                         keywords: str = "", audit_status: str = "passed",
                         audit_version: str = "audit-v2", source_question_key: str = "") -> bool:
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
        category_value = (category or payload["question_type"] or "综合").strip()
        return self._insert(
            content_hash=content_hash, subject=subject or "通用", grade=grade or "",
            kind="exemplar", category=category_value,
            title=category or payload["question_type"] or "解析范例",
            content=content, source_task_id=source_task_id, quality=1,
            question_type=payload["question_type"], topic=topic or category_value,
            error_type=error_type, keywords=keywords,
            audit_status=audit_status, audit_version=audit_version, source_question_key=source_question_key,
        )

    @staticmethod
    def _terms(value: str) -> set[str]:
        value = (value or "").lower()
        terms = set(re.findall(r"[a-z0-9]+", value))
        for chunk in re.findall(r"[\u4e00-\u9fff]+", value):
            for index in range(max(0, len(chunk) - 1)):
                terms.add(chunk[index:index + 2])
        return terms

    @staticmethod
    def _fts_query(terms: set[str]) -> str:
        tokens = []
        for term in sorted(terms):
            if len(term) < 2:
                continue
            tokens.append('"' + term.replace('"', '""') + '"')
            if len(tokens) >= 80:
                break
        return " OR ".join(tokens)

    def _fts_ranks(self, connection, query_terms: set[str]) -> dict[int, float]:
        if not self.fts_available or not query_terms:
            return {}
        query = self._fts_query(query_terms)
        if not query:
            return {}
        try:
            rows = connection.execute(
                """
                SELECT experience_id, bm25(recognition_experience_fts) AS score
                FROM recognition_experience_fts
                WHERE recognition_experience_fts MATCH ?
                ORDER BY score LIMIT 200
                """,
                (query,),
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        total = max(1, len(rows))
        return {
            int(row["experience_id"]): 2.0 * (1.0 - index / total)
            for index, row in enumerate(rows)
        }

    def build_experience_prompt(self, *, subject: str, grade: str | None = None,
                                query: str = "", limit_rules: int = 5,
                                limit_examples: int = 3,
                                question_types: list[str] | None = None,
                                task_id: str | None = None) -> str:
        query_terms = self._terms(query)
        qtypes = {str(item).strip() for item in (question_types or []) if str(item).strip()}
        with closing(self._connect()) as connection:
            fts_ranks = self._fts_ranks(connection, query_terms)
            rules = connection.execute(
                """
                SELECT experience_id, subject, grade, category, content, source_task_id,
                       quality, use_count, question_type, topic, error_type, keywords
                FROM recognition_experience
                 WHERE kind = 'rule' AND state='verified' AND (subject = ? OR subject IN ('通用', '*'))
                   AND (grade = '' OR grade IS NULL OR grade = ?)
                 ORDER BY quality DESC, use_count ASC, experience_id DESC
                """,
                (subject, grade or "__none__"),
            ).fetchall()
            exemplars = connection.execute(
                """
                SELECT experience_id, subject, grade, category, title, content, use_count,
                       question_type, topic, error_type, keywords
                FROM recognition_experience
                 WHERE kind = 'exemplar' AND state='verified' AND subject = ?
                   AND (grade = '' OR grade IS NULL OR grade = ?)
                 ORDER BY experience_id DESC
                """,
                (subject, grade or "__none__"),
            ).fetchall()

        def metadata_score(row) -> float:
            score = 0.0
            row_type = row["question_type"] if "question_type" in row.keys() else ""
            if row_type and row_type in qtypes:
                score += 3.0
            metadata_text = " ".join(
                str(row[key] or "") for key in ("question_type", "topic", "error_type", "keywords")
                if key in row.keys()
            )
            score += 0.2 * len(query_terms & self._terms(metadata_text))
            if grade and row["grade"] == grade:
                score += 2.0
            return score

        scored_rules = []
        for row in rules:
            if subject == "英语" and LISTENING_PATTERN.search(row["content"]):
                continue
            overlap = len(query_terms & self._terms(
                " ".join([row["content"], row["category"], row["question_type"] or "",
                          row["topic"] or "", row["error_type"] or "", row["keywords"] or ""])
            ))
            score = (
                metadata_score(row)
                + overlap * 0.05
                + fts_ranks.get(int(row["experience_id"]), 0.0)
                + row["quality"] * 0.1
                - row["use_count"] * 0.001
            )
            scored_rules.append((score, row))
        scored_rules.sort(key=lambda item: (item[0], item[1]["experience_id"]), reverse=True)
        chosen_rules = scored_rules[:limit_rules]

        scored_examples = []
        for row in exemplars:
            if subject == "英语" and LISTENING_PATTERN.search(row["content"]):
                continue
            try:
                payload = json.loads(row["content"])
            except (json.JSONDecodeError, TypeError):
                continue
            overlap = len(query_terms & self._terms(row["content"]))
            if overlap == 0:
                continue
            score = (
                metadata_score(row)
                + overlap * 0.05
                + fts_ranks.get(int(row["experience_id"]), 0.0)
                - row["use_count"] * 0.001
            )
            scored_examples.append((score, row, payload))
        scored_examples.sort(key=lambda item: (item[0], item[1]["experience_id"]), reverse=True)
        chosen_examples = scored_examples[:limit_examples]

        selected: list[tuple[str, Any, float]] = [
            ("rule", row, score) for score, row in chosen_rules
        ] + [
            ("exemplar", row, score) for score, row, _payload in chosen_examples
        ]
        if selected:
            with closing(self._connect()) as connection:
                for rank_index, (kind, row, score) in enumerate(selected, 1):
                    connection.execute(
                        """
                        INSERT INTO experience_usage_logs(
                            task_id, experience_id, kind, subject, grade, category,
                            question_type, match_score, rank_index
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (task_id, int(row["experience_id"]), kind, row["subject"],
                         row["grade"], row["category"],
                         row["question_type"] if "question_type" in row.keys() else "",
                         round(float(score), 6), rank_index),
                    )
                placeholders = ",".join("?" for _ in selected)
                connection.execute(
                    f"UPDATE recognition_experience SET use_count = use_count + 1, "
                    f"last_used_at = CURRENT_TIMESTAMP "
                    f"WHERE experience_id IN ({placeholders})",
                    [int(row["experience_id"]) for _, row, _ in selected],
                )
                connection.commit()
        if not selected:
            return ""
        lines_out = ["历史积累经验（来自以往任务与人工核查，仅供参考，必须以当前题目原文为准，不能照抄历史答案）："]
        if chosen_rules:
            lines_out.append("【经验规则】")
            for score, row in chosen_rules:
                scope = "·".join(part for part in (row["grade"], row["subject"]) if part)
                type_note = f"·{row['question_type']}" if row["question_type"] else ""
                lines_out.append(
                    f"- [{scope + '·' if scope else ''}{row['category']}{type_note}] "
                    f"{row['content'][:220]}"
                )
        if chosen_examples:
            lines_out.append("【历史解析范例】")
            for index, (_score, _row, payload) in enumerate(chosen_examples, 1):
                steps_text = "；".join(payload.get("steps") or [])[:260]
                lines_out.append(
                    f"{index}. 题目：{payload.get('question', '')[:160]}"
                    f"｜学生答案：{payload.get('student_answer') or '未作答'}"
                    f"｜正确答案：{payload.get('answer', '')[:100]}"
                    f"｜诊断：{payload.get('diagnosis', '')[:180]}"
                    + (f"｜步骤：{steps_text}" if steps_text else "")
                )
        return "\n".join(lines_out)[:2400]

    def record_task_outcome(self, task_id: str | None, outcome: str) -> int:
        """Execution outcome is not evidence of answer quality."""
        if not task_id:
            return 0
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT DISTINCT experience_id FROM experience_usage_logs "
                "WHERE task_id = ? AND outcome IS NULL",
                (task_id,),
            ).fetchall()
            if not rows:
                return 0
            connection.execute(
                "UPDATE experience_usage_logs SET outcome = ? "
                "WHERE task_id = ? AND outcome IS NULL",
                (outcome, task_id),
            )
            connection.commit()
            return len(rows)

    def publish_task_experiences(self, task_id: str) -> int:
        """Called only after PDF publication and successful archive."""
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "UPDATE recognition_experience SET state='verified' "
                "WHERE source_task_id=? AND state='pending' AND audit_status='passed'", (task_id,))
            connection.commit()
            return cursor.rowcount

    def quarantine_task(self, task_id: str, reason: str) -> int:
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "UPDATE recognition_experience SET state='quarantined', quarantine_reason=? "
                "WHERE source_task_id=? AND source_task_id!='seed'", (reason, task_id))
            connection.commit()
            return cursor.rowcount

    def record_quality_feedback(self, task_id: str, passed: bool) -> int:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT DISTINCT experience_id FROM experience_usage_logs WHERE task_id=? AND quality_outcome IS NULL",
                (task_id,)).fetchall()
            if not rows:
                return 0
            for row in rows:
                column = "success_count" if passed else "failure_count"
                connection.execute(f"UPDATE recognition_experience SET {column}={column}+1 WHERE experience_id=?",
                                   (row["experience_id"],))
            connection.execute("UPDATE experience_usage_logs SET quality_outcome=? WHERE task_id=? AND quality_outcome IS NULL",
                               ("passed" if passed else "failed", task_id))
            connection.commit()
            return len(rows)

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
