import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from src.db import Database
from src.tasks import TaskRuntime, calculate_manifest_hash
from src.workspace import Workspace, WorkspaceError


class FoundationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "learning.db")
        self.db.initialize()

    def tearDown(self):
        self.temp.cleanup()

    def test_database_initializes_students(self):
        connection = self.db.connect()
        try:
            rows = connection.execute(
                "SELECT display_name FROM students ORDER BY student_id"
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual([row["display_name"] for row in rows], ["哥哥", "妹妹"])

    def test_duplicate_task_is_idempotent(self):
        root = Path(self.temp.name)
        image = root / "homework.jpg"
        image.write_bytes(b"same-image")
        runtime = TaskRuntime(self.db)
        first = runtime.create_task(
            student_id="S001",
            grade_profile_id="1",
            subject="数学",
            source_date="12 月 25 日",
            source_folder=str(root),
            source_files=[image],
        )
        second = runtime.create_task(
            student_id="S001",
            grade_profile_id="1",
            subject="数学",
            source_date="12 月 25 日",
            source_folder=str(root),
            source_files=[image],
        )
        self.assertEqual(first[0], second[0])
        self.assertTrue(first[1])
        self.assertFalse(second[1])

    def test_workspace_rejects_empty_folder(self):
        root = Path(self.temp.name)
        folder = root / "empty"
        folder.mkdir()
        with self.assertRaises(WorkspaceError):
            Workspace(root).scan_source_folder(folder)

    def test_archive_status_does_not_change_core_status(self):
        root = Path(self.temp.name)
        image = root / "homework.jpg"
        image.write_bytes(b"image")
        runtime = TaskRuntime(self.db)
        task_id, _ = runtime.create_task(
            student_id="S001",
            grade_profile_id="1",
            subject="数学",
            source_date="12 月 25 日",
            source_folder=str(root),
            source_files=[image],
        )
        runtime.transition(task_id, "completed")
        runtime.set_archive_status(task_id, "archive_failed", "target is not writable")
        task = runtime.get_task(task_id)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["archive_status"], "archive_failed")

    def test_image_progress_and_completion(self):
        root = Path(self.temp.name)
        images = []
        for index in range(4):
            image = root / f"homework-{index + 1}.jpg"
            image.write_bytes(f"image-{index + 1}".encode())
            images.append(image)
        runtime = TaskRuntime(self.db)
        task_id, _ = runtime.create_task(
            student_id="S002",
            grade_profile_id="G3",
            subject="英语",
            source_date="12 月 25 日",
            source_folder=str(root),
            source_files=images,
        )
        task = runtime.get_task(task_id)
        self.assertEqual(task["image_total"], 4)

    def test_image_progress_does_not_complete_task(self):
        root = Path(self.temp.name)
        image = root / "homework.jpg"
        image.write_bytes(b"homework")
        runtime = TaskRuntime(self.db)
        task_id, _ = runtime.create_task(
            student_id="S002",
            grade_profile_id="G3",
            subject="数学",
            source_date="12 月 25 日",
            source_folder=str(root),
            source_files=[image],
        )
        runtime.set_image_progress(task_id, 1, 1)
        task = runtime.get_task(task_id)
        self.assertEqual(task["status"], "pending")
        self.assertIsNone(task["completed_at"])
        runtime.set_image_progress(task_id, 1, 4)
        task = runtime.get_task(task_id)
        self.assertEqual(task["image_current"], 1)
        runtime.set_image_progress(task_id, 4, 4)
        task = runtime.get_task(task_id)
        self.assertEqual(task["image_current"], 4)
        self.assertEqual(task["image_total"], 4)

    def test_executor_starts_and_moves_task_out_of_pending(self):
        from src.task_runner import TaskExecutor

        root = Path(self.temp.name)
        image = root / "homework.jpg"
        image.write_bytes(b"homework")
        runtime = TaskRuntime(self.db)
        task_id, _ = runtime.create_task(
            student_id="S002",
            grade_profile_id="G3",
            subject="数学",
            source_date="12 月 25 日",
            source_folder=str(root),
            source_files=[image],
            grade="三年级",
        )
        executor = TaskExecutor(self.db)
        with (
            patch.object(
                executor.gateway, "recognize_image",
                return_value={"parsed": {"questions": [{
                    "question_id": "1", "question_text": "66÷3", "student_answer_raw": "22",
                }]}},
            ),
            patch.object(executor.gateway, "generate_json", return_value={"cases": []}),
        ):
            executor.submit(task_id)
            executor.queue.join()
        self.assertIn(
            runtime.get_task(task_id)["status"],
            {"completed", "failed"},
        )

    def test_executor_submit_is_not_duplicate_in_queue(self):
        from src.task_runner import TaskExecutor

        root = Path(self.temp.name)
        image = root / "homework.jpg"
        image.write_bytes(b"homework")
        runtime = TaskRuntime(self.db)
        task_id, _ = runtime.create_task(
            student_id="S002",
            grade_profile_id="G3",
            subject="数学",
            source_date="12 月 25 日",
            source_folder=str(root),
            source_files=[image],
            grade="三年级",
        )
        executor = TaskExecutor(self.db)
        from threading import Event

        release = Event()
        with patch.object(executor, "_run", side_effect=lambda _: release.wait(2)):
            try:
                first = executor.submit(task_id)
                second = executor.submit(task_id)
            finally:
                release.set()
                executor.queue.join()
        self.assertTrue(first)
        self.assertFalse(second)

    def test_processing_task_can_be_recovered_by_executor(self):
        from src.task_runner import TaskExecutor

        root = Path(self.temp.name)
        image = root / "homework.jpg"
        image.write_bytes(b"homework")
        runtime = TaskRuntime(self.db)
        task_id, _ = runtime.create_task(
            student_id="S002",
            grade_profile_id="G3",
            subject="数学",
            source_date="12 月 25 日",
            source_folder=str(root),
            source_files=[image],
            grade="三年级",
        )
        runtime.transition(task_id, "processing", "模拟服务重启前的处理中状态")
        executor = TaskExecutor(self.db)
        with patch.object(executor.gateway, "recognize_image", return_value={"parsed": None}):
            started = executor.submit(task_id)
            executor.queue.join()
        self.assertTrue(started)


if __name__ == "__main__":
    unittest.main()
