import tempfile
import unittest
from pathlib import Path

from src.manual_review_document import load_manual_review_document, load_manual_review_for_task


class ManualReviewDocumentTest(unittest.TestCase):
    def test_log_is_authoritative_and_keeps_subquestion_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "作业.jpg").write_bytes(b"image")
            (root / "人工核查.log").write_text(
                "作业.jpg\n二 填空\n2.在括号里填单位\n（1）宽约20（）\n"
                "卷面答案：cm\n正确答案：cm\n分析：人工确认错误\n",
                encoding="utf-8",
            )

            result = load_manual_review_document(root, subject="数学", grade="四年级")

            self.assertIsNotNone(result)
            item = result["images"][0]["questions"][0]
            self.assertEqual(item["question_id"], "二-2(1)")
            self.assertEqual(item["teacher_mark"], "incorrect")
            self.assertEqual(item["student_answer_raw"], "cm")
            self.assertEqual(item["human_review"]["answer"], "cm")
            self.assertEqual(item["human_review"]["source_label"], "作业.jpg·二、填空：第2题（1）")

    def test_no_document_keeps_normal_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "作业.jpg").write_bytes(b"image")
            self.assertIsNone(load_manual_review_document(root, subject="数学", grade="四年级"))

    def test_authoritative_folder_document_applies_to_each_subject_and_grade(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "作业.jpg").write_bytes(b"image")
            (root / "人工核查.log").write_text(
                "作业.jpg\n二 填空\n2.单位换算\n", encoding="utf-8",
            )
            for grade in ("一年级", "二年级", "三年级", "四年级", "五年级", "六年级"):
                with self.subTest(subject="数学", grade=grade):
                    self.assertIsNotNone(load_manual_review_for_task(
                        root, subject="数学", grade=grade,
                    ))
                for subject in ("语文", "英语"):
                    with self.subTest(subject=subject, grade=grade):
                        self.assertIsNotNone(load_manual_review_for_task(
                            root, subject=subject, grade=grade,
                        ))


if __name__ == "__main__":
    unittest.main()
