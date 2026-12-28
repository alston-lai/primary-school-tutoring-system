import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.db import Database
from src.document import generate_pdf, is_pdf
from src.material import Exercise, MaterialData
from src.pdf_print import _register_font
from src.task_runner import TaskExecutor
from src.tasks import TaskRuntime
from src.webapp import create_app


class PdfDeliveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.db = Database(self.folder / "learning.db")
        self.db.initialize()
        self.runtime = TaskRuntime(self.db)
        self.executor = TaskExecutor(self.db)
        image = self.folder / "homework.jpg"
        image.write_bytes(b"image")
        self.task_id, _ = self.runtime.create_task(
            student_id="S001", grade_profile_id="G4", grade="四年级", subject="数学",
            source_date="12 月 25 日", source_folder=temp.name, source_files=[image],
        )
        self.runtime.transition(self.task_id, "completed")
        self.material = MaterialData(
            title="四年级数学｜周末补习教材", student="哥哥", grade="四年级", subject="数学",
            date_name="12 月 25 日", overview="本周复习面积和周长。", sources=["作业.jpg"],
            wrong_questions=[{
                "question_number": "1", "question_text": "长方形面积是多少？", "correct_answer": "54 平方厘米",
            }],
            exercises={"基础": [Exercise("计算 45×207。", "9315", "基础")]},
        )

    def test_builtin_pdf_embeds_font_and_preserves_print_sections(self):
        try:
            _register_font()
        except (ImportError, ValueError) as exc:
            self.skipTest(str(exc))
        output = self.folder / "周末补习教材_四年级_数学.pdf"
        with patch("src.document.find_pdf_converter", return_value=None):
            generated = generate_pdf(self.material, output)
        self.assertTrue(is_pdf(generated))
        contents = generated.read_bytes()
        self.assertIn(b"/FontFile2", contents)
        self.assertEqual(len(re.findall(rb"/Type\s*/Page\b", contents)), 3)
        self.assertFalse(list(self.folder.glob("*.docx")))
        self.assertFalse(list(self.folder.glob(".premium-*.html")))
        self.assertFalse(list(self.folder.glob(".pdf-work-*")))

    def test_existing_pdf_can_be_downloaded_without_rerunning_models(self):
        pdf_path = self.folder / "周末补习教材_四年级_数学_个性化.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\n" + b"0" * 2048 + b"\n%%EOF")
        original_completion = "2026-12-25T12:00:00+00:00"
        with self.db.transaction() as connection:
            connection.execute(
                "UPDATE task_records SET completed_at = ?, pdf_path = ? WHERE task_id = ?",
                (original_completion, str(pdf_path), self.task_id),
            )
        with (
            patch("src.webapp.TaskExecutor", return_value=self.executor),
            patch("src.webapp.HOMEWORK_WORKSPACE_ROOT", self.folder),
            patch.object(self.executor.gateway, "recognize_image") as recognize,
        ):
            client = create_app(self.db).test_client()
            task = client.get("/api/tasks").get_json()["data"][0]
            self.assertEqual(task["pdf_name"], pdf_path.name)
            self.assertNotIn("can_export_pdf", task)
            response = client.get(f"/api/tasks/{self.task_id}/pdf")
            try:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "application/pdf")
                self.assertTrue(response.data.startswith(b"%PDF-"))
            finally:
                response.close()
            self.assertEqual(client.post(f"/api/tasks/{self.task_id}/pdf").status_code, 405)
            recognize.assert_not_called()
            stored = self.runtime.get_task(self.task_id)
            self.assertEqual(stored["status"], "completed")
            self.assertEqual(stored["completed_at"], original_completion)

    def test_pdf_failure_marks_task_failed_without_docx_artifact(self):
        image = self.folder / "语文.jpg"
        image.write_bytes(b"language image")
        task_id, _ = self.runtime.create_task(
            student_id="S001", grade_profile_id="G4", grade="四年级", subject="语文",
            source_date="12 月 26 日", source_folder=str(self.folder), source_files=[image],
        )
        with (
            patch.object(self.executor.gateway, "recognize_image", return_value={"parsed": {"questions": []}}),
            patch("src.task_runner.generate_pdf", side_effect=ValueError("PDF 转换器不可用")),
        ):
            self.executor._run(task_id)
        task = self.runtime.get_task(task_id)
        self.assertEqual((task["status"], task["error_step"]), ("failed", "pdf"))
        self.assertFalse(list(self.folder.glob("*.docx")))
        self.assertFalse(list(self.folder.glob("*.pdf")))
        self.assertFalse(list(self.folder.glob(".pdf-work-*")))

    def test_pdf_failure_leaves_no_docx_in_output_folder(self):
        output = self.folder / "weekly.pdf"
        with patch("src.document.convert_docx_to_pdf", return_value={
            "success": False, "pdf": None, "reason": "转换器无法打开文档",
        }):
            with self.assertRaises(ValueError):
                generate_pdf(self.material, output)
        self.assertFalse(output.exists())
        self.assertFalse(list(self.folder.glob("*.docx")))
        self.assertFalse(list(self.folder.glob(".pdf-work-*")))


if __name__ == "__main__":
    unittest.main()
