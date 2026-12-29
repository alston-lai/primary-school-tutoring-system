import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.experience_store import ExperienceStore
from src.premium_builder import number_steps


class ExperienceStoreTest(unittest.TestCase):
    def test_growth_store_persists_rules_and_exemplars(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ExperienceStore(Path(tmp) / "learning.db")
            initial = store.stats("语文")
            self.assertGreaterEqual(initial["rule"], 1)
            self.assertEqual(initial["exemplar"], 0)

            prompt = store.build_experience_prompt(
                subject="语文", grade="四年级", query="句子排序 塘水清如明镜 倒映蓝天白云",
            )
            self.assertIn("历史积累经验", prompt)
            self.assertIn("句子排序", prompt)

            added = store.record_exemplar(
                subject="语文", grade="四年级", category="句子排序",
                question="给下列句子排序：②塘水清如明镜。⑥水里倒映着蓝天白云。",
                student_answer="C", answer="D（③②⑥④⑤①）",
                diagnosis="“清如明镜”直接承接“水里倒映着蓝天白云”。",
                steps=["先找总起句③", "②后紧接⑥"], check="抓承接词",
                question_type="选择题", source_task_id="task-1",
            )
            self.assertTrue(added)
            duplicate = store.record_exemplar(
                subject="语文", grade="四年级", category="句子排序",
                question="给下列句子排序：②塘水清如明镜。⑥水里倒映着蓝天白云。",
                student_answer="C", answer="D（③②⑥④⑤①）",
                diagnosis="“清如明镜”直接承接“水里倒映着蓝天白云”。",
                steps=["先找总起句③", "②后紧接⑥"], check="抓承接词",
                question_type="选择题", source_task_id="task-1",
            )
            self.assertFalse(duplicate)
            self.assertEqual(store.stats("语文")["exemplar"], 1)
            store.publish_task_experiences("task-1")

            prompt_after = store.build_experience_prompt(
                subject="语文", grade="四年级", query="排序题 清如明镜",
            )
            self.assertIn("历史解析范例", prompt_after)
            self.assertIn("清如明镜", prompt_after)

            lesson_added = store.add_audit_lesson(
                subject="语文", grade="四年级", category="句子排序",
                rejection_reason="理由没有写完整",
                corrected_diagnosis="“塘水清如明镜”对应“水里倒映着蓝天白云”。",
                source_task_id="task-1",
            )
            self.assertTrue(lesson_added)
            self.assertGreater(store.stats("语文")["rule"], initial["rule"])

    def test_fts_metadata_retrieval_logs_and_outcome_feedback(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "learning.db"
            store = ExperienceStore(db_path)
            self.assertTrue(store.fts_available)
            store.record_exemplar(
                subject="数学", grade="三年级", category="句子排序",
                question="看图列式：线段图求学校到超市的距离",
                student_answer="435+516-623=328", answer="328米",
                diagnosis="漏写单位，作答不完整。",
                steps=["先求总长"], check="回代验算",
                question_type="解决问题", topic="看图列式",
                error_type="作答不完整", source_task_id="task-fts",
                keywords="线段图 学校 超市 单位",
            )
            store.publish_task_experiences("task-fts")
            prompt = store.build_experience_prompt(
                subject="数学", grade="三年级", query="线段图 学校 超市 单位 漏写",
                question_types=["解决问题"], task_id="task-fts",
            )
            self.assertIn("线段图", prompt)
            self.assertIn("历史解析范例", prompt)
            connection = sqlite3.connect(db_path)
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT experience_id, outcome, match_score FROM experience_usage_logs "
                "WHERE task_id = ?", ("task-fts",),
            ).fetchall()
            self.assertTrue(rows)
            self.assertTrue(all(row["outcome"] is None for row in rows))
            self.assertEqual(store.record_task_outcome("task-fts", "success"), len(rows))
            rows = connection.execute(
                "SELECT DISTINCT outcome FROM experience_usage_logs WHERE task_id = ?",
                ("task-fts",),
            ).fetchall()
            self.assertEqual([row["outcome"] for row in rows], ["success"])
            success_count = connection.execute(
                "SELECT MAX(success_count) FROM recognition_experience"
            ).fetchone()[0]
            self.assertEqual(success_count, 0)
            self.assertGreaterEqual(store.record_quality_feedback("task-fts", True), 1)
            success_count = connection.execute(
                "SELECT MAX(success_count) FROM recognition_experience"
            ).fetchone()[0]
            connection.close()
            self.assertEqual(success_count, 1)

    def test_old_experience_table_is_migrated_with_new_metadata_and_fts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old.db"
            connection = sqlite3.connect(db_path)
            connection.execute(
                """
                CREATE TABLE recognition_experience (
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
                "INSERT INTO recognition_experience(content_hash, subject, grade, kind, category, title, content) "
                "VALUES ('old-hash', '数学', '三年级', 'rule', '批改习惯', '旧规则', '三年级数学老师用红叉判错')"
            )
            connection.commit()
            connection.close()
            store = ExperienceStore(db_path)
            columns = {
                row[1] for row in sqlite3.connect(db_path).execute(
                    "PRAGMA table_info(recognition_experience)"
                ).fetchall()
            }
            self.assertIn("question_type", columns)
            self.assertIn("success_count", columns)
            prompt = store.build_experience_prompt(
                subject="数学", grade="三年级", query="红叉判错",
            )
            self.assertIn("三年级数学老师用红叉判错", prompt)

    def test_teacher_marking_habit_loaded_by_grade_and_subject(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ExperienceStore(Path(tmp) / "learning.db")
            math_grade3 = store.build_experience_prompt(
                subject="数学", grade="三年级", query="25+66 红叉 红斜线",
            )
            self.assertIn("三年级数学老师", math_grade3)
            self.assertIn("红色叉号", math_grade3)
            chinese_grade4 = store.build_experience_prompt(
                subject="语文", grade="四年级", query="长划线 订正",
            )
            self.assertIn("四年级语文老师", chinese_grade4)
            self.assertIn("红色长划线", chinese_grade4)
            math_grade4 = store.build_experience_prompt(
                subject="数学", grade="四年级", query="红斜线",
            )
            self.assertNotIn("三年级数学老师", math_grade4)


class StepNumberingTest(unittest.TestCase):
    def test_steps_avoid_circled_numbers_when_stem_uses_them(self):
        stem = "给下列句子排序：①人们都说……②村前有一口大水塘……③山脚下……"
        self.assertEqual(number_steps(["a", "b"], stem), ["1. a", "2. b"])
        self.assertEqual(number_steps(["a", "b"], "普通阅读题"), ["① a", "② b"])

    def test_steps_strip_model_supplied_numbering_to_avoid_duplicates(self):
        steps = ["① 1. 计划每天：308÷7=44（袋）", "(2) 实际每天：44+8=52（袋）", "第3步：作答"]
        self.assertEqual(
            number_steps(steps, "计划7天销售308袋大米"),
            ["① 计划每天：308÷7=44（袋）", "② 实际每天：44+8=52（袋）", "③ 作答"],
        )
        self.assertEqual(
            number_steps(steps, "句子排序：①人们都说……"),
            ["1. 计划每天：308÷7=44（袋）", "2. 实际每天：44+8=52（袋）", "3. 作答"],
        )
        self.assertEqual(number_steps(["20×6=120（棵）"], "植树问题"), ["① 20×6=120（棵）"])


if __name__ == "__main__":
    unittest.main()
