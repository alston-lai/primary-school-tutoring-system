import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from docx import Document

from src import premium_docx, premium_html
from src.experience_store import ExperienceStore
from src.human_math_review import REVIEW_PATH, approved_questions
from src.language_material import compile_language_pipeline, question_records
from src.math_material import (
    MathQuestion, compile_math_material, ensure_review_refs_covered,
    required_teaching_modules, review_math,
)
from src.premium_builder import (
    attach_manual_source_images, build_manual_review, manual_only_material, section_numbers,
)
from src.question_scope import exclude_english_listening


def question(ref, mark="none"):
    return MathQuestion(ref, "卷面.jpg", "hash", 1, ref, "原题"+ref,
                        "卷面答案"+ref, "clear", "", [], teacher_mark=mark)


def case(q, status, part=""):
    return SimpleNamespace(question=q, part=part, status=status, conflict=False,
                           source=q.source, stem="拒绝的改写", original="拒绝的答案",
                           id=q.ref+"-"+part)


class ManualMaterialTest(unittest.TestCase):
    def test_authoritative_math_doc_never_silently_downgrades_by_grade(self):
        for grade in ("一年级", "二年级", "三年级", "四年级", "五年级", "六年级"):
            task = {"subject": "数学", "grade": grade,
                    "_manual_review_document": {"source": "人工核查.log"}}
            with self.subTest(grade=grade), patch(
                "src.math_material._compile_math_material",
                side_effect=ValueError("模拟教材编写校验失败"),
            ):
                with self.assertRaisesRegex(ValueError, "模拟教材编写校验失败"):
                    compile_math_material(None, task, [], [], [], [])

    def test_authoritative_review_refs_are_added_to_accepted_modules(self):
        required = [f"Q{i:03d}" for i in range(1, 15)]
        cases = {
            ref: SimpleNamespace(topic="面积与周长" if i % 2 else "除法试商")
            for i, ref in enumerate(required)
        }
        modules = [
            ({"title": "面积与周长", "rules": ["规则一"]}, [required[0]], []),
            ({"title": "除法试商", "rules": ["规则二"]}, [required[1]], []),
        ]

        ensure_review_refs_covered(modules, required, cases)

        self.assertEqual({ref for _, refs, _ in modules for ref in refs}, set(required))

    def test_authoritative_fourteen_errors_require_multiple_knowledge_modules(self):
        self.assertEqual(required_teaching_modules(
            14, 14, authoritative_review=True, full_set=False,
        ), 5)
        self.assertEqual(required_teaching_modules(
            2, 2, authoritative_review=True, full_set=False,
        ), 1)
        self.assertEqual(required_teaching_modules(
            14, 14, authoritative_review=False, full_set=False,
        ), 5)

    def test_complement_has_all_unselected_wrong_and_uncertain_without_reasoning(self):
        questions = [question(str(i)) for i in range(5)]
        cases = [case(questions[0], "incorrect"), case(questions[1], "incorrect"),
                 case(questions[2], "uncertain"), case(questions[3], "correct")]
        items = build_manual_review(questions, cases, [cases[0]])
        self.assertEqual([x["question_ref"] for x in items], ["1", "2", "4"])
        self.assertEqual(items[0]["mine"], "卷面答案1")
        self.assertEqual(items[0]["original"], "原题1")
        self.assertTrue(all(not ({"answer", "steps", "diagnosis"} & x.keys()) for x in items))

    def test_marked_wrong_omitted_case_is_still_collected(self):
        q = question("omitted", "incorrect")
        self.assertEqual(len(build_manual_review([q], [], [])), 1)

    def test_manual_collection_has_no_ten_question_cap(self):
        questions = [question(str(i), "incorrect") for i in range(30)]
        self.assertEqual(len(build_manual_review(questions, [], [])), 30)

    def test_english_mixed_pipeline_never_sends_listening_to_review(self):
        from test_language_material import FakeLanguageGateway, recognized_fixture
        payload = recognized_fixture()
        payload[0]["parsed"]["questions"][0]["section_title"] = "笔试"
        payload[0]["parsed"]["questions"].insert(0, {
            "question_id": "听力一", "section_title": "听录音选答案",
            "question_text": "LISTENING_SECRET", "student_answer_raw": "A",
        })
        gateway = FakeLanguageGateway()
        task = {"subject": "英语", "grade": "三年级", "student_id": "S002",
                "task_id": "mixed", "source_date": "1 月 1 日", "source_folder": "/not-here"}
        records, material = compile_language_pipeline(gateway, task, payload, [])
        self.assertEqual(len(records), 5)
        self.assertNotIn("LISTENING_SECRET", str(gateway.calls))
        self.assertNotIn("LISTENING_SECRET", str(material.premium))

    def test_multiple_parts_and_duplicates(self):
        q = question("multi")
        a, b = case(q, "incorrect", "1"), case(q, "incorrect", "2")
        items = build_manual_review([q], [a, b, b], [a])
        self.assertEqual(len(items), 1)

    def test_original_diagram_preserved_once_but_not_english_audio_page(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            Image.new("RGB", (400, 300), "white").save(Path(directory) / "卷面.jpg")
            task = {"subject": "数学", "grade": "三年级", "source_folder": directory}
            questions = [question("one", "incorrect"), question("two", "incorrect")]
            material = manual_only_material(task, questions, [])
            attach_manual_source_images(material, task)
            self.assertEqual(len(material.premium["manual_review_sources"]), 1)
            self.assertTrue(material.manual_review_sources[0]["data_uri"].startswith("data:image/jpeg;base64,"))
            english = manual_only_material({**task, "subject": "英语"}, questions, [])
            attach_manual_source_images(english, {**task, "subject": "英语"})
            self.assertEqual(english.manual_review_sources, [])

    def test_both_renderers_remove_contract_and_print_manual_question(self):
        task = {"subject": "数学", "grade": "三年级", "source_date": "1 月 1 日"}
        q = question("manual", "incorrect")
        m = manual_only_material(task, [q], [])
        with tempfile.TemporaryDirectory() as directory:
            html_path = Path(directory) / "manual.html"
            docx_path = Path(directory) / "manual.docx"
            premium_html.render(m.premium, html_path)
            premium_docx.render(m.premium, docx_path)
            body = html_path.read_text()
            def collect(container):
                parts = [p.text for p in container.paragraphs]
                for table in getattr(container, "tables", []):
                    for row in table.rows:
                        for cell in row.cells:
                            parts.extend(collect(cell))
                return parts
            text = "\n".join(collect(Document(docx_path)))
        for output in (body, text):
            self.assertIn("人工核查题目", output)
            self.assertNotIn("02补充", output)
            self.assertIn("原题manual", output)
            self.assertIn("卷面答案manual", output)
            self.assertNotIn("学习契约", output)
            self.assertNotIn("错因诊断", output)
        self.assertIn('class="error-card manual-card"', body)
        self.assertIn("原题回放", body)
        self.assertIn("人 工 核 查", text)

    def test_wrong_question_renderers_print_photo_filename_and_source(self):
        task = {"subject": "数学", "grade": "四年级", "source_date": "12 月 29 日"}
        q = question("二-2(1)", "incorrect")
        q.section = "二、填空"
        material = manual_only_material(task, [q], [])
        material.premium["manual_review"] = []
        material.premium["errors"] = [{
            "no": "01", "label": "单位换算", "title": "辨析面积单位",
            "tag": "单位换算｜典型错题", "source": "期末易错题训练.jpg·二、填空：第2题（1）",
            "original": "一条毛巾的宽约20厘米，面积约8平方分米。",
            "mine": "卷面答案", "diagnosis": "单位判断错误。",
            "steps": ["按生活经验估计面积大小。"], "answer": "8平方分米", "check": "合理。",
        }]
        with tempfile.TemporaryDirectory() as directory:
            html_path = Path(directory) / "errors.html"
            docx_path = Path(directory) / "errors.docx"
            premium_html.render(material.premium, html_path)
            premium_docx.render(material.premium, docx_path)
            body = html_path.read_text()

            def collect(container):
                parts = [p.text for p in container.paragraphs]
                for table in getattr(container, "tables", []):
                    for row in table.rows:
                        for cell in row.cells:
                            parts.extend(collect(cell))
                return parts

            text = "\n".join(collect(Document(docx_path)))
        for output in (body, text):
            self.assertIn("照片出处", output)
            self.assertIn("期末易错题训练.jpg", output)
            self.assertIn("第2题（1）", output)

    def test_section_numbers_are_sequential_and_manual_review_is_03(self):
        full = {
            "overview": {"letter": ["x"]}, "errors": [1], "manual_review": [1],
            "modules": [1], "practice": {"tiers": []}, "study": {"intro": ["x"]},
            "parent": {"intro": ["x"]},
        }
        self.assertEqual(section_numbers(full), {
            "overview": "01", "errors": "02", "manual_review": "03",
            "modules": "04", "practice": "05", "study": "06", "parent": "07",
            "answers": "附",
        })
        self.assertEqual(section_numbers({"overview": {"letter": ["x"]}, "errors": [1], "modules": [1]}), {
            "overview": "01", "errors": "02", "modules": "03", "answers": "附",
        })

    def test_english_filter_mixed_page_and_inherited_listening_section(self):
        payload = [{"file": "mixed.jpg", "parsed": {"questions": [
            {"question_id": "1", "section_title": "Listening", "question_text": "A B C"},
            {"question_id": "2", "question_text": "A B C"},
            {"question_id": "3", "section_title": "Reading",
             "question_text": "I like to listen to the little frogs sing."},
        ]}}]
        result = exclude_english_listening(payload, "英语")
        self.assertEqual([q["question_id"] for q in result[0]["parsed"]["questions"]], ["3"])
        self.assertEqual(len(payload[0]["parsed"]["questions"]), 3)
        self.assertIs(exclude_english_listening(payload, "语文"), payload)

    def test_listening_never_becomes_record_even_when_called_directly(self):
        q = question("听力1", "incorrect")
        self.assertEqual(question_records({"subject": "英语"}, [q], []), [])

    def test_listening_only_needs_no_review_or_teaching_calls(self):
        gateway = SimpleNamespace()
        task = {"subject": "英语", "grade": "四年级", "source_date": "1 月 1 日"}
        payload = [{"file": "audio.jpg", "parsed": {"questions": [
            {"question_id": "听力一", "question_text": "听录音选答案",
             "student_answer_raw": "A"},
        ]}}]
        records, material = compile_language_pipeline(gateway, task, payload, [])
        self.assertEqual(records, [])
        self.assertEqual(material.manual_review, [])

    def test_all_audit_rejections_do_not_publish_a_partial_manual_sheet(self):
        from test_language_material import FakeLanguageGateway, recognized_fixture
        task = {"subject": "英语", "grade": "三年级", "student_id": "S002",
                "task_id": "test-manual", "source_date": "1 月 1 日", "source_folder": "/not-here"}
        with patch("src.language_material._call_audit",
                   side_effect=lambda gateway, task, items, **kw: {
                       item["id"]: "审核未通过" for item in items}):
            with self.assertRaisesRegex(ValueError, "未通过.*审校"):
                compile_language_pipeline(FakeLanguageGateway(), task, recognized_fixture(), [])

    def test_human_math_eight_errors_exact_scope_and_units(self):
        data = json.loads(REVIEW_PATH.read_text())
        task = {"subject": "数学", "grade": "三年级"}
        q = question("一-6")
        q.number = "一-6"
        q.image_hash = data["image_hash"]
        questions = [q]
        approved = approved_questions(task, questions)
        self.assertEqual(len(approved), 8)
        answers = {x["number"]: x["answer"] for x in approved.values()}
        self.assertEqual(answers["四-1"], "328米")
        self.assertEqual(answers["四-2"], "59元")
        self.assertEqual(answers["五-1"], "236厘米")
        self.assertIn("308+8÷7", next(x for x in approved.values()
                                     if x["number"] == "五-2(2)")["diagnosis"])
        other = question("一-6")
        self.assertEqual(approved_questions(task, [other]), {})
        self.assertEqual(approved_questions({**task, "grade": "四年级"}, questions), {})

    def test_g4_math_baseline_covers_all_three_exact_images(self):
        data = json.loads((REVIEW_PATH.parent / "math_g4_20261229.json").read_text())
        questions = []
        for image in data["images"]:
            q = question(image["image"])
            q.image = image["image"]
            q.image_hash = image["image_hash"]
            questions.append(q)
        approved = approved_questions({"subject": "数学", "grade": "四年级"}, questions)
        self.assertEqual(len(approved), 14)
        self.assertEqual(len({q.image_hash for q in questions}), 3)
        labels = {raw["source_label"] for raw in approved.values()}
        self.assertIn("期末易错题训练.jpg·二、填空：第2题", labels)
        self.assertIn("综合复习 2.jpg·五、解决问题：第3题（2）", labels)

    def test_folder_review_keeps_its_error_scope_and_reuses_exact_image_solution(self):
        data = json.loads((REVIEW_PATH.parent / "math_g4_20261229.json").read_text())
        image = next(image for image in data["images"] if image["image"] == "综合复习 2.jpg")
        baseline = next(item for item in image["questions"] if item["number"] == "四-2(3)")
        doc_question = {
            "question_id": "四-2(3)", "question_text": baseline["question"],
            "student_answer_raw": baseline["student_answer"], "teacher_mark": "incorrect",
            "human_review": {"status": "incorrect", "source_label": "综合复习 2.jpg·四、明确要求：第2题（3）"},
        }
        task = {
            "subject": "数学", "grade": "四年级",
            "_manual_review_document": {"source": "四年级人工核查.log", "subject": "数学",
                "grade": "四年级", "images": [{"image": image["image"],
                    "image_hash": image["image_hash"], "questions": [doc_question]}]},
        }
        q = question("Q001", "incorrect")
        q.image = image["image"]
        q.image_hash = image["image_hash"]
        q.number = "四-2(3)"

        approved = approved_questions(task, [q])

        self.assertEqual(len(approved), 1)
        self.assertEqual(approved[q.ref]["answer"], "555000；505500")
        self.assertIn("两个数均符合", approved[q.ref]["steps"][-1])
        self.assertEqual(approved[q.ref]["topic"], "数的读写与零的读法")
        self.assertEqual(q.teacher_mark, "incorrect")

    def test_manual_review_groups_parts_and_includes_human_answer(self):
        first, second = question("10"), question("11")
        for q, original, answer in ((first, "第10题原文", "答案10"), (second, "第11题原文", "答案11")):
            q.question = original
            q.human_review = {"status": "uncertain", "manual_group": "q10", "answer": answer,
                              "steps": [f"思路{answer}"]}
        items = build_manual_review([first, second], [case(first, "uncertain"), case(second, "uncertain")], [])
        self.assertEqual(len(items), 1)
        self.assertIn("第10题原文", items[0]["original"])
        self.assertIn("第11题原文", items[0]["original"])
        self.assertIn("答案10", items[0]["answer"])
        self.assertIn("答案11", items[0]["answer"])

    def test_approved_math_never_reinterpreted_by_model(self):
        data = json.loads(REVIEW_PATH.read_text())
        q = question("一-6"); q.image_hash = data["image_hash"]
        task = {"subject": "数学", "grade": "三年级"}
        gateway = SimpleNamespace(routing=SimpleNamespace(review=None, material=None, quality_audit=None))
        with patch("src.math_material.collect_questions", return_value=[q]):
            questions, cases = review_math(gateway, task, [])
        self.assertEqual(len(questions), 8)
        self.assertEqual(len(cases), 8)
        self.assertTrue(all(c.human_verified and c.status == "incorrect" for c in cases))

    def test_human_evidence_matches_expression_not_ocr_column_order(self):
        data = json.loads(REVIEW_PATH.read_text())
        q490, q175 = question("Q2"), question("Q3")
        for q in (q490, q175):
            q.image_hash = data["image_hash"]
        q490.number, q490.question = "二-2", "490÷5（90 98）"
        q175.number, q175.question = "二-3", "175÷5（31 35）"
        q175.student_answer = "圈35"
        questions = [q490, q175]
        approved = approved_questions({"subject": "数学", "grade": "三年级"}, questions)
        self.assertIn(q490.ref, approved)
        self.assertNotIn(q175.ref, approved)
        self.assertEqual(q490.number, "二-3")
        self.assertEqual(q175.number, "二-5")
        self.assertEqual(q175.student_answer, "圈35")
        self.assertEqual(sum("490÷5" in q.question for q in questions), 1)

    def test_english_experience_excludes_historical_listening(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ExperienceStore(Path(directory) / "experience.db")
            store.record_exemplar(subject="英语", grade="四年级", category="听力",
                                  question="听录音填空", student_answer="A", answer="B",
                                  diagnosis="听力填错", steps=["听录音"])
            result = store.build_experience_prompt(subject="英语", grade="四年级",
                                                  query="听录音填空")
            self.assertNotIn("听力填错", result)


if __name__ == "__main__":
    unittest.main()
