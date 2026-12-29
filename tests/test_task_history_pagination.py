from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.db import Database
from src.task_runner import TaskExecutor
from src.tasks import TaskRuntime
from src.webapp import create_app


class TaskHistoryPaginationTest(unittest.TestCase):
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

    def register(self, index):
        task_id, _ = self.runtime.create_task(
            student_id="S001", grade_profile_id="G4", grade="四年级", subject="数学",
            source_date=f"12 月 {index + 1} 日", source_folder=str(self.folder),
            source_files=[self.image],
        )
        return task_id

    def test_paginates_tasks_and_limits_to_hundred_pages(self):
        for index in range(101):
            self.register(index)

        first = self.client.get("/api/tasks?page=1&page_size=10").get_json()
        self.assertTrue(first["success"])
        self.assertEqual(len(first["data"]), 10)
        self.assertEqual(first["pagination"]["page"], 1)
        self.assertEqual(first["pagination"]["total"], 101)
        self.assertEqual(first["pagination"]["total_pages"], 11)
        self.assertFalse(first["pagination"]["has_prev"])
        self.assertTrue(first["pagination"]["has_next"])

        last = self.client.get("/api/tasks?page=11&page_size=10").get_json()
        self.assertEqual(len(last["data"]), 1)
        self.assertFalse(last["pagination"]["has_next"])

        self.assertEqual(self.client.get("/api/tasks?page=0&page_size=10").status_code, 400)
        self.assertEqual(self.client.get("/api/tasks?page=101&page_size=10").status_code, 400)
        self.assertEqual(self.client.get("/api/tasks?page=1&page_size=0").status_code, 400)
        self.assertEqual(self.client.get("/api/tasks?page=1&page_size=101").status_code, 400)

        # Without pagination parameters the endpoint keeps returning the full list.
        legacy = self.client.get("/api/tasks").get_json()
        self.assertIsInstance(legacy["data"], list)
        self.assertEqual(len(legacy["data"]), 101)
        self.assertNotIn("pagination", legacy)

    def test_total_pages_is_capped_at_one_hundred(self):
        for index in range(105):
            self.register(index)

        result = self.client.get("/api/tasks?page=100&page_size=1").get_json()
        self.assertTrue(result["success"])
        self.assertEqual(result["pagination"]["total"], 105)
        self.assertEqual(result["pagination"]["total_pages"], 100)
        self.assertEqual(result["pagination"]["max_pages"], 100)
        self.assertTrue(result["pagination"]["has_prev"])
        self.assertFalse(result["pagination"]["has_next"])
        self.assertEqual(self.client.get("/api/tasks?page=100&page_size=1").status_code, 200)
        self.assertEqual(self.client.get("/api/tasks?page=101&page_size=1").status_code, 400)


if __name__ == "__main__":
    unittest.main()
