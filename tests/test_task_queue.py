import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from src import archiving
from src.db import Database
from src.task_runner import TaskExecutor
from src.tasks import TaskRuntime


class TaskQueueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "小学辅导"
        self.db = Database(Path(self.temp.name) / "learning.db")
        self.db.initialize()
        self.runtime = TaskRuntime(self.db)

    def register(self, date, filename):
        folder = self.root / "四年级" / "语文" / date
        folder.mkdir(parents=True)
        image = folder / filename
        image.write_bytes(f"image-{filename}".encode())
        task_id, _ = self.runtime.create_task(
            student_id="S001",
            grade_profile_id="G4",
            grade="四年级",
            subject="语文",
            source_date=date,
            source_folder=str(folder),
            source_files=[image],
        )
        return task_id, folder

    def test_next_task_waits_until_previous_task_archive_finishes(self):
        first, first_folder = self.register("12 月 25 日", "a.jpg")
        second, second_folder = self.register("12 月 26 日", "b.jpg")
        first_started = threading.Event()
        allow_first_finish = threading.Event()
        archive_started = threading.Event()
        release_archive = threading.Event()
        second_started = threading.Event()

        def recognize(image, *_args, **_kwargs):
            name = Path(image).name
            if name == "a.jpg":
                first_started.set()
                allow_first_finish.wait(5)
            elif name == "b.jpg":
                second_started.set()
            return {"parsed": {"questions": []}}

        def fake_generate_pdf(material, output_path, *, publish=None, cancellation=None):
            output = Path(output_path)
            output.write_bytes(b"%PDF-1.4\n" + b"0" * 2048 + b"\n%%EOF")
            return output

        real_archive = archiving.archive_task_source

        def blocking_archive(runtime, task_id, *, workspace_root=None):
            if task_id == first:
                archive_started.set()
                release_archive.wait(5)
            return real_archive(runtime, task_id, workspace_root=workspace_root)

        executor = TaskExecutor(self.db, workspace_root=self.root)
        with (
            patch.object(executor.gateway, "recognize_image", side_effect=recognize),
            patch("src.task_runner.generate_pdf", side_effect=fake_generate_pdf),
            patch("src.task_runner.archive_task_source", side_effect=blocking_archive),
        ):
            self.assertTrue(executor.submit(first))
            self.assertTrue(first_started.wait(5))
            self.assertTrue(executor.submit(second))

            queued = self.runtime.get_task(second)
            self.assertEqual(queued["status"], "pending")
            self.assertEqual(queued["processing_status"], "pending")
            self.assertIsNone(queued["started_at"])
            self.assertEqual(queued["archive_status"], "archive_pending")

            allow_first_finish.set()
            self.assertTrue(archive_started.wait(5))
            self.assertFalse(second_started.is_set())
            self.assertEqual(self.runtime.get_task(second)["status"], "pending")
            self.assertEqual(executor.active_task_id, first)
            self.assertEqual(executor.waiting_tasks, [second])

            release_archive.set()
            executor.queue.join()

        self.assertTrue(second_started.is_set())
        first_task = self.runtime.get_task(first)
        second_task = self.runtime.get_task(second)
        self.assertEqual(first_task["status"], "completed")
        self.assertEqual(first_task["archive_status"], "archive_completed")
        self.assertEqual(second_task["status"], "completed")
        self.assertEqual(second_task["archive_status"], "archive_completed")
        self.assertIsNotNone(second_task["started_at"])
        self.assertFalse(first_folder.exists())
        self.assertFalse(second_folder.exists())
        self.assertTrue((self.root / "已完成" / "四年级" / "语文" / "12 月 25 日").is_dir())
        self.assertTrue((self.root / "已完成" / "四年级" / "语文" / "12 月 26 日").is_dir())

    def test_failed_archive_does_not_block_queued_task(self):
        first, _ = self.register("12 月 25 日", "a.jpg")
        second, _ = self.register("12 月 26 日", "b.jpg")

        def recognize(*_args, **_kwargs):
            return {"parsed": {"questions": []}}

        def fake_generate_pdf(material, output_path, *, publish=None, cancellation=None):
            output = Path(output_path)
            output.write_bytes(b"%PDF-1.4\n" + b"0" * 2048 + b"\n%%EOF")
            return output

        real_archive = archiving.archive_task_source

        def failing_first_archive(runtime, task_id, *, workspace_root=None):
            if task_id == first:
                runtime.set_archive_status(task_id, "archive_failed", "target is not writable")
                return {"status": "archive_failed", "error": "target is not writable"}
            return real_archive(runtime, task_id, workspace_root=workspace_root)

        executor = TaskExecutor(self.db, workspace_root=self.root)
        with (
            patch.object(executor.gateway, "recognize_image", side_effect=recognize),
            patch("src.task_runner.generate_pdf", side_effect=fake_generate_pdf),
            patch("src.task_runner.archive_task_source", side_effect=failing_first_archive),
        ):
            self.assertTrue(executor.submit(first))
            self.assertTrue(executor.submit(second))
            executor.queue.join()

        first_task = self.runtime.get_task(first)
        second_task = self.runtime.get_task(second)
        self.assertEqual(first_task["status"], "completed")
        self.assertEqual(first_task["archive_status"], "archive_failed")
        self.assertEqual(second_task["status"], "completed")
        self.assertEqual(second_task["archive_status"], "archive_completed")


if __name__ == "__main__":
    unittest.main()
