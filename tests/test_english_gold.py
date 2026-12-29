import json
import unittest
from pathlib import Path

from src.gold_evaluation import evaluate_gold
from src.human_language_review import (
    ENGLISH_REVIEW_PATH, apply_approved_language_reviews, human_answer_matches,
)
from src.language_material import parse_language_case, question_records
from src.math_material import collect_questions


DATA = json.loads(ENGLISH_REVIEW_PATH.read_text(encoding="utf-8"))
HASHES = {item["image_hash"] for item in DATA["questions"]}
FILES = {
    "a058ab0c0c4d940c38032fe1a07d4588e5f54ef4f2c561705ba4ffb103523a9b": "U7 单元测试 1.jpg",
    "58257aa93647c565b540277c45c42a52e42de700468f41a5631ccfc23f8d4864": "U7 单元测试 2.jpg",
    "b8285b387f84d68566a1c00cc51db6f1c3da52ee7e00981c37e7898635335d1c": "翻译 1.jpg",
    "65b540d7ec75d4afc65f86612f2d794ff0a64b0ba6448c60e5d69ddd5ce151ef": "翻译 2.jpg",
}
TASK = {"task_id": "gold-en", "subject": "英语", "grade": "四年级",
        "source_date": "1 月 1 日"}


def fixture():
    rows = [
        ("a058ab0c0c4d940c38032fe1a07d4588e5f54ef4f2c561705ba4ffb103523a9b",
         "笔试一 3", "We often go climbing in a s____.", "sunny"),
        ("58257aa93647c565b540277c45c42a52e42de700468f41a5631ccfc23f8d4864",
         "六(1)-(5)", "Spring comes. (1) A (2) E (3) B (4) C (5) D", "(1)A(2)E(3)B(4)C(5)D"),
        ("58257aa93647c565b540277c45c42a52e42de700468f41a5631ccfc23f8d4864",
         "八A4", "On which page can you see the pictures below?", "B"),
        ("58257aa93647c565b540277c45c42a52e42de700468f41a5631ccfc23f8d4864",
         "八B2", "Who can play with Bella in spring?", "C"),
        ("58257aa93647c565b540277c45c42a52e42de700468f41a5631ccfc23f8d4864",
         "八B4", "Bella likes winter because she ____.", "C"),
        ("58257aa93647c565b540277c45c42a52e42de700468f41a5631ccfc23f8d4864",
         "九", "米娅的季节卡书面表达", "I like winter best."),
        ("b8285b387f84d68566a1c00cc51db6f1c3da52ee7e00981c37e7898635335d1c",
         "6", "我来自哈尔滨。在冬天……", "I'm from Harbin."),
        ("65b540d7ec75d4afc65f86612f2d794ff0a64b0ba6448c60e5d69ddd5ce151ef",
         "8", "这是我的一天。早上是晴朗的。", "This is my all day."),
    ]
    return [{"file": FILES[hash_value], "image_hash": hash_value, "parsed": {"questions": [
        {"question_id": number, "question_text": question, "student_answer_raw": answer,
         "evidence_status": "clear"} for h, number, question, answer in rows if h == hash_value
    ]}} for hash_value in FILES]


def analysis(question, answer_override=None):
    approved = question.human_review
    answer = answer_override or approved["answer"]
    return {
        "ref": question.ref, "status": approved["status"], "question": approved["question"],
        "student_answer": approved["student_answer"], "answer": answer,
        "topic": "英语错题", "diagnosis": "根据人工事实分析具体错误。",
        "steps": ["核对原文和语法。"], "check": "逐句检查。",
        "teacher_mark": approved["status"], "teacher_correction": approved.get("teacher_correction"),
        "headline": "英语错题", "label": "英语",
    }


class EnglishGoldTest(unittest.TestCase):
    def test_all_sixteen_gold_items_loaded_including_correct_parts(self):
        questions = collect_questions(fixture())
        approved = apply_approved_language_reviews(TASK, questions, fixture())
        self.assertEqual(len(DATA["questions"]), 12)
        self.assertEqual(len(approved), 12)
        self.assertEqual(len(questions), 12)
        by_number = {q.number: q for q in questions}
        self.assertNotIn("六(1)-(5)", by_number)
        self.assertEqual([by_number[f"六-{i}"].student_answer for i in range(1, 6)], ["A", "E", "B", "C", "D"])
        self.assertEqual([by_number[f"六-{i}"].human_review["answer"] for i in range(1, 6)], ["B", "E", "C", "A", "D"])
        q3 = by_number["笔试一-3"]
        self.assertEqual((q3.printed_prefix, q3.student_written_suffix, q3.assembled_word),
                         ("a", "sunny", "autumn"))
        self.assertEqual(q3.student_answer, "sunny")
        self.assertEqual(q3.teacher_correction, "utumn")
        self.assertIn("a____", q3.question)
        self.assertEqual(by_number["八B-2"].student_answer, "A")
        self.assertEqual(by_number["八B-2"].human_review["answer"], "B")

    def test_scope_and_required_crosspage_hashes(self):
        payload = fixture()
        payload = [item for item in payload if not item["file"].startswith("翻译 2")]
        questions = collect_questions(payload)
        approved = apply_approved_language_reviews(TASK, questions, payload)
        # Translation 6 requires continuation page 2 before applying.
        self.assertNotIn("6", {q.number for q in questions if q.ref in approved})
        self.assertEqual(len(approved), 10)
        self.assertEqual(apply_approved_language_reviews({**TASK, "grade": "三年级"},
                                                        [], fixture()), {})

    def test_records_match_every_gold_fact(self):
        questions = collect_questions(fixture())
        apply_approved_language_reviews(TASK, questions, fixture())
        cases = []
        for q in questions:
            raw = analysis(q)
            c = parse_language_case(raw, q, image_reviewed=False)
            c.id = q.ref + "-1"
            cases.append(c)
        records = [r.__dict__ for r in question_records(TASK, questions, cases)]
        score = evaluate_gold(records, "英语", "四年级")
        self.assertEqual(score["matched"], score["expected"])
        self.assertEqual(score["accuracy"], 1.0)
        self.assertEqual(score["missing"], [])
        self.assertEqual(score["mismatches"], [])
        self.assertTrue(all(r["verification_source"] == "human_review"
                            for r in records if r["question_number"] in {g["number"] for g in DATA["questions"]}))

    def test_answer_key_doubt_and_analysis_mismatch_do_not_generate_wrong_cards(self):
        questions = collect_questions(fixture())
        apply_approved_language_reviews(TASK, questions, fixture())
        doubts = {q.number: q for q in questions}
        q4 = doubts["八A-4"]
        c4 = parse_language_case(analysis(q4), q4, image_reviewed=False)
        self.assertEqual(c4.status, "uncertain")
        self.assertIn("83", c4.uncertainty)
        q2 = doubts["八B-2"]
        wrong_answer = parse_language_case(analysis(q2, "A"), q2, image_reviewed=False)
        self.assertEqual(wrong_answer.status, "uncertain")
        self.assertEqual(wrong_answer.original, "A")
        for q in questions:
            if q.number == "八A-4":
                continue
            raw = analysis(q)
            if q.human_review.get("answer_format") == "choice" and q.human_review["answer"] != "A":
                raw["answer"] = "A"
                c = parse_language_case(raw, q, image_reviewed=False)
                self.assertEqual(c.status, "uncertain")
                self.assertEqual(c.original, q.student_answer)

    def test_answer_aliases_do_not_delete_print_prefix(self):
        gold = DATA["questions"][2]
        self.assertTrue(human_answer_matches("utumn", gold))
        self.assertTrue(human_answer_matches("autumn", gold))
        self.assertTrue(human_answer_matches("A", {"answer": "A"}))
        self.assertFalse(human_answer_matches("91", {"answer": "91", "answer_format": "choice"}))

    def test_gold_eval_detects_mismatch_and_missing(self):
        score = evaluate_gold([], "英语", "四年级")
        self.assertEqual(score["matched"], 0)
        self.assertEqual(len(score["missing"]), 12)

    def test_gold_eval_math_and_chinese_use_exact_answers_and_status(self):
        math = [
            {"question_number": "一-6", "student_answer_raw": "911", "answer_status": "incorrect", "correct_answer": "91"},
            {"question_number": "四-1", "student_answer_raw": "435+516-623\n=951-623\n=       328", "answer_status": "incorrect", "correct_answer": "328米"},
        ]
        result = evaluate_gold(math, "数学", "三年级")
        self.assertEqual(result["matched"], 2)
        self.assertEqual(result["expected"], 8)
        chinese = [
            {"question_number": "10", "student_answer_raw": "C", "answer_status": "incorrect", "correct_answer": "D"},
            {"question_number": "11", "student_answer_raw": "C", "answer_status": "incorrect", "correct_answer": "B"},
        ]
        result = evaluate_gold(chinese, "语文", "四年级")
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["mismatches"][0]["problems"], ["student_answer"])


if __name__ == "__main__":
    unittest.main()
