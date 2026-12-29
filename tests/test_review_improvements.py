import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from src.evidence import (
    crop_question, diagram_distance, merge_image_result, question_evidence,
    resolve_text_contexts,
)
from src.experience_store import ExperienceStore
from src.math_material import MathQuestion
from src.language_material import parse_language_case, question_records


class ReviewImprovementsTest(unittest.TestCase):
    def test_diagram_constraints_confirm_328_not_542(self):
        relations = [
            {"start": "学校", "end": "医院", "value": 435, "unit": "米"},
            {"start": "医院", "end": "明明家", "value": 516, "unit": "米"},
            {"start": "超市", "end": "明明家", "value": 623, "unit": "米"},
        ]
        self.assertEqual(diagram_distance(relations, {"start": "学校", "end": "超市"}), 328)
        with self.assertRaises(ValueError):
            diagram_distance(relations + [
                {"start": "学校", "end": "超市", "value": 542, "unit": "米"},
            ], {"start": "学校", "end": "超市"})
        with self.assertRaises(ValueError):
            diagram_distance([
                {"start": "树", "end": "长颈鹿", "value": 72, "unit": "厘米"},
                {"start": "小象", "end": "树", "value": 1, "unit": "米"},
            ], {"start": "小象", "end": "长颈鹿"})

    def test_bbox_validation_and_original_crop(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "page.jpg"
            Image.new("RGB", (500, 800), "white").save(path)
            self.assertIsNone(crop_question(path, [0.2, 0.2, 1.2, 0.5], folder, "bad"))
            output = crop_question(path, [0.1, 0.1, 0.4, 0.4], folder, "q1")
            self.assertTrue(output.is_file())
            with Image.open(output) as crop:
                self.assertGreater(crop.width, 100)
                self.assertLess(crop.width, 300)

    def test_conflicting_image_reviews_become_uncertain_not_first_wins(self):
        first = {"status": "correct", "student_answer": "B", "answer": "B"}
        second = {"status": "incorrect", "student_answer": "B", "answer": "A"}
        merged = merge_image_result(first, second)
        self.assertEqual(merged["status"], "uncertain")
        self.assertTrue(merged["_conflict"])
        self.assertEqual(merge_image_result(None, first), first)

    def test_text_context_propagated_but_picture_misread_never_propagated(self):
        first = MathQuestion("Q1", "p.jpg", "h", 1, "B1", "阅读", "A", "clear", "", [],
                             context="Hi, I am Bella. The bees and butterflies play with me.")
        second = MathQuestion("Q2", "p.jpg", "h", 2, "B2", "Who play?", "B", "clear", "", [],
                              context="同B1短文原文。")
        pic = MathQuestion("Q3", "p.jpg", "h", 3, "七1", "配图", "C", "clear", "", [],
                           context="图片A-E依次为：A雪地；C青蛙；E树。")
        pic2 = MathQuestion("Q4", "p.jpg", "h", 4, "七3", "听青蛙", "E", "clear", "", [],
                            context="同七1图片说明。")
        questions = [first, second, pic, pic2]
        resolve_text_contexts(questions)
        self.assertEqual(second.context, first.context)
        self.assertTrue(second.context_source.startswith("h:B1"))
        self.assertEqual(pic2.context, "同七1图片说明。")
        self.assertEqual(pic2.context_source, "")

    def test_evidence_payload_keeps_trace_and_keeps_analysis_on_unresolved(self):
        q = MathQuestion("Q1", "p.jpg", "h", 1, "六-1", "原题", "A", "clear", "", [],
                         teacher_mark="incorrect", student_edit="原B改C",
                         raw_evidence={"teacher_mark": "incorrect"},
                         bbox=[.1, .2, .5, .8], source_images=["p.jpg", "p2.jpg"],
                         answer_trace=[{"stage": "initial", "text": "B"},
                                       {"stage": "self_edit", "text": "C"},
                                       {"stage": "teacher_mark", "text": "长划线"},
                                       {"stage": "correction", "text": "B"}],
                         printed_prefix="a", student_written_suffix="sunny", assembled_word="autumn")
        payload = question_evidence(q, analysis_status="unavailable")
        self.assertEqual(payload["raw"]["teacher_mark"], "incorrect")
        self.assertEqual(payload["bbox"], [.1, .2, .5, .8])
        self.assertEqual(len(payload["answer_trace"]), 4)
        self.assertEqual(payload["source_images"], ["p.jpg", "p2.jpg"])
        self.assertEqual(payload["assembled_word"], "autumn")
        self.assertEqual(payload["analysis_status"], "unavailable")

    def test_experience_pending_until_archive_and_quarantine(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ExperienceStore(Path(tmp) / "e.db")
            store.record_exemplar(
                subject="语文", grade="四年级", category="排序",
                question="塘水清如明镜倒映蓝天白云排序", student_answer="C",
                answer="D", diagnosis="清如明镜承接倒映蓝天白云", steps=["先找总起句"],
                source_task_id="task-pending",
            )
            before = store.build_experience_prompt(subject="语文", grade="四年级",
                                                   query="塘水清如明镜 倒映蓝天白云")
            self.assertNotIn("清如明镜承接倒映蓝天白云", before)
            store.publish_task_experiences("task-pending")
            after = store.build_experience_prompt(subject="语文", grade="四年级",
                                                  query="塘水清如明镜 倒映蓝天白云")
            self.assertIn("清如明镜承接倒映蓝天白云", after)
            self.assertEqual(store.quarantine_task("task-pending", "人工否决"), 1)
            quarantined = store.build_experience_prompt(subject="语文", grade="四年级",
                                                        query="塘水如明镜 倒映蓝天白云")
            self.assertNotIn("清如明镜承接倒映蓝天白云", quarantined)

    def test_no_zero_overlap_exemplar_or_query_only_task_success_credit(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ExperienceStore(Path(tmp) / "e.db")
            store.record_exemplar(
                subject="数学", grade="三年级", category="周长",
                question="长方形周长计算", student_answer="12", answer="14",
                diagnosis="漏加长宽", steps=["先求长宽和"], source_task_id="task-q",
            )
            store.publish_task_experiences("task-q")
            prompt = store.build_experience_prompt(subject="数学", grade="三年级",
                                                    query="今天天气晴朗")
            self.assertNotIn("漏加长宽", prompt)
            self.assertEqual(store.record_quality_feedback("missing-task", True), 0)


if __name__ == "__main__":
    unittest.main()
