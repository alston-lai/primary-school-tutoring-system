import unittest
from pathlib import Path

from src.language_material import (
    IMAGE_REVIEW_PROMPT,
    LANGUAGE_REVIEW_PROMPT,
    _merge_continuation_questions,
    parse_language_case,
    review_language,
)
from src.math_material import MathQuestion, collect_questions
from src.model_config import ModelConfigStore
from src.model_gateway import ENGLISH_VISION_PROMPT, VISION_PROMPT


class RecognitionExperienceTest(unittest.TestCase):
    def test_prompts_include_review_experience_rules(self):
        for prompt in (VISION_PROMPT, ENGLISH_VISION_PROMPT, IMAGE_REVIEW_PROMPT):
            text = prompt
            for expected in ("2 条或更多短划线", "1 条长划线", "首字母提示", "续写", "蓝笔"):
                self.assertIn(expected, text)
        from src.model_gateway import MATH_VISION_PROMPT
        for expected in ("按小题逐条拆分", "起点和终点", "高度差", "漏写单位"):
            self.assertIn(expected, MATH_VISION_PROMPT)
        for expected in ("长尾巴的勾", "学生做题痕迹", "逐字原样转录", "使、并、被、把", "不能替题目改对"):
            self.assertIn(expected, VISION_PROMPT)
        self.assertIn("context_text_raw", VISION_PROMPT)
        self.assertIn("context_text_raw", ENGLISH_VISION_PROMPT)
        for expected in ("逐题复核", "observed_teacher_correction", "不能只挑", "不一致",
                         "observed_teacher_mark=correct", "病句题逐项检查", "句子排序题"):
            self.assertIn(expected, LANGUAGE_REVIEW_PROMPT)

    def test_collect_questions_keeps_observed_markings_and_context(self):
        recognized = [{
            "file": "U7 单元测试 2.jpg", "image_hash": "h1",
            "parsed": {"questions": [{
                "question_id": "八B(2)",
                "question_text": "2. Who can play with Bella in spring? A. ... B. ... C. ...",
                "context_text_raw": "I like spring because it is warm. Children run around me. The bees and butterflies play with me.",
                "student_answer_raw": "C",
                "student_edit_raw": "原写 B，两条短划线划掉后旁写 C",
                "teacher_mark": "incorrect",
                "teacher_correction_raw": "B",
                "marking_evidence": "C 上有 1 条长划线，左侧旁注 B",
                "evidence_status": "clear",
            }]},
        }]
        question, = collect_questions(recognized)
        self.assertEqual(question.teacher_mark, "incorrect")
        self.assertIn("bees and butterflies", question.model_data()["context"])
        self.assertIsNone(question.model_data()["diagram"])
        self.assertEqual(question.teacher_correction, "B")
        self.assertIn("两条短划线", question.student_edit)
        self.assertIn("bees and butterflies", question.context)
        data = question.model_data()
        self.assertEqual(data["observed_teacher_correction"], "B")
        self.assertEqual(data["observed_student_edit"], "原写 B，两条短划线划掉后旁写 C")
        self.assertIn("长划线", data["observed_marking_evidence"])

    def test_cross_photo_continuation_merges_answer_and_corrections(self):
        recognized = [
            {"file": "翻译 1.jpg", "image_hash": "h1", "parsed": {"questions": [{
                "question_id": "6",
                "question_text": "将中文短文翻译成英语：我来自哈尔滨。……它们使我们感到暖和。",
                "student_answer_raw": "I'm from Harbin. In winter, It is snow and cold there.",
                "teacher_mark": "none",
                "evidence_status": "clear",
            }]}},
            {"file": "翻译 2.jpg", "image_hash": "h2", "parsed": {"questions": [{
                "question_id": "顶部手写短文",
                "question_text": "（无印刷题干，学生手写英语短文）",
                "student_answer_raw": "We can see many snow outside. I like go skating with my friend.",
                "teacher_correction_raw": "蓝笔修改：many→lots of；like go→like to go",
                "continuation_of_previous": True,
                "evidence_status": "clear",
            }]}},
        ]
        questions = _merge_continuation_questions(collect_questions(recognized))
        self.assertEqual(len(questions), 1)
        merged = questions[0]
        self.assertIn("I'm from Harbin", merged.student_answer)
        self.assertIn("We can see many snow", merged.student_answer)
        self.assertIn("蓝笔修改", merged.teacher_correction)
        self.assertIn("翻译 2.jpg", merged.marking_evidence)

    def test_correction_conflict_triggers_uncertain(self):
        question = MathQuestion(
            "Q001", "U7 单元测试 1.jpg", "h1", 1, "笔试一、3",
            "3. We often go climbing in a____.",
            "sunny", "clear", "", [],
            teacher_mark="incorrect", teacher_correction="utumn",
        )
        raw = {
            "status": "incorrect", "student_answer": "sunny", "answer": "season",
            "topic": "季节词", "diagnosis": "填了天气形容词", "steps": ["step"],
            "teacher_mark": "incorrect",
        }
        case = parse_language_case(raw, question, image_reviewed=False)
        self.assertEqual(case.status, "uncertain")
        self.assertIn("旁注订正与独立答案不一致", case.uncertainty)
        self.assertEqual(case.correction, "utumn")

        raw["answer"] = "autumn"
        case = parse_language_case(raw, question, image_reviewed=False)
        self.assertEqual(case.status, "incorrect")
        self.assertEqual(case.correction, "utumn")
        self.assertEqual(case.mark, "incorrect")

    def test_no_mark_incorrect_downgraded_and_sorting_options_synced(self):
        question = MathQuestion(
            "Q010", "U8 练习 1.jpg", "h1", 10, "二、10",
            "给下列句子排序，正确的一项是（____）。\nA. ①②⑥④⑤③\nB. ①②④⑥⑤③\n"
            "C. ③②④⑥⑤①\nD. ③②④⑤⑥①",
            "C", "clear", "", [],
            teacher_mark="none",
        )
        raw = {
            "status": "incorrect", "student_answer": "C",
            "answer": "D（③②⑥④⑤①）",
            "topic": "句子排序", "diagnosis": "②清如明镜后应紧接⑥倒映蓝天白云。",
            "steps": ["顺序应为③②⑥④⑤①"], "teacher_mark": "unknown",
        }
        case = parse_language_case(raw, question, image_reviewed=True)
        self.assertEqual(case.status, "uncertain")
        self.assertIn("③②⑥④⑤①", case.stem)
        self.assertIn("D. ③②⑥④⑤①", case.stem)

        raw["teacher_mark"] = "incorrect"
        case = parse_language_case(raw, question, image_reviewed=True)
        self.assertEqual(case.status, "incorrect")
        self.assertEqual(case.answer, "D（③②⑥④⑤①）")

    def test_review_adds_marked_missing_question_to_image_review(self):
        class FakeGateway:
            def __init__(self):
                self.routing = ModelConfigStore().load()[2]
                self.calls = []

            def generate_json(self, model, instructions, data, *, image_path=None):
                self.calls.append((instructions, data, image_path))
                if image_path is not None:
                    ref = data["questions"][0]["ref"]
                    return {"cases": [{
                        "ref": ref, "part": "", "headline": "漏列错题",
                        "label": "词义混淆", "question": data["questions"][0]["question"],
                        "student_answer": "B", "status": "incorrect", "topic": "阅读",
                        "answer": "A", "diagnosis": "学生答案 B 有老师长划线，旁注订正 A。",
                        "steps": ["看题干", "看原文"], "check": "回原文核对",
                        "evidence": "卷面长划线", "teacher_mark": "incorrect",
                        "teacher_correction": "A", "uncertainty": "",
                    }], "image_review_refs": []}
                # 第一轮复核只返回第一题，故意漏掉有老师批改痕迹的第二题
                first = data["questions"][0]
                return {"cases": [{
                    "ref": first["ref"], "part": "", "headline": "", "label": "",
                    "question": first["question"], "student_answer": first["student_answer"],
                    "status": "correct", "topic": "常识", "answer": first["student_answer"],
                    "diagnosis": "作答正确", "steps": ["检查"], "check": "重读",
                    "evidence": "卷面", "teacher_mark": "correct",
                    "teacher_correction": None, "uncertainty": "",
                }], "image_review_refs": []}

        recognized = [{
            "file": "U7 单元测试 2.jpg", "image_hash": "h1",
            "parsed": {"questions": [
                {"question_id": "1", "question_text": "第一题", "student_answer_raw": "A", "evidence_status": "clear"},
                {"question_id": "八A(4)", "question_text": "第二题：页码题",
                 "student_answer_raw": "B", "teacher_mark": "incorrect",
                 "teacher_correction_raw": "A", "evidence_status": "clear"},
            ]},
        }]
        gateway = FakeGateway()
        task = {"task_id": "t", "subject": "英语", "grade": "四年级",
                "source_folder": "/tmp"}
        questions, cases = review_language(gateway, task, recognized)
        self.assertEqual(len(questions), 2)
        self.assertTrue(any(path is not None for _, _, path in gateway.calls))
        by_ref = {case.question.ref: case for case in cases}
        second = questions[1]
        self.assertIn(second.ref, by_ref)
        self.assertEqual(by_ref[second.ref].status, "incorrect")
        self.assertEqual(by_ref[second.ref].correction, "A")


if __name__ == "__main__":
    unittest.main()
