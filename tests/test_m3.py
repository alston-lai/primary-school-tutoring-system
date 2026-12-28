import tempfile
import unittest
from pathlib import Path

from src.db import Database
from src.learning import LearningRepository, QuestionResult
from src.tasks import TaskRuntime


class M3Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "learning.db")
        self.db.initialize()
        image = Path(self.temp.name) / "homework.jpg"
        image.write_bytes(b"homework")
        runtime = TaskRuntime(self.db)
        self.task_id, self.created = runtime.create_task(
            student_id="S001",
            grade_profile_id="1",
            subject="数学",
            source_date="12 月 25 日",
            source_folder=str(Path(self.temp.name)),
            source_files=[image],
            grade="四年级",
        )
        self.repository = LearningRepository(self.db)

    def tearDown(self):
        self.temp.cleanup()

    def test_uncertain_evidence_is_not_saved_as_incorrect(self):
        question = QuestionResult(
            question_record_id="q-uncertain",
            question_number="18",
            question_text="画面积24平方厘米的长方形",
            student_answer_raw="无法确认",
            teacher_correction_raw=None,
            independent_retry_answer=None,
            correct_answer=None,
            answer_status="incorrect",
            evidence_status="missing_page",
            knowledge_point_id="geometry_rectangle",
            knowledge_point_name="长方形面积和周长",
        )
        ids = self.repository.save_questions(
            task_id=self.task_id,
            student_id="S001",
            grade="四年级",
            subject="数学",
            textbook_snapshot=None,
            questions=[question],
        )
        self.assertEqual(ids, ["q-uncertain"])
        connection = self.db.connect()
        try:
            row = connection.execute(
                "SELECT answer_status FROM question_records "
                "WHERE question_record_id = 'q-uncertain'"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row["answer_status"], "uncertain")

    def test_teacher_correction_remains_separate(self):
        question = QuestionResult(
            question_record_id="q-corrected",
            question_number="17",
            question_text="42×15",
            student_answer_raw="670",
            teacher_correction_raw="630",
            independent_retry_answer=None,
            correct_answer="630",
            answer_status="incorrect",
            evidence_status="clear",
            teacher_correction_status="clear",
            knowledge_point_id="multiplication",
            knowledge_point_name="多位数乘法",
        )
        self.repository.save_questions(
            task_id=self.task_id,
            student_id="S001",
            grade="四年级",
            subject="数学",
            textbook_snapshot=None,
            questions=[question],
        )
        connection = self.db.connect()
        try:
            row = connection.execute(
                "SELECT answer_status, teacher_correction_raw, "
                "independent_retry_status FROM question_records "
                "WHERE question_record_id = 'q-corrected'"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row["answer_status"], "incorrect")
        self.assertEqual(row["teacher_correction_raw"], "630")
        self.assertEqual(row["independent_retry_status"], "not_retried")

    def test_repeated_error_updates_persistent_weak_point(self):
        questions = []
        for index in range(3):
            questions.append(
                QuestionResult(
                    question_record_id=f"q-repeat-{index}",
                    question_number=str(index + 1),
                    question_text="42×15",
                    student_answer_raw="670",
                    teacher_correction_raw="630",
                    independent_retry_answer=None,
                    correct_answer="630",
                    answer_status="incorrect",
                    evidence_status="clear",
                    teacher_correction_status="clear",
                    knowledge_point_id="multiplication",
                    knowledge_point_name="多位数乘法",
                )
            )
        self.repository.save_questions(
            task_id=self.task_id,
            student_id="S001",
            grade="四年级",
            subject="数学",
            textbook_snapshot=None,
            questions=questions,
        )
        for index in range(3):
            self.assertTrue(
                self.repository.record_error(
                    task_id=self.task_id,
                    student_id="S001",
                    subject="数学",
                    grade="四年级",
                    question_record_id=f"q-repeat-{index}",
                    knowledge_point_id="multiplication",
                    knowledge_point_name="多位数乘法",
                    normalized_question_key="42x15",
                    error_type="multiplication_carry",
                    occurred_at=f"2026-12-{20 + index}",
                    was_corrected=True,
                )
            )
        observation_id = self.repository.save_observation(
            task_id=self.task_id,
            student_id="S001",
            subject="数学",
            knowledge_point_id="multiplication",
            knowledge_point_name="多位数乘法",
            observation_date="2026-12-25",
            independent_attempt_count=3,
            independent_correct_count=0,
            independent_error_count=3,
            teacher_corrected_count=3,
            question_record_ids=[f"q-repeat-{index}" for index in range(3)],
        )
        self.assertGreater(observation_id, 0)
        mastery = self.repository.update_mastery(
            student_id="S001",
            subject="数学",
            knowledge_point_id="multiplication",
            knowledge_point_name="多位数乘法",
        )
        self.assertEqual(mastery["status"], "persistent_weak")
        weak = self.repository.get_weak_points("S001", "数学")
        self.assertIn("multiplication", [item["knowledge_point_id"] for item in weak])

    def test_independent_retries_can_improve_status(self):
        questions = []
        for index in range(3):
            questions.append(
                QuestionResult(
                    question_record_id=f"q-retry-{index}",
                    question_number=str(index + 1),
                    question_text="单位换算",
                    student_answer_raw="错误",
                    teacher_correction_raw="正确",
                    independent_retry_answer="正确",
                    correct_answer="正确",
                    answer_status="incorrect",
                    evidence_status="clear",
                    teacher_correction_status="clear",
                    independent_retry_status="correct",
                    knowledge_point_id="unit_conversion",
                    knowledge_point_name="单位换算",
                )
            )
        self.repository.save_questions(
            task_id=self.task_id,
            student_id="S001",
            grade="四年级",
            subject="数学",
            textbook_snapshot=None,
            questions=questions,
        )
        for index in range(3):
            self.repository.record_error(
                task_id=self.task_id,
                student_id="S001",
                subject="数学",
                grade="四年级",
                question_record_id=f"q-retry-{index}",
                knowledge_point_id="unit_conversion",
                knowledge_point_name="单位换算",
                normalized_question_key="unit",
                error_type="unit_conversion",
                occurred_at=f"2026-12-{20 + index}",
                was_corrected=True,
            )
        mastery = self.repository.update_mastery(
            student_id="S001",
            subject="数学",
            knowledge_point_id="unit_conversion",
            knowledge_point_name="单位换算",
        )
        self.assertEqual(mastery["retry_correct_count"], 3)
        self.assertIn(mastery["status"], {"improving", "mastered"})

    def test_duplicate_observation_save_overwrites_not_accumulates(self):
        for repeated in range(2):
            self.repository.save_observation(
                task_id=self.task_id,
                student_id="S001",
                subject="数学",
                knowledge_point_id="multiplication",
                knowledge_point_name="多位数乘法",
                observation_date="2026-12-25",
                independent_attempt_count=3,
                independent_correct_count=1,
                independent_error_count=2,
            )
        connection = self.db.connect()
        try:
            row = connection.execute(
                """
                SELECT independent_attempt_count,
                       independent_correct_count,
                       independent_error_count
                FROM learning_observations
                WHERE task_id = 'task-' || substr((
                    SELECT idempotency_key FROM task_records
                    WHERE task_id = ?), 1, 16)
                  AND knowledge_point_id = 'multiplication'
                """,
                (self.task_id,),
            ).fetchone()
            if row is None:
                row = connection.execute(
                    """
                    SELECT independent_attempt_count,
                           independent_correct_count,
                           independent_error_count
                    FROM learning_observations
                    WHERE task_id = ? AND knowledge_point_id = 'multiplication'
                    """,
                    (self.task_id,),
                ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row["independent_attempt_count"], 3)
        self.assertEqual(row["independent_correct_count"], 1)
        self.assertEqual(row["independent_error_count"], 2)

    def test_duplicate_question_save_is_idempotent(self):
        question = QuestionResult(
            question_record_id="q-duplicate",
            question_number="1",
            question_text="66÷3",
            student_answer_raw="22",
            teacher_correction_raw=None,
            independent_retry_answer=None,
            correct_answer="22",
            answer_status="correct",
            evidence_status="clear",
        )
        first = self.repository.save_questions(
            task_id=self.task_id,
            student_id="S001",
            grade="四年级",
            subject="数学",
            textbook_snapshot=None,
            questions=[question],
        )
        second = self.repository.save_questions(
            task_id=self.task_id,
            student_id="S001",
            grade="四年级",
            subject="数学",
            textbook_snapshot=None,
            questions=[question],
        )
        self.assertEqual(first, ["q-duplicate"])
        self.assertEqual(second, ["q-duplicate"])
        connection = self.db.connect()
        try:
            count = connection.execute(
                "SELECT COUNT(*) AS count FROM question_records "
                "WHERE question_record_id = 'q-duplicate'"
            ).fetchone()["count"]
        finally:
            connection.close()
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
