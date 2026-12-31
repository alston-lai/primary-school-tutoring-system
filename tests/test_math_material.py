import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.db import Database
from src.math_material import MathQuestion, parse_case, question_records
from src.math_rules import solve_recognized
from src.task_runner import TaskExecutor
from src.tasks import TaskRuntime
from src.verifier import answer_contains_checked_result, verify_math_checks
from src.webapp import create_app


def calculation(expression, result):
    return [{"expression": expression, "kind": "exact", "result": str(result)}]


def exercise(left, right, *, case_refs=None):
    result = left * right
    return {
        "prompt": f"计算 {left}×{right}，写出过程。",
        "answer": str(result),
        "explanation": f"乘得 {result}，再用除法检验。",
        "checks": calculation(f"{left}*{right}", result),
        "module": 1,
        "case_refs": list(case_refs or ["Q001-1"]),
        "work_lines": 2,
    }


class MathMaterialTest(unittest.TestCase):
    def test_resubmission_creates_one_new_version_for_an_old_completed_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            image = folder / "卷面.jpg"
            image.write_bytes(b"image fixture")
            db = Database(folder / "test.db")
            db.initialize()
            runtime = TaskRuntime(db)
            data = {
                "student_id": "S001", "grade_profile_id": "G4", "grade": "四年级",
                "subject": "数学", "source_date": "12 月 25 日", "source_folder": tmp,
            }
            old_task, _ = runtime.create_task(**data, source_files=[image])
            runtime.transition(old_task, "completed")
            with patch("src.webapp.HOMEWORK_WORKSPACE_ROOT", folder), patch.object(TaskExecutor, "submit"):
                client = create_app(db).test_client()
                first = client.post("/api/tasks", json=data).get_json()["data"]
                second = client.post("/api/tasks", json=data).get_json()["data"]
            self.assertTrue(first["created"])
            self.assertFalse(second["created"])
            self.assertEqual(first["task_id"], second["task_id"])
            self.assertNotEqual(first["task_id"], old_task)
            self.assertEqual(runtime.get_task(old_task)["status"], "completed")

    def test_real_entry_point_uses_worksheet_review_and_checks_practice(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            image = folder / "卷面.jpg"
            image.write_bytes(b"image fixture")
            original_docx = folder / "周末补习教材_四年级_数学.docx"
            original_docx.write_bytes(b"original")
            db = Database(folder / "test.db")
            db.initialize()
            runtime = TaskRuntime(db)
            task_id, _ = runtime.create_task(
                student_id="S001", grade_profile_id="G4", grade="四年级", subject="数学",
                source_date="12 月 25 日", source_folder=tmp, source_files=[image],
            )
            recognition = {"parsed": {"questions": [
                {"question_id": "3", "question_text": "计算45×207", "student_answer_raw": "2115", "evidence_status": "clear"},
                {"question_id": "4", "question_text": "计算45×200", "student_answer_raw": "9000", "evidence_status": "partial"},
                {"question_id": "5", "question_text": "计算22×5", "student_answer_raw": None, "evidence_status": "missing_page"},
            ]}}
            case = {
                "ref": "Q001", "question": "计算45×207", "student_answer": "2115",
                "topic": "笔算部分积", "status": "incorrect", "answer": "9315",
                "diagnosis": "十位部分积出错。", "steps": ["207×40=8280", "207×5=1035", "合计9315"],
                "check": "估算应大于9000。", "checks": calculation("45*207", 9315),
            }
            review = {"cases": [case, {**case, "ref": "Q002", "student_answer": "9000", "status": "correct"},
                                 {**case, "ref": "Q003", "student_answer": None, "status": "uncertain",
                                  "uncertainty": "缺少清晰作答证据。"}]}
            teaching = {
                "overview": "这一类题先看部分积的位置。",
                "modules": [{"title": "部分积对位", "refs": ["Q001-1", "Q002-1", "Q003-1"], "goal": "会对齐",
                             "case_coverage": [
                                 {"ref": "Q001-1", "topic": "笔算部分积", "method": "先算个位部分积，再按位对齐十位部分积。"},
                                 {"ref": "Q002-1", "topic": "笔算部分积", "method": "用估算和逆运算检查部分积结果。"},
                                 {"ref": "Q003-1", "topic": "笔算部分积", "method": "缺页题先补全证据，再说明判断方法。"},
                             ],
                             "rules": ["先乘个位", "再乘十位"], "examples": [exercise(32, 44), exercise(14, 99)]}],
                "case_order": ["Q001-1"], "study_suggestion": "算完估算。",
                "study_steps": ["当天订正。", "隔天回测。"],
                "parent_guidance": "陪孩子解释部分积。", "parent_checklist": ["看对位。", "问验算。"],
            }
            practice = {
                "基础": [exercise(12, 17, case_refs=["Q001-1", "Q002-1", "Q003-1"]),
                         *[exercise(12, n) for n in (18, 19)]],
                "巩固": [exercise(23, n) for n in (17, 18, 19)],
                "挑战": [exercise(34, n) for n in (18, 19)],
            }
            invalid = {**practice, "基础": [
                {**practice["基础"][0], "answer": "999", "checks": []},
                *practice["基础"][1:],
            ]}
            drafts = iter([review, teaching, invalid, practice])
            feedback = []

            def mock_model(model, prompt, data):
                if "items" in data:
                    return {"checked": [item["id"] for item in data["items"]], "rejected": []}
                if "requested_counts" in data:
                    feedback.append(data.get("validation_feedback"))
                return next(drafts)

            runner = TaskExecutor(db)
            captured = {}

            def fake_generate_docx(material, output_path, *, publish=None, cancellation=None):
                captured["material"] = material
                docx = Path(output_path)
                docx.write_bytes(b"docx fixture")
                return docx

            with (
                patch.object(runner.gateway, "recognize_image", return_value=recognition),
                patch.object(runner.gateway, "generate_json", side_effect=mock_model) as generate,
                patch("src.task_runner.generate_docx", side_effect=fake_generate_docx),
            ):
                runner._run(task_id)
            self.assertEqual(runtime.get_task(task_id)["status"], "completed")
            self.assertEqual(generate.call_count, 7)
            self.assertEqual(len(feedback), 2)
            self.assertTrue(feedback[-1])
            self.assertEqual(original_docx.read_bytes(), b"original")
            material = captured["material"]
            self.assertTrue(material.wrong_questions)
            self.assertEqual(material.wrong_questions[0]["student_answer_raw"], "2115")
            self.assertEqual(material.wrong_questions[0]["correct_answer"], "9315")
            self.assertTrue(material.exercises["基础"])
            output_docx = folder / "周末补习教材_四年级_数学_个性化.docx"
            self.assertTrue(output_docx.is_file())
            self.assertEqual(
                sorted(path.name for path in folder.glob("*.docx")),
                ["周末补习教材_四年级_数学.docx", "周末补习教材_四年级_数学_个性化.docx"],
            )
            self.assertFalse(list(folder.glob("*.pdf")))
            with db.connect() as conn:
                rows = conn.execute(
                    "SELECT answer_status, correct_answer, source_image FROM question_records "
                    "WHERE task_id=? ORDER BY question_number", (task_id,),
                ).fetchall()
            self.assertEqual([tuple(row) for row in rows], [
                ("incorrect", "9315", "卷面.jpg"),
                ("uncertain", None, "卷面.jpg"),
                ("uncertain", None, "卷面.jpg"),
            ])

    @staticmethod
    def _two_wrong_cases():
        questions, cases = [], []
        specs = [
            ("一条毛巾的宽约20厘米，面积约8平方分米。", "面积单位实际大小"),
            ("计算682÷23，商的位数。", "除法试商与商的位数"),
        ]
        for index, (stem, topic) in enumerate(specs, 1):
            question = MathQuestion(
                f"Q{index:03d}", "卷面.jpg", "h", index, str(index), stem,
                "错答", "clear", "", [], teacher_mark="incorrect",
            )
            case = parse_case({
                "status": "incorrect", "student_answer": "错答", "question": stem,
                "topic": topic, "answer": "28", "diagnosis": "错误原因",
                "steps": ["步骤一"], "check": "检查方法", "teacher_mark": "incorrect",
            }, question, image_reviewed=True)
            case.id = f"Q{index:03d}-1"
            questions.append(question)
            cases.append(case)
        return questions, cases

    def test_all_models_fail_without_publishing_template(self):
        from src.math_material import compile_math_material
        from src.model_config import ModelConfigStore

        routing = ModelConfigStore().load()[2]

        class UnavailableGateway:
            def __init__(self):
                self.routing = routing
                self.models = []

            def generate_json(self, model, *args, **kwargs):
                self.models.append(model)
                raise RuntimeError("model down")

        questions, cases = self._two_wrong_cases()
        task = {"task_id": "task-fail", "student_id": "S001", "grade": "四年级",
                "subject": "数学", "source_date": "12 月 29 日", "textbook_snapshot": None}
        gateway = UnavailableGateway()
        with self.assertRaisesRegex(ValueError, "未通过完整性校验"):
            compile_math_material(gateway, task, [], [], questions, cases)
        self.assertEqual(gateway.models, [
            routing.material, routing.material,
            routing.material_fallback, routing.material_fallback,
            routing.last_resort, routing.last_resort,
            routing.last_resort, routing.last_resort,
            routing.last_resort, routing.last_resort,
        ])

    def test_invalid_content_escalates_from_free_models_to_paid_fallback(self):
        from src.math_material import compile_math_material
        from src.model_config import ModelConfigStore

        routing = ModelConfigStore().load()[2]

        class QualityGateway:
            def __init__(self):
                self.routing = routing
                self.teaching_models = []

            def generate_json(self, model, instructions, data, *, image_path=None):
                if "items" in data:
                    return {"checked": [item["id"] for item in data["items"]], "rejected": []}
                if "requested_counts" in data:
                    result = {}
                    number = 100
                    for level, count in data["requested_counts"].items():
                        rows = []
                        for _ in range(count):
                            result_value = number * 11
                            rows.append({
                                "prompt": f"计算 {number}×11，写出过程。",
                                "answer": str(result_value),
                                "explanation": f"按乘法计算得 {result_value}。",
                                "checks": calculation(f"{number}*11", result_value),
                                "module": 1, "case_refs": ["Q001-1", "Q002-1"], "work_lines": 2,
                            })
                            number += 1
                        result[level] = rows
                    return result
                self.teaching_models.append(model)
                if model != routing.last_resort:
                    return {}
                return {
                    "overview": "先辨认单位与运算关系，再按步骤检查。",
                    "modules": [{
                        "title": "单位与除法综合", "refs": ["Q001-1", "Q002-1"], "goal": "会检查",
                        "case_coverage": [
                            {"ref": "Q001-1", "topic": "面积单位实际大小",
                             "method": "先看物体长度与面积单位是否匹配，再列式计算。"},
                            {"ref": "Q002-1", "topic": "除法试商与商的位数",
                             "method": "先估商的位数，再逐位试商并验算。"},
                        ],
                        "rules": ["先估后算", "验算核对"],
                        "examples": [exercise(32, 44), exercise(14, 99)],
                    }],
                    "case_order": ["Q001-1", "Q002-1"], "study_suggestion": "算完估算并验算。",
                    "study_steps": ["当天订正。", "隔天回测。"],
                    "parent_guidance": "陪孩子解释每一步依据。", "parent_checklist": ["看步骤。", "问验算。"],
                }

        questions, cases = self._two_wrong_cases()
        task = {"task_id": "task-escalate", "student_id": "S001", "grade": "四年级",
                "subject": "数学", "source_date": "12 月 29 日", "textbook_snapshot": None}
        gateway = QualityGateway()
        material = compile_math_material(gateway, task, [], [], questions, cases)
        self.assertEqual(gateway.teaching_models, [
            routing.material, routing.material,
            routing.material_fallback, routing.material_fallback,
            routing.last_resort,
        ])
        self.assertEqual(len(material.knowledge_modules), 1)
        self.assertEqual(set(material.exercises), {"基础", "巩固", "挑战"})

    def test_no_questions_fails_without_publishing_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            image = folder / "看不清.jpg"
            image.write_bytes(b"image fixture")
            db = Database(folder / "test.db")
            db.initialize()
            runtime = TaskRuntime(db)
            task_id, _ = runtime.create_task(
                student_id="S001", grade_profile_id="G4", grade="四年级", subject="数学",
                source_date="12 月 25 日", source_folder=tmp, source_files=[image],
            )
            runner = TaskExecutor(db)
            with patch.object(runner.gateway, "recognize_image", return_value={"parsed": {"questions": []}}):
                runner._run(task_id)
            task = runtime.get_task(task_id)
            self.assertEqual((task["status"], task["error_step"]), ("failed", "verification"))
            self.assertFalse(list(folder.glob("*.docx")))

    def test_math_checks_support_primary_school_answer_types(self):
        checks = [
            {"expression": "682÷23", "kind": "remainder", "result": "29余15"},
            {"expression": "650000÷3600", "kind": "round", "result": "181"},
            {"expression": "(387-6)÷18", "kind": "ceil", "result": "22"},
            {"expression": "50-5×100", "kind": "compare", "result": "＜"},
        ]
        self.assertTrue(verify_math_checks(checks))
        self.assertFalse(verify_math_checks(calculation("45*207", 2115)))
        self.assertFalse(verify_math_checks(calculation("45*207=2115", 2115)))
        # 模型有时把 result 输出为数字或带单位，只要复算一致且答案包含该结果就接受。
        self.assertTrue(verify_math_checks([{"expression": "45*12", "kind": "exact", "result": 540}]))
        self.assertTrue(verify_math_checks([{"expression": "45*12", "kind": "exact", "result": "540道"}]))
        self.assertTrue(answer_contains_checked_result(
            "一共需要540道", [{"expression": "45*12", "kind": "exact", "result": "540道"}],
        ))
        self.assertFalse(verify_math_checks([{"expression": "45*12", "kind": "exact", "result": "540道左右"}]))

    def test_qualitative_example_can_omit_numeric_checks(self):
        from src.math_material import example_problem

        item = {
            "prompt": "从正面看一个圆柱，看到的图形是什么？",
            "answer": "从正面看是长方形。",
            "explanation": "圆柱从正面投影为长方形。",
            "checks": [],
        }
        self.assertEqual(example_problem(item), "缺checks")
        self.assertEqual(example_problem(item, allow_qualitative=True), "")
        numeric = {**item, "answer": "28张", "checks": []}
        self.assertEqual(example_problem(numeric, allow_qualitative=True), "缺checks")

    def test_near_duplicate_knowledge_card_titles_are_detected(self):
        from src.math_material import duplicate_module_title

        accepted = {"面积单位与长方形应用", "除法试商与商不变规律"}
        self.assertEqual(duplicate_module_title("面积单位与长方形面积", accepted), "面积单位与长方形应用")
        self.assertEqual(duplicate_module_title("面积单位与四周垂下", accepted), "面积单位与长方形应用")
        self.assertEqual(duplicate_module_title("除法试商与商不变", accepted), "除法试商与商不变规律")
        self.assertIsNone(duplicate_module_title("积的位数与估算比较", accepted))

    def test_math_review_uses_fast_review_route_and_reports_batch_progress(self):
        from types import SimpleNamespace
        from src.math_material import review_math

        routes = []

        class FakeGateway:
            routing = SimpleNamespace(
                review="fast_review", material="material", quality_audit="slow_quality",
                vision_primary="vision", vision_fallback=None,
            )

            def generate_json(self, model, instructions, data, *, image_path=None):
                routes.append(model)
                ref = data["questions"][0]["ref"]
                return {"cases": [{
                    "ref": ref, "question": "计算 3×4", "student_answer": "12",
                    "status": "correct", "topic": "乘法", "answer": "12",
                    "diagnosis": "", "steps": ["3×4=12"], "check": "12÷3=4",
                    "checks": calculation("3*4", 12),
                }], "image_review_refs": []}

        recognized = [{"file": "a.jpg", "image_hash": "h", "parsed": {"questions": [{
            "question_id": "1", "question_text": "计算 3×4", "student_answer_raw": "12",
            "evidence_status": "clear",
        }]}}]
        task = {"task_id": "task-test", "grade": "四年级", "subject": "数学", "source_folder": "/tmp"}
        with patch("src.math_material.application_logger.info") as log_info:
            questions, cases = review_math(FakeGateway(), task, recognized)
        self.assertEqual(len(questions), 1)
        self.assertTrue(cases)
        self.assertEqual(set(routes), {"fast_review"})
        self.assertTrue(any(
            call.args and "数学分批复核进度" in call.args[0] for call in log_info.call_args_list
        ))

    def test_simple_arithmetic_solver_handles_single_operation_items(self):
        from src.math_rules import solve_recognized
        case, = solve_recognized("25+66=", "911")
        self.assertEqual((case["status"], case["answer"]), ("incorrect", "91"))
        case, = solve_recognized("490÷5（90 98）", "90")
        self.assertEqual((case["status"], case["answer"]), ("incorrect", "98"))
        case, = solve_recognized("524÷2（212 262）", "262")
        self.assertEqual((case["status"], case["answer"]), ("correct", "262"))

    def test_grouped_math_question_is_split_without_swallowing_wrong_item(self):
        from src.math_material import MathQuestion, _expand_grouped_math_questions
        grouped = MathQuestion(
            "Q001", "数学.jpg", "h", 1, "一", "14×7=____  270÷9=____  25+66=____  3×23=____",
            "14×7=98；270÷9=30；25+66=911；3×23=69", "clear", "", [],
            teacher_mark="incorrect",
            marking_evidence="25+66=911处有红色长斜线划过答案；其余算式旁有红色勾。",
        )
        expanded = _expand_grouped_math_questions([grouped])
        self.assertEqual(len(expanded), 4)
        target = [item for item in expanded if item.question == "25+66="][0]
        self.assertEqual(target.student_answer, "911")
        self.assertEqual(target.teacher_mark, "incorrect")
        self.assertTrue(all(item.teacher_mark == "correct" for item in expanded if item.question != "25+66="))

    def test_collect_questions_carries_diagram_description(self):
        from src.math_material import collect_questions
        question, = collect_questions([{
            "file": "数学.jpg", "image_hash": "h",
            "parsed": {"questions": [{
                "question_id": "五、1",
                "question_text": "如果树高369厘米，那么小象有多高？",
                "diagram_description": "树高369厘米；长颈鹿头顶比树顶高72厘米；小象头顶比长颈鹿头顶低205厘米。",
                "student_answer_raw": "205-72=133", "teacher_mark": "incorrect",
                "evidence_status": "clear",
            }]},
        }])
        self.assertIn("长颈鹿头顶比树顶高72厘米", question.model_data()["diagram"])

    def test_word_problem_rule_checks_feasibility_and_rounding(self):
        case, = solve_recognized(
            "一本书384页。小明每天读14～18页，还剩6页，最少已经看了多少天？",
            "384−6=378，378÷14=27（天）",
        )
        self.assertEqual((case["status"], case["answer"]), ("incorrect", "21天"))
        case, = solve_recognized(
            "一本书387页。小明每天读14～18页，还剩6页，最少已经看了多少天？", "21天",
        )
        self.assertEqual(case["answer"], "22天")
        self.assertEqual(solve_recognized("一本书8页。每天读4～5页，还剩1页。最少读多少天？", "2天"), [])

    def test_conflicting_vision_marks_do_not_force_uncertain(self):
        question = MathQuestion(
            "Q001", "应用题.jpg", "hash", 1, "1", "如果树高369厘米，那么小象有多高？",
            "205-72=133(cm)", "clear", "", [],
            teacher_mark="incorrect", marking_evidence="算式右侧有红色叉号。",
        )
        case = parse_case({
            "status": "incorrect", "topic": "高度差", "answer": "236厘米",
            "student_answer": "205-72=133(cm)", "teacher_mark": "correct",
            "diagnosis": "长颈鹿高369+72=441厘米，小象高441-205=236厘米。",
            "steps": ["369+72=441", "441-205=236"], "check": "236+205=441",
        }, question, image_reviewed=True)
        self.assertEqual(case.mark, "unknown")
        self.assertEqual(case.status, "incorrect")
        case.id = "Q001-1"
        row, = question_records({"task_id": "test", "grade": "三年级"}, [question], [case])
        self.assertEqual(row.answer_status, "incorrect")

    def test_disputed_mark_does_not_count_as_confirmed_error(self):
        question = MathQuestion(
            "Q001", "应用题.jpg", "hash", 1, "1", "最少读多少天？",
            "27天", "clear", "", ["378÷14=27"],
        )
        case = parse_case({
            "status": "incorrect", "topic": "最少天数", "answer": "21天",
            "student_answer": "27天", "teacher_mark": "correct",
            "diagnosis": "把每天的页数用成最小值。", "steps": ["378÷18=21"],
            "check": "21×18=378", "checks": calculation("378/18", 21),
        }, question, image_reviewed=True)
        case.id = "Q001-1"
        row, = question_records({"task_id": "test", "grade": "四年级"}, [question], [case])
        self.assertTrue(case.conflict)
        self.assertEqual(row.answer_status, "uncertain")
        self.assertEqual(row.correct_answer, "21天")
        self.assertIn("与独立解题不一致", row.uncertainty_reason)
