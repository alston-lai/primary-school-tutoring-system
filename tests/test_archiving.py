import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.archiving import archive_task_source
from src.db import Database
from src.task_runner import TaskExecutor
from src.tasks import TaskRuntime
from src.webapp import create_app


class ArchivingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "小学辅导"
        self.source = self.root / "四年级" / "数学" / "12 月 25 日"
        self.source.mkdir(parents=True)
        self.image = self.source / "作业.jpg"
        self.image.write_bytes(b"original photo")
        self.db = Database(Path(self.temp.name) / "learning.db")
        self.db.initialize()
        self.runtime = TaskRuntime(self.db)

    def create_completed_task(self, *, subject="数学", pdf_name="周末补习教材_四年级_数学.pdf"):
        task_id, _ = self.runtime.create_task(
            student_id="S001",
            grade_profile_id="G4",
            grade="四年级",
            subject=subject,
            source_date="12 月 25 日",
            source_folder=str(self.source),
            source_files=[self.image],
        )
        pdf = self.source / pdf_name
        pdf.write_bytes(b"%PDF-1.4\n" + b"0" * 2048 + b"\n%%EOF")
        self.runtime.transition(task_id, "completed", pdf_path=pdf)
        return task_id, pdf

    def test_archives_source_folder_and_updates_task_paths(self):
        task_id, pdf = self.create_completed_task()
        result = archive_task_source(self.runtime, task_id, workspace_root=self.root)
        destination = self.root / "已完成" / "四年级" / "数学" / "12 月 25 日"
        self.assertEqual(result["status"], "archive_completed")
        self.assertFalse(self.source.exists())
        self.assertTrue((destination / self.image.name).is_file())
        self.assertTrue((destination / pdf.name).is_file())
        task = self.runtime.get_task(task_id)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["archive_status"], "archive_completed")
        self.assertIsNone(task["archive_error"])
        self.assertEqual(task["source_folder"], str(destination))
        self.assertEqual(task["pdf_path"], str(destination / pdf.name))

    def test_archive_keeps_source_date_folder_name(self):
        dated_source = self.root / "四年级" / "英语" / "1 月 1 日"
        dated_source.mkdir(parents=True)
        image = dated_source / "作业.jpg"
        image.write_bytes(b"original photo")
        task_id, _ = self.runtime.create_task(
            student_id="S001",
            grade_profile_id="G4",
            grade="四年级",
            subject="英语",
            source_date="12 月 25 日",
            source_folder=str(dated_source),
            source_files=[image],
        )
        pdf = dated_source / "周末补习教材_四年级_英语.pdf"
        pdf.write_bytes(b"%PDF-1.4\n" + b"0" * 2048 + b"\n%%EOF")
        self.runtime.transition(task_id, "completed", pdf_path=pdf)
        result = archive_task_source(self.runtime, task_id, workspace_root=self.root)
        destination = self.root / "已完成" / "四年级" / "英语" / "1 月 1 日"
        self.assertEqual(result["status"], "archive_completed")
        self.assertFalse(dated_source.exists())
        self.assertFalse((self.root / "已完成" / "四年级" / "英语" / "12 月 25 日").exists())
        self.assertTrue((destination / image.name).is_file())
        self.assertTrue((destination / pdf.name).is_file())
        task = self.runtime.get_task(task_id)
        self.assertEqual(task["source_folder"], str(destination))
        self.assertEqual(task["pdf_path"], str(destination / pdf.name))

    def test_existing_destination_uses_batch_suffix_without_overwrite(self):
        existing = self.root / "已完成" / "四年级" / "数学" / "12 月 25 日"
        existing.mkdir(parents=True)
        (existing / "旧资料.txt").write_text("keep", encoding="utf-8")
        task_id, pdf = self.create_completed_task()
        result = archive_task_source(self.runtime, task_id, workspace_root=self.root)
        destination = self.root / "已完成" / "四年级" / "数学" / "12 月 25 日_2"
        self.assertEqual(result["status"], "archive_completed")
        self.assertEqual((existing / "旧资料.txt").read_text(encoding="utf-8"), "keep")
        self.assertTrue((destination / self.image.name).is_file())
        self.assertTrue((destination / pdf.name).is_file())
        task = self.runtime.get_task(task_id)
        self.assertEqual(task["source_folder"], str(destination))
        self.assertEqual(task["pdf_path"], str(destination / pdf.name))

    def test_archive_failure_keeps_completed_status(self):
        task_id, _ = self.create_completed_task()
        with patch(
            "src.archiving.Workspace.archive_folder",
            side_effect=PermissionError("target is not writable"),
        ):
            result = archive_task_source(self.runtime, task_id, workspace_root=self.root)
        self.assertEqual(result["status"], "archive_failed")
        self.assertTrue(self.source.exists())
        task = self.runtime.get_task(task_id)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["processing_status"], "completed")
        self.assertEqual(task["archive_status"], "archive_failed")
        self.assertIn("target is not writable", task["archive_error"])

    def test_source_outside_workspace_is_skipped(self):
        task_id, _ = self.create_completed_task()
        with tempfile.TemporaryDirectory() as other:
            result = archive_task_source(self.runtime, task_id, workspace_root=Path(other))
        self.assertEqual(result["status"], "archive_skipped")
        self.assertTrue(self.source.exists())
        task = self.runtime.get_task(task_id)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["archive_status"], "archive_skipped")

    def test_executor_archives_automatically_after_completion(self):
        task_id, _ = self.runtime.create_task(
            student_id="S001",
            grade_profile_id="G4",
            grade="四年级",
            subject="语文",
            source_date="12 月 25 日",
            source_folder=str(self.source),
            source_files=[self.image],
        )

        def fake_generate_pdf(material, output_path, *, publish=None, cancellation=None):
            output = Path(output_path)
            output.write_bytes(b"%PDF-1.4\n" + b"0" * 2048 + b"\n%%EOF")
            return output

        executor = TaskExecutor(self.db, workspace_root=self.root)
        with (
            patch.object(executor.gateway, "recognize_image", return_value={"parsed": {"questions": []}}),
            patch("src.task_runner.generate_pdf", side_effect=fake_generate_pdf),
        ):
            executor._run(task_id)
        task = self.runtime.get_task(task_id)
        destination = self.root / "已完成" / "四年级" / "语文" / "12 月 25 日"
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["archive_status"], "archive_completed")
        self.assertFalse(self.source.exists())
        self.assertTrue((destination / self.image.name).is_file())
        self.assertTrue((destination / task["pdf_path"].split("/")[-1]).is_file())
        self.assertEqual(task["source_folder"], str(destination))

    def test_manual_archive_endpoint_for_pending_completed_task(self):
        task_id, pdf = self.create_completed_task()
        executor = TaskExecutor(self.db, workspace_root=self.root)
        with (
            patch("src.webapp.TaskExecutor", return_value=executor),
            patch("src.webapp.HOMEWORK_WORKSPACE_ROOT", self.root),
        ):
            client = create_app(self.db).test_client()
            response = client.post(f"/api/tasks/{task_id}/archive")
            payload = response.get_json()
            self.assertEqual(response.status_code, 200)
            self.assertTrue(payload["success"])
            self.assertEqual(payload["data"]["status"], "archive_completed")
            task = self.runtime.get_task(task_id)
            self.assertEqual(task["archive_status"], "archive_completed")
            self.assertEqual(
                task["source_folder"],
                str(self.root / "已完成" / "四年级" / "数学" / "12 月 25 日"),
            )
            self.assertEqual(
                task["pdf_path"],
                str(self.root / "已完成" / "四年级" / "数学" / "12 月 25 日" / pdf.name),
            )


if __name__ == "__main__":
    unittest.main()
