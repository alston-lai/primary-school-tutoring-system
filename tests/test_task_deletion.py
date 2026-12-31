from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from src.db import Database
from src.review import ReviewRuntime
from src.task_runner import TaskExecutor
from src.tasks import TaskRuntime
from src.webapp import create_app


class TaskDeletionTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.image = self.folder / "作业.jpg"
        self.image.write_bytes(b"original photo")
        self.db = Database(self.folder / "learning.db")
        self.db.initialize()
        self.runtime = TaskRuntime(self.db)
        self.executor = TaskExecutor(self.db)
        with patch("src.webapp.TaskExecutor", return_value=self.executor):
            self.client = create_app(self.db).test_client()

    def register(self, date="12 月 25 日"):
        return self.runtime.create_task(
            student_id="S001", grade_profile_id="G4", grade="四年级", subject="数学",
            source_date=date, source_folder=str(self.folder), source_files=[self.image],
        )[0]

    def test_removes_history_and_allows_resubmission_without_removing_previous_learning(self):
        task_id = self.register()
        self.runtime.transition(task_id, "completed")
        reviews = ReviewRuntime(self.db)
        review = dict(student_id="S001", grade="四年级", subject="数学", review_type="monthly",
                      period_start="2026-12-01")
        previous = reviews.create_snapshot(**review)
        pdf = self.folder / "周末补习教材_四年级_数学_个性化.pdf"
        pdf.write_bytes(b"published")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO question_records(question_record_id, task_id, student_id, subject, "
                "answer_status, evidence_status) VALUES ('question-1', ?, 'S001', '数学', 'correct', 'clear')",
                (task_id,),
            )

        response = self.client.delete(f"/api/tasks/{task_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/tasks").get_json()["data"], [])
        self.assertEqual(self.client.get(f"/api/tasks/{task_id}").status_code, 404)
        self.assertEqual(self.client.post(f"/api/tasks/{task_id}/retry").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/tasks/{task_id}").status_code, 404)
        self.assertEqual(reviews.get_review_snapshot(previous["review_task_id"])["source_task_count"], 1)
        self.assertEqual(reviews.create_snapshot(**review, period_end="2099-01-01")["source_task_count"], 0)
        with self.db.transaction() as conn:
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM question_records WHERE question_record_id = 'question-1'",
            ).fetchone())
        self.assertEqual(self.image.read_bytes(), b"original photo")
        self.assertEqual(pdf.read_bytes(), b"published")
        replacement = self.register()
        self.assertNotEqual(replacement, task_id)
        self.assertEqual(self.register(), replacement)

    def test_stops_running_subprocess_and_skips_deleted_queued_task(self):
        first = self.register()
        second = self.register("12 月 26 日")
        started = threading.Event()
        processes = []
        start_process = subprocess.Popen

        def launch(*args, **kwargs):
            process = start_process(*args, **kwargs)
            processes.append(process)
            started.set()
            return process

        def recognize(*_):
            self.executor.gateway.cancellation.run(
                [sys.executable, "-c", "import time; time.sleep(8)"], timeout=10,
            )
            self.fail("模型子进程在任务删除后不应正常返回")

        with (
            patch.object(self.executor.gateway, "recognize_image", side_effect=recognize) as call,
            patch("src.task_cancellation.subprocess.Popen", side_effect=launch),
        ):
            try:
                self.assertTrue(self.executor.submit(first))
                self.assertTrue(started.wait(3))
                self.assertTrue(self.executor.submit(second))
                self.assertEqual(self.client.delete(f"/api/tasks/{second}").status_code, 200)
                self.assertEqual(self.client.delete(f"/api/tasks/{first}").status_code, 200)
            finally:
                self.executor.queue.join()
        self.assertEqual(call.call_count, 1)
        self.assertLess(processes[0].returncode, 0)
        self.assertFalse(list(self.folder.glob("*.docx")))
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT status, deleted_at FROM task_records").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["status"] == "cancelled" and row["deleted_at"] for row in rows))

    def test_deleted_task_cannot_replace_a_previously_published_document(self):
        task_id, _ = self.runtime.create_task(
            student_id="S001", grade_profile_id="G4", grade="四年级", subject="语文",
            source_date="12 月 25 日", source_folder=str(self.folder), source_files=[self.image],
        )
        output = self.folder / "周末补习教材_四年级_语文.docx"
        output.write_bytes(b"published")
        writing = threading.Event()
        resume = threading.Event()

        def generate(_material, path, *, publish=None, cancellation=None):
            staged = path.with_suffix(".tmp")
            staged.write_bytes(b"new draft")
            writing.set()
            resume.wait(3)
            try:
                if publish is None:
                    staged.replace(path)
                else:
                    publish(staged, path)
            finally:
                staged.unlink(missing_ok=True)
            return path

        with (
            patch.object(self.executor.gateway, "recognize_image", return_value={"parsed": {"questions": []}}),
            patch("src.task_runner.generate_docx", side_effect=generate),
        ):
            try:
                self.assertTrue(self.executor.submit(task_id))
                self.assertTrue(writing.wait(3))
                self.assertEqual(self.client.delete(f"/api/tasks/{task_id}").status_code, 200)
            finally:
                resume.set()
                self.executor.queue.join()
        self.assertEqual(output.read_bytes(), b"published")
        self.assertFalse(list(self.folder.glob("*.pdf")))
