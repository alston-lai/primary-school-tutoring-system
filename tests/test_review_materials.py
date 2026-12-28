import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import premium_html
from src.db import Database
from src.review import ReviewRuntime
from src.review_material import build_review_material, generate_review_material
from src.tasks import TaskRuntime
from src.webapp import create_app


class ReviewMaterialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root / "作业"
        self.folder.mkdir()
        self.db = Database(self.root / "learning.db")
        self.db.initialize()
        self.runtime = TaskRuntime(self.db)
        self._seed_profile()
        self.images = []
        for index, date in enumerate(("9 月 15 日", "10 月 20 日", "12 月 1 日"), 1):
            image = self.folder / f"作业{index}.jpg"
            image.write_bytes(f"image-{index}".encode())
            self.images.append((image, date))
        self.tasks = []
        for index, (image, date) in enumerate(self.images, 1):
            task_id, _ = self.runtime.create_task(
                student_id="S001",
                grade_profile_id="1",
                grade="四年级",
                subject="数学",
                source_date=date,
                source_folder=str(self.folder),
                source_files=[image],
            )
            self.runtime.transition(task_id, "completed")
            completed_at = {
                1: "2026-09-15T10:00:00+00:00",
                2: "2026-10-20T10:00:00+00:00",
                3: "2026-12-01T10:00:00+00:00",
            }[index]
            with self.db.transaction() as connection:
                connection.execute(
                    "UPDATE task_records SET completed_at = ? WHERE task_id = ?",
                    (completed_at, task_id),
                )
            self.tasks.append(task_id)
        self._seed_learning_data()

    def _seed_profile(self):
        with self.db.transaction() as connection:
            connection.execute(
                """
                INSERT INTO student_grade_profiles(
                    grade_profile_id, student_id, academic_year, semester, grade, is_current
                ) VALUES (1, 'S001', '2026-2027', '上学期', '四年级', 1)
                """
            )
            connection.execute(
                """
                INSERT INTO textbook_versions(
                    textbook_version_id, publisher, edition_name, grade, semester,
                    subject, textbook_name
                ) VALUES ('math-sujiao-4a', '凤凰教育出版社', '苏教版', '四年级', '上学期', '数学', '数学四年级上册')
                """
            )
            connection.execute(
                """
                INSERT INTO student_subject_textbooks(
                    student_id, academic_year, semester, grade_profile_id, subject,
                    textbook_version_id, is_current
                ) VALUES ('S001', '2026-2027', '上学期', 1, '数学', 'math-sujiao-4a', 1)
                """
            )

    def _add_kp(self, kp_id, name):
        with self.db.transaction() as connection:
            connection.execute(
                "INSERT INTO knowledge_points(knowledge_point_id, subject, grade, name) "
                "VALUES (?, '数学', '四年级', ?)",
                (kp_id, name),
            )

    def _add_question(self, qid, task_id, number, text, status, kp_id=None, *,
                      student_answer="", correct_answer="", evidence="clear",
                      uncertainty_reason=None, steps=None, correction=None):
        with self.db.transaction() as connection:
            connection.execute(
                """
                INSERT INTO question_records(
                    question_record_id, task_id, student_id, grade, subject,
                    question_number, question_text, student_answer_raw,
                    teacher_correction_raw, teacher_correction_status,
                    correct_answer, answer_status, evidence_status,
                    correction_status, calculation_steps, uncertainty_reason,
                    source_image
                ) VALUES (?, ?, 'S001', '四年级', '数学', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '作业.jpg')
                """,
                (
                    qid,
                    task_id,
                    number,
                    text,
                    student_answer,
                    correction,
                    "clear" if correction else "none",
                    correct_answer,
                    status,
                    evidence,
                    "corrected" if correction else "not_corrected",
                    json.dumps(steps or [], ensure_ascii=False),
                    uncertainty_reason,
                ),
            )
            if kp_id:
                connection.execute(
                    "INSERT INTO question_knowledge_points(question_record_id, knowledge_point_id, confidence, source, is_primary) "
                    "VALUES (?, ?, 0.9, 'python_or_human', 1)",
                    (qid, kp_id),
                )

    def _seed_learning_data(self):
        self._add_kp("math-fraction", "分数加减法")
        self._add_kp("math-multiply", "多位数乘法")
        self._add_kp("math-angle", "角度计算")
        self._add_kp("math-chart", "统计图")
        self._add_question("q1", self.tasks[0], "1", "计算 1/4 + 2/4", "correct", "math-fraction",
                           student_answer="3/4", correct_answer="3/4")
        self._add_question("q2", self.tasks[0], "2", "计算 207×45", "incorrect", "math-multiply",
                           student_answer="8295", correct_answer="9315",
                           correction="竖式第二个部分积漏位",
                           steps=["207×5=1035", "207×40=8280", "1035+8280=9315"])
        self._add_question("q3", self.tasks[0], "3", "量出图中角的度数", "uncertain", "math-angle",
                           evidence="partial", uncertainty_reason="量角器刻度不清晰，需核对原卷")
        self._add_question("q4", self.tasks[0], "4", "补全条形统计图", "unanswered", None,
                           evidence="blurred", uncertainty_reason="图示被遮挡")
        self._add_question("q5", self.tasks[1], "1", "计算 3/8 + 1/8", "correct", "math-fraction",
                           student_answer="4/8", correct_answer="4/8")
        self._add_question("q6", self.tasks[1], "2", "计算 125×24", "incorrect", "math-multiply",
                           student_answer="2500", correct_answer="3000",
                           steps=["125×20=2500", "125×4=500", "2500+500=3000"])
        self._add_question("q7", self.tasks[1], "3", "根据统计图回答问题", "correct", "math-chart",
                           student_answer="12 人", correct_answer="12 人")
        self._add_question("q8", self.tasks[2], "1", "计算 138×16", "correct", "math-multiply",
                           student_answer="2208", correct_answer="2208")
        self._add_question("q9", self.tasks[2], "2", "求三角形中未知角的度数", "incorrect", "math-angle",
                           student_answer="65°", correct_answer="55°",
                           steps=["三角形内角和 180°", "180−65−60=55°"])

    def _fake_pdf(self, material, output_path, **kwargs):
        pdf = Path(output_path)
        pdf.write_bytes(b"%PDF-1.4\n" + b"0" * 2048 + b"\n%%EOF")
        return pdf

    def test_snapshot_cutoff_and_knowledge_point_statistics(self):
        review = ReviewRuntime(self.db)
        snapshot = review.create_snapshot(
            student_id="S001",
            grade="四年级",
            subject="数学",
            review_type="midterm",
            period_start="2026-09-01",
            period_end="2026-10-31T23:59:59+00:00",
        )
        self.assertEqual(snapshot["source_task_count"], 2)
        self.assertEqual(snapshot["source_question_count"], 7)
        stats = {item["knowledge_point_id"]: item for item in snapshot["knowledge_points"]}
        self.assertEqual(stats["math-fraction"]["severity"], "mastered")
        self.assertEqual(stats["math-fraction"]["mastered_count"], 2)
        self.assertEqual(stats["math-multiply"]["independent_error_count"], 2)
        self.assertEqual(stats["math-multiply"]["severity"], "repeated_weak")
        self.assertEqual(stats["math-angle"]["severity"], "needs_verification")

        final = review.create_snapshot(
            student_id="S001",
            grade="四年级",
            subject="数学",
            review_type="final",
            period_start="2026-09-01",
            period_end="2026-12-02T00:00:00+00:00",
        )
        self.assertEqual(final["source_task_count"], 3)
        self.assertEqual(final["source_question_count"], 9)
        material = build_review_material(self.db, final["review_task_id"])
        premium = material.premium
        extra_tables = premium["overview"]["extra_tables"]
        self.assertTrue(any(table["title"] == "期中后新增薄弱点" for table in extra_tables))
        new_weak_table = next(table for table in extra_tables if table["title"] == "期中后新增薄弱点")
        self.assertEqual(new_weak_table["rows"][0][0], "角度计算")
        self.assertEqual(len(premium["errors"]), 3)
        self.assertTrue(any("量角器刻度不清晰" in item for item in premium["overview"]["pending"]))
        self.assertTrue(premium["practice"]["tiers"])
        self.assertTrue(premium["answers"])

    def test_review_api_generates_lists_downloads_and_regenerates(self):
        def fake_pdf(material, output_path, **kwargs):
            return self._fake_pdf(material, output_path, **kwargs)

        with (
            patch("src.webapp.HOMEWORK_WORKSPACE_ROOT", self.root),
            patch("src.review_material.generate_pdf", side_effect=fake_pdf),
        ):
            app = create_app(self.db)
            app.config["TESTING"] = True
            client = app.test_client()

            response = client.post("/api/reviews", json={
                "student_id": "S001", "subject": "数学", "review_type": "midterm",
            })
            self.assertEqual(response.status_code, 201, response.get_json())
            payload = response.get_json()
            self.assertTrue(payload["success"])
            data = payload["data"]
            self.assertEqual(data["type_label"], "期中复习")
            self.assertEqual(data["status"], "completed")
            self.assertEqual(data["source_task_count"], 3)
            self.assertEqual(data["source_question_count"], 9)
            self.assertTrue(data["can_download_pdf"])
            self.assertNotIn("can_download_docx", data)
            review_id = data["review_task_id"]
            output_dir = self.root / "已完成" / "四年级" / "数学" / "复习资料"
            pdf_path = next(output_dir.glob("*.pdf"))
            self.assertTrue(pdf_path.is_file())
            self.assertFalse(list(output_dir.glob("*.docx")))
            self.assertFalse(list(output_dir.glob(".premium-*.html")))
            preview = self.root / "preview.html"
            premium_html.render(build_review_material(self.db, review_id).premium, preview)
            html = preview.read_text(encoding="utf-8")
            self.assertIn("期中复习资料", html)
            self.assertIn("已掌握知识点", html)
            self.assertIn("重点未掌握知识点", html)
            self.assertIn("分层查漏练习", html)
            self.assertIn("分层查漏练习参考答案与思路提示", html)
            preview.unlink()

            listed = client.get("/api/reviews").get_json()["data"]
            self.assertEqual([item["review_task_id"] for item in listed], [review_id])
            pdf_response = client.get(f"/api/reviews/{review_id}/pdf")
            self.assertEqual(pdf_response.status_code, 200)
            self.assertTrue(pdf_response.data.startswith(b"%PDF-"))
            pdf_response.close()
            docx_response = client.get(f"/api/reviews/{review_id}/docx")
            self.assertEqual(docx_response.status_code, 404)
            docx_response.close()

            reused = client.post("/api/reviews", json={
                "student_id": "S001", "subject": "数学", "review_type": "midterm",
            }).get_json()["data"]
            self.assertEqual(reused["review_task_id"], review_id)
            self.assertTrue(reused["reused"])
            self.assertFalse(reused["generated"])

            final = client.post("/api/reviews", json={
                "student_id": "S001", "subject": "数学", "review_type": "final",
            })
            self.assertEqual(final.status_code, 201, final.get_json())
            final_data = final.get_json()["data"]
            self.assertEqual(final_data["type_label"], "期末复习")
            self.assertEqual(final_data["batch_no"], 1)

            regenerated = client.post("/api/reviews", json={
                "student_id": "S001", "subject": "数学", "review_type": "final",
                "force_new": True,
            })
            self.assertEqual(regenerated.status_code, 201, regenerated.get_json())
            regen_data = regenerated.get_json()["data"]
            self.assertNotEqual(regen_data["review_task_id"], final_data["review_task_id"])
            self.assertEqual(regen_data["batch_no"], 2)
            self.assertIn("批2", regen_data["pdf_name"])
            self.assertTrue(pdf_path.is_file())
            self.assertTrue(list((self.root / "已完成" / "四年级" / "数学" / "复习资料").glob("*批2.pdf")))

    def test_review_api_validates_inputs_and_requires_sources(self):
        with patch("src.webapp.HOMEWORK_WORKSPACE_ROOT", self.root):
            app = create_app(self.db)
            app.config["TESTING"] = True
            client = app.test_client()
            invalid = client.post("/api/reviews", json={
                "student_id": "S001", "subject": "数学", "review_type": "weekly",
            })
            self.assertEqual(invalid.status_code, 400)
            self.assertEqual(invalid.get_json()["error"]["code"], "VALIDATION_ERROR")

        fresh_db = Database(self.root / "empty.db")
        fresh_db.initialize()
        with fresh_db.transaction() as connection:
            connection.execute(
                """
                INSERT INTO student_grade_profiles(
                    grade_profile_id, student_id, academic_year, semester, grade, is_current
                ) VALUES (1, 'S001', '2026-2027', '上学期', '四年级', 1)
                """
            )
        with patch("src.webapp.HOMEWORK_WORKSPACE_ROOT", self.root):
            app = create_app(fresh_db)
            app.config["TESTING"] = True
            client = app.test_client()
            empty = client.post("/api/reviews", json={
                "student_id": "S001", "subject": "数学", "review_type": "midterm",
            })
            self.assertEqual(empty.status_code, 400)
            self.assertEqual(empty.get_json()["error"]["code"], "NO_REVIEW_SOURCES")

    def test_review_generation_failure_marks_failed_without_docx(self):
        review = ReviewRuntime(self.db)
        snapshot = review.create_snapshot(
            student_id="S001", grade="四年级", subject="数学", review_type="midterm",
            period_start="2026-09-01", period_end="2026-10-31T23:59:59+00:00",
        )
        with patch("src.review_material.generate_pdf", side_effect=ValueError("PDF 转换器不可用")):
            result = generate_review_material(
                self.db, snapshot["review_task_id"], output_root=self.root
            )
        self.assertFalse(result["success"])
        connection = self.db.connect()
        try:
            row = connection.execute(
                "SELECT status, docx_path, pdf_path, error_message FROM review_tasks WHERE review_task_id = ?",
                (snapshot["review_task_id"],),
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row["status"], "failed")
        self.assertIsNone(row["pdf_path"])
        self.assertIsNone(row["docx_path"])
        self.assertIn("PDF 转换器不可用", row["error_message"])
        output_dir = self.root / "已完成" / "四年级" / "数学" / "复习资料"
        self.assertFalse(list(output_dir.glob("*.docx")))
        self.assertFalse(list(output_dir.glob("*.pdf")))


if __name__ == "__main__":
    unittest.main()
