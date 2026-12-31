import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.human_language_review import REVIEW_PATH, apply_approved_language_reviews
from src.language_material import (
    compile_language_pipeline, parse_language_case, question_records, review_language,
)
from src.premium_builder import build_manual_review


DATA = json.loads(REVIEW_PATH.read_text(encoding="utf-8"))
TASK = {"task_id": "human-chinese-test", "subject": "语文", "grade": "四年级",
        "student_id": "S001", "source_date": "1 月 1 日", "source_folder": "/not-here"}


def recognized():
    return [{
        "file": "U8 练习 1.jpg", "image_hash": DATA["image_hash"],
        "parsed": {"questions": [
            {"question_id": "二、12", "question_text": "对下面的语段概括最准确的一项是",
             "student_answer_raw": "D", "teacher_mark": "correct", "evidence_status": "clear"}
        ]},
    }]


def approved_questions():
    from src.math_material import collect_questions
    payload = recognized()
    questions = collect_questions(payload)
    apply_approved_language_reviews(TASK, questions, payload)
    return questions


def analysis(q):
    return {"ref": q.ref, "status": "incorrect", "question": q.question,
            "student_answer": q.student_answer, "answer": q.human_review["answer"],
            "topic": "语段概括" if q.number == "12" else "语文选择",
            "diagnosis": "选项只概括局部，需要覆盖全文。" if q.number == "12" else "根据题目原文核对。",
            "steps": ["逐项核对题目原文和选项。"], "check": "回读原题。",
            "teacher_mark": "incorrect", "teacher_correction": None}


class HumanLanguageReviewTest(unittest.TestCase):
    def test_folder_manual_document_locks_questions_for_chinese_and_english(self):
        from src.model_gateway import ModelGatewayError

        for subject in ("语文", "英语"):
            recognized_page = [{"file": "作业.jpg", "image_hash": "img-hash", "parsed": {
                "questions": [{"question_id": "二-1", "section_title": "二、填空",
                    "question_text": "根据题意填写答案。", "student_answer_raw": "学生答案",
                    "teacher_mark": "incorrect", "evidence_status": "clear"}],
            }}]
            document = {"source": "人工核查.log", "subject": subject, "grade": "四年级",
                "images": [{"image": "作业.jpg", "image_hash": "img-hash", "questions": [{
                    "question_id": "二-1", "section_title": "二、填空",
                    "question_text": "根据题意填写答案。", "student_answer_raw": "学生答案",
                    "teacher_mark": "incorrect", "human_review": {
                        "status": "incorrect", "topic": "阅读理解", "answer": "标准答案",
                        "diagnosis": "未按题目要求作答。", "steps": ["回到题目找要求。"],
                        "check": "逐字核对题目要求。",
                    },
                }]}]}
            task = {**TASK, "subject": subject, "_manual_review_document": document}

            class NoModel:
                def generate_json(self, *args, **kwargs):
                    raise ModelGatewayError("manual document must skip classification")

            questions, cases = review_language(NoModel(), task, recognized_page)
            self.assertEqual(len(questions), 1)
            self.assertEqual(len(cases), 1)
            self.assertEqual(cases[0].status, "incorrect")
            self.assertEqual(cases[0].answer, "标准答案")
            self.assertIn("作业.jpg", cases[0].source)

    def test_corrects_old_ocr_and_supplies_missing_questions_without_duplicates(self):
        questions = approved_questions()
        self.assertEqual(len(questions), 3)
        by_number = {q.number: q for q in questions}
        self.assertEqual({n: q.student_answer for n, q in by_number.items()},
                         {"10": "C", "11": "A", "12": "C"})
        self.assertEqual({n: q.human_review["answer"] for n, q in by_number.items()},
                         {"10": "D", "11": "B", "12": "D"})
        self.assertIn("学习并发扬", by_number["11"].question)
        self.assertIn("③②⑥④⑤①", by_number["10"].question)
        self.assertTrue(all(not q.teacher_correction for q in questions))
        apply_approved_language_reviews(TASK, questions, recognized())
        self.assertEqual(len(questions), 3)

    def test_evidence_is_exact_image_subject_and_grade_scoped(self):
        payload = recognized()
        payload[0]["image_hash"] = "other-page"
        self.assertEqual(apply_approved_language_reviews(TASK, [], payload), {})
        self.assertEqual(apply_approved_language_reviews({**TASK, "grade": "三年级"},
                                                        [], recognized()), {})
        self.assertEqual(apply_approved_language_reviews({**TASK, "subject": "英语"},
                                                        [], recognized()), {})

    def test_review_cannot_turn_original_c_into_d_even_with_image_review(self):
        q = next(q for q in approved_questions() if q.number == "12")
        raw = analysis(q)
        raw.update(status="correct", student_answer="D", answer="D", teacher_mark="correct")
        for image_reviewed in (False, True):
            c = parse_language_case(raw, q, image_reviewed=image_reviewed)
            self.assertEqual(c.original, "C")
            self.assertEqual(c.status, "uncertain")
            self.assertEqual(c.stem, q.question)
            self.assertEqual(c.mark, "incorrect")
            items = build_manual_review([q], [c], [])
            self.assertEqual(items[0]["mine"], "C")

    def test_sorting_stem_cannot_be_rewritten_to_fit_model_answer(self):
        q = next(q for q in approved_questions() if q.number == "10")
        raw = analysis(q)
        raw.update(question="排序 A. ①②③ B. ③②①", answer="A（①②③）")
        c = parse_language_case(raw, q, image_reviewed=True)
        self.assertEqual(c.status, "uncertain")
        self.assertEqual(c.stem, q.question)

    def test_analysis_still_required_and_records_use_human_facts(self):
        questions = approved_questions()
        cases = []
        for q in questions:
            raw = analysis(q)
            c = parse_language_case(raw, q, image_reviewed=False)
            c.id = q.ref + "-1"
            self.assertEqual(c.status, "incorrect")
            cases.append(c)
        records = question_records(TASK, questions, cases)
        self.assertEqual(len(records), 3)
        self.assertTrue(all(r.answer_status == "incorrect" and r.verification_source == "human_review"
                            and not r.teacher_correction_raw for r in records))
        self.assertEqual({r.question_number: r.correct_answer for r in records},
                         {"10": "D", "11": "B", "12": "D"})
        missing = analysis(questions[0]); missing["steps"] = []
        self.assertEqual(parse_language_case(missing, questions[0], image_reviewed=False).status, "uncertain")

    def test_human_confirmed_wrong_stays_in_records_when_analysis_is_unavailable(self):
        questions = approved_questions()
        records = question_records(TASK, questions, [])
        self.assertTrue(all(r.answer_status == "incorrect" for r in records))
        self.assertEqual(len(build_manual_review(questions, [], [])), 3)

    def test_model_failure_does_not_publish_a_partial_question_sheet(self):
        from src.model_gateway import ModelGatewayError
        with patch("src.language_material._compile_language_pipeline",
                   side_effect=ModelGatewayError("service unavailable")):
            with self.assertRaisesRegex(ModelGatewayError, "service unavailable"):
                compile_language_pipeline(SimpleNamespace(), TASK, recognized(), [])

    def test_human_questions_do_not_revert_to_ocr_on_image_recheck(self):
        class Gateway:
            routing = SimpleNamespace(review="review", material="material")
            def generate_json(self, route, instructions, data, *, image_path=None):
                if image_path is not None:
                    raise AssertionError("Human-confirmed original facts must not be re-read from OCR.")
                expected = {q.ref: q for q in approved_questions()}
                return {"cases": [analysis(expected[item["ref"]]) for item in data["questions"]],
                        "image_review_refs": [item["ref"] for item in data["questions"]]}
        questions, cases = review_language(Gateway(), TASK, recognized())
        self.assertEqual(len(questions), 3)
        self.assertEqual(len(cases), 3)
        self.assertTrue(all(c.status == "incorrect" for c in cases))

    def test_repair_cannot_replace_human_answer_and_rejected_question_is_printable(self):
        from test_language_material import FakeLanguageGateway
        expected = {q.ref: q for q in approved_questions()}

        class Gateway(FakeLanguageGateway):
            def generate_json(self, model, instructions, data, *, image_path=None):
                if "先独立作答，再逐项比对" in instructions:
                    return {"cases": [analysis(expected[q["ref"]]) for q in data["questions"]],
                            "image_review_refs": []}
                if "独立的小学语文/英语教材修订老师" in instructions:
                    return {"errors": [
                        {"id": item["id"], "answer": "A", "diagnosis": "不应被应用的修订",
                         "steps": ["不应被应用的步骤"], "check": "核对"}
                        for item in data["errors"]
                    ]}
                return super().generate_json(model, instructions, data, image_path=image_path)

        def audit(gateway, task, items, **kwargs):
            return {item["id"]: "解析未通过" for item in items if item["id"] == "错题01"}

        with patch("src.language_material._call_audit", side_effect=audit):
            records, material = compile_language_pipeline(Gateway(), TASK, recognized(), [])
        self.assertEqual(len(material.premium["errors"]), 2)
        self.assertEqual(len(material.manual_review), 1)
        self.assertEqual(material.manual_review[0]["mine"], "C")
        self.assertNotIn("不应被应用的", str(material.premium))
        self.assertEqual({r.question_number: r.correct_answer for r in records},
                         {"10": "D", "11": "B", "12": "D"})
        self.assertEqual(sorted(r.analysis_status for r in records), ["passed", "passed", "rejected"])


if __name__ == "__main__":
    unittest.main()
