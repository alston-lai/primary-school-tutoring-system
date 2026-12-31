import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.db import Database
from src.document import generate_pdf
from src.material import Exercise, MaterialData
from src.review import ReviewRuntime
from src.tasks import TaskRuntime
from src.webapp import create_app
from src.backup import create_backup, restore_backup


class M4M5Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "learning.db")
        self.db.initialize()

    def tearDown(self):
        self.temp.cleanup()

    def test_generate_pdf_with_page_breaks(self):
        def fake_convert(docx_path, output_dir, **kwargs):
            pdf = Path(output_dir) / (Path(docx_path).stem + ".pdf")
            pdf.write_bytes(b"%PDF-1.4\n" + b"0" * 2048 + b"\n%%EOF")
            return {"success": True, "pdf": pdf, "reason": None}

        material = MaterialData(
            title="四年级数学周末教材",
            student="哥哥",
            grade="四年级",
            subject="数学",
            date_name="12 月 25 日",
            overview="本周重点复习单位换算。",
            weak_points=["单位换算"],
            wrong_questions=[{
                "question_number": "17",
                "question_text": "42×15",
                "student_answer_raw": "670",
                "error_reason": "乘法计算错误",
                "solution": "先计算面积，再计算数量",
                "correct_answer": "630；5670",
            }],
            examples=[],
            exercises={
                "基础": [Exercise("2米等于多少分米？", "20分米", "基础")],
                "巩固": [Exercise("500平方分米等于多少平方米？", "5平方米", "巩固")],
                "挑战": [Exercise("边长为多少时面积最小且周长28？", "1米×13米；13平方米", "挑战")],
            },
        )
        output = Path(self.temp.name) / "weekly.pdf"
        with patch("src.document.convert_docx_to_pdf", side_effect=fake_convert):
            generated = generate_pdf(material, output)
        self.assertTrue(generated.is_file())
        self.assertEqual(generated.suffix, ".pdf")
        self.assertGreater(generated.stat().st_size, 500)
        self.assertFalse(list(Path(self.temp.name).glob("*.docx")))

    def test_midterm_snapshot_is_fixed_and_imutable(self):
        image = Path(self.temp.name) / "homework.jpg"
        image.write_bytes(b"homework")
        runtime = TaskRuntime(self.db)
        task_id, _ = runtime.create_task(
            student_id="S001",
            grade_profile_id="1",
            subject="数学",
            source_date="12 月 25 日",
            source_folder=str(Path(self.temp.name)),
            source_files=[image],
            grade="四年级",
        )
        runtime.transition(task_id, "completed")
        review = ReviewRuntime(self.db)
        first = review.create_snapshot(
            student_id="S001",
            grade="四年级",
            subject="数学",
            review_type="midterm",
            period_start="2026-09-01",
        )
        second = review.create_snapshot(
            student_id="S001",
            grade="四年级",
            subject="数学",
            review_type="midterm",
            period_start="2026-09-01",
        )
        self.assertEqual(first["review_task_id"], second["review_task_id"])
        self.assertGreaterEqual(first["source_task_count"], 1)

    def test_flask_status_and_task_endpoints(self):
        app = create_app(self.db)
        app.config["TESTING"] = True
        client = app.test_client()
        status = client.get("/api/system/status")
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.get_json()["success"])
        images = []
        for index in range(4):
            image = Path(self.temp.name) / f"task-image-{index + 1}.jpg"
            image.write_bytes(str(index).encode())
            images.append(image)
        runtime = TaskRuntime(self.db)
        task_id, _ = runtime.create_task(
            student_id="S002",
            grade_profile_id="G3",
            subject="英语",
            source_date="12 月 25 日",
            source_folder=self.temp.name,
            source_files=images,
        )
        progress = client.put(
            f"/api/tasks/{task_id}/image-progress",
            json={"image_current": 1, "image_total": 4},
        )
        self.assertEqual(progress.status_code, 200)
        self.assertEqual(progress.get_json()["data"]["image_current"], 1)
        tasks = client.get("/api/tasks")
        self.assertEqual(tasks.status_code, 200)
        self.assertIsInstance(tasks.get_json()["data"], list)
        task_row = next(
            row for row in tasks.get_json()["data"] if row["task_id"] == task_id
        )
        self.assertEqual(task_row["image_total"], 4)
        self.assertEqual(task_row["image_current"], 1)

    def test_desktop_page_and_static_assets(self):
        app = create_app(self.db)
        app.config["TESTING"] = True
        client = app.test_client()
        page = client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("小学辅导系统", page.get_data(as_text=True))
        css = client.get("/static/style.css")
        self.assertEqual(css.status_code, 200)
        js = client.get("/static/app.js")
        self.assertEqual(js.status_code, 200)

    def test_log_api_returns_structured_entries(self):
        app = create_app(self.db)
        app.config["TESTING"] = True
        client = app.test_client()
        client.get("/api/system/status")
        response = client.get("/api/logs?limit=50")
        self.assertEqual(response.status_code, 200)
        entries = response.get_json()["data"]
        self.assertIsInstance(entries, list)
        self.assertTrue(all(
            {"timestamp", "level", "logger", "message"} <= set(entry)
            for entry in entries
        ))
        self.assertFalse(any(
            "/api/logs" in entry["message"] or "HTTP GET /api/logs" in entry["message"]
            for entry in entries
        ))

    def test_settings_page_api_and_grade_update(self):
        app = create_app(self.db)
        app.config["TESTING"] = True
        client = app.test_client()
        page = client.get("/")
        self.assertIn("哥哥", page.get_data(as_text=True))
        self.assertIn("妹妹", page.get_data(as_text=True))
        self.assertIn("grade-save-status", page.get_data(as_text=True))
        settings = client.get("/api/settings")
        self.assertEqual(settings.status_code, 200)
        data = settings.get_json()["data"]
        self.assertIn("S001", [student["student_id"] for student in data["students"]])
        self.assertIn("qwen35_luxsan", data["models"])
        grade = client.put("/api/settings/grades", json={
            "students": [
                {
                    "student_id": "S001",
                    "academic_year": "2026-2027",
                    "semester": "上学期",
                    "grade": "四年级",
                    "chinese_textbook": "人教版",
                    "math_textbook": "苏教版",
                    "english_textbook": "译林版",
                },
                {
                    "student_id": "S002",
                    "academic_year": "2026-2027",
                    "semester": "上学期",
                    "grade": "三年级",
                    "chinese_textbook": "苏教版",
                    "math_textbook": "译林版",
                    "english_textbook": "人教版",
                },
            ],
        })
        self.assertEqual(grade.status_code, 200)
        settings = client.get("/api/settings")
        profiles = settings.get_json()["data"]["grade_profiles"]
        self.assertTrue(any(
            profile["student_id"] == "S001"
            and profile["grade"] == "四年级"
            for profile in profiles
        ))
        self.assertTrue(any(
            profile["student_id"] == "S002"
            and profile["grade"] == "三年级"
            for profile in profiles
        ))
        settings = client.get("/api/settings")
        textbooks = settings.get_json()["data"]["textbooks"]
        versions = {
            (item["student_id"], item["subject"]): item["edition_name"]
            for item in textbooks
            if item["is_current"]
        }
        self.assertEqual(versions["S001", "语文"], "人教版")
        self.assertEqual(versions["S001", "数学"], "苏教版")
        self.assertEqual(versions["S001", "英语"], "译林版")
        self.assertEqual(versions["S002", "语文"], "苏教版")
        self.assertEqual(versions["S002", "数学"], "译林版")
        self.assertEqual(versions["S002", "英语"], "人教版")

    def test_workspace_default_root_and_directory_listing(self):
        app = create_app(self.db)
        app.config["TESTING"] = True
        client = app.test_client()
        root = client.get("/api/workspace/root")
        self.assertEqual(root.status_code, 200)
        data = root.get_json()["data"]
        self.assertEqual(data["root"], "/Users/alston/Documents/Alston_Docker/小学辅导")
        listing = client.get(
            "/api/workspace/list",
            query_string={"path": data["root"]},
        )
        self.assertEqual(listing.status_code, 200)
        outside = client.get(
            "/api/workspace/list",
            query_string={"path": "/tmp"},
        )
        self.assertEqual(outside.status_code, 400)

    def test_workspace_prepare_locates_existing_directory_without_creating(self):
        workspace = Path(self.temp.name) / "workspace"
        workspace.mkdir()
        app = create_app(self.db)
        app.config["TESTING"] = True
        client = app.test_client()
        with patch("src.webapp.HOMEWORK_WORKSPACE_ROOT", workspace):
            response = client.post(
                "/api/workspace/prepare",
                json={"grade": "三年级", "subject": "数学", "date": "12 月 25 日"},
            )
            self.assertEqual(response.status_code, 200)
            data = response.get_json()["data"]
            self.assertEqual(Path(data["path"]), workspace.resolve())
            self.assertFalse(data["matched"])
            self.assertEqual(Path(data["requested"]), workspace.resolve() / "三年级" / "数学" / "12 月 25 日")
            self.assertFalse((workspace / "三年级").exists())

            subject_dir = workspace / "三年级" / "数学"
            subject_dir.mkdir(parents=True)
            partial = client.post(
                "/api/workspace/prepare",
                json={"grade": "三年级", "subject": "数学", "date": "12 月 25 日"},
            )
            self.assertEqual(partial.status_code, 200)
            partial_data = partial.get_json()["data"]
            self.assertEqual(Path(partial_data["path"]), subject_dir.resolve())
            self.assertFalse(partial_data["matched"])
            self.assertFalse((subject_dir / "12 月 25 日").exists())

            full_dir = subject_dir / "12 月 25 日"
            full_dir.mkdir()
            exact = client.post(
                "/api/workspace/prepare",
                json={"grade": "三年级", "subject": "数学", "date": "12 月 25 日"},
            )
            self.assertEqual(exact.status_code, 200)
            exact_data = exact.get_json()["data"]
            self.assertEqual(Path(exact_data["path"]), full_dir.resolve())
            self.assertTrue(exact_data["matched"])
            no_date = client.post(
                "/api/workspace/prepare",
                json={"grade": "三年级", "subject": "数学"},
            )
            self.assertEqual(no_date.status_code, 200)
            no_date_data = no_date.get_json()["data"]
            self.assertEqual(Path(no_date_data["path"]), subject_dir.resolve())
            self.assertTrue(no_date_data["matched"])
            listing = client.get("/api/workspace/list", query_string={"path": exact_data["path"]})
            self.assertEqual(listing.status_code, 200)
            self.assertEqual(listing.get_json()["data"]["current"], str(full_dir.resolve()))
            invalid = client.post(
                "/api/workspace/prepare",
                json={"grade": "../evil", "subject": "数学", "date": "12 月 25 日"},
            )
            self.assertEqual(invalid.status_code, 400)
            missing = client.post(
                "/api/workspace/prepare",
                json={"grade": "三年级", "subject": "", "date": "12 月 25 日"},
            )
            self.assertEqual(missing.status_code, 400)

    def test_backup_and_restore(self):
        backup_dir = Path(self.temp.name) / "backups"
        result = create_backup(self.db, backup_dir)
        backup_path = result["backup_path"]
        self.assertTrue(Path(backup_path).is_file())
        restored = restore_backup(self.db, backup_path)
        self.assertTrue(Path(restored["restored_database"]).is_file())


if __name__ == "__main__":
    unittest.main()
