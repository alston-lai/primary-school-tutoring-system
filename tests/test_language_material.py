import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import premium_html
from src.db import Database
from src.document import generate_docx, generate_pdf, is_docx, is_pdf
from src.experience_store import ExperienceStore
from src.language_material import compile_language_pipeline
from src.model_config import ModelConfigStore


class FakeLanguageGateway:
    """Deterministic stand-in for company models; exercises the real pipeline."""

    def __init__(self):
        self.routing = ModelConfigStore().load()[2]
        self.calls = []

    def generate_json(self, model, instructions, data, *, image_path=None):
        self.calls.append((model, instructions, image_path, data))
        if "先独立作答，再逐项比对" in instructions:
            cases = []
            for i, q in enumerate(data["questions"][:5]):
                incorrect = i < 4
                cases.append({
                    "ref": q["ref"], "part": "", "headline": f"错题{i + 1}" if incorrect else "",
                    "label": "错因·知识点" if incorrect else "",
                    "question": q["question"], "student_answer": q["student_answer"] or "错答",
                    "status": "incorrect" if incorrect else "correct",
                    "topic": "一般现在时" if incorrect else "一般疑问句",
                    "answer": "正确答案", "diagnosis": "原因说明" if incorrect else "作答清楚",
                    "steps": ["第一步", "第二步"], "check": "检查方法", "evidence": "卷面",
                    "teacher_mark": "incorrect" if incorrect else "correct",
                    "teacher_correction": None, "uncertainty": "",
                })
            return {"cases": cases, "image_review_refs": []}
        if "本周概况" in instructions:
            return {
                "tagline": "查形式　·　读语境　·　写完整", "subtitle": "把细节做稳",
                "overview": "本周基础不错，继续努力。",
                "strengths": [{"ref": "Q005-1", "title": "稳定", "text": "正确完成相关题。"}],
                "weak_points": [
                    {"point": "基础", "evidence": "错题", "reason": "漏步骤", "action": "重做"},
                    {"point": "表达", "evidence": "错题", "reason": "不完整", "action": "补全"},
                    {"point": "标点", "evidence": "错题", "reason": "漏写", "action": "检查"},
                ],
                "goals": ["目标一", "目标二", "目标三"],
                "errors": [{"ref": f"Q00{i}-1", "headline": f"错题{i}", "label": "错因", "tag": "来源｜题型｜错因"} for i in range(1, 5)],
                "study_intro": ["建议一", "建议二"],
                "study_rounds": [["第一次", "先重做Q001-1，再完成任务一", "25 分钟", "□"], ["第二次", "任务二", "25 分钟", "□"], ["第三次", "任务三", "30 分钟", "□"]],
                "habits": [["习惯一", "做法"], ["习惯二", "做法"]],
                "media_title": "不附临时搜索链接｜说明", "media": ["资源一", "资源二"],
                "challenge": ["周末微项目｜名称", "做法", "展示"],
                "parent_intro": ["家长说明"],
                "parent_plan": [["第一次", "25 分钟", "听讲"], ["第二次", "25 分钟", "练习"], ["第三次", "30 分钟", "挑战"]],
                "parent_checklist": ["检查一", "检查二"],
                "parent_week": [["当天", "订正"], ["隔一天", "重做"]],
                "parent_quote_title": "标题", "parent_quote": ["家长话一", "家长话二"],
            }
        if "知识点梳理" in instructions:
            mods = []
            requested_max = data.get("requested_modules_max", data.get("requested_modules", 1))
            required = data.get("required_case_refs") or [f"Q{i:03d}-1" for i in range(1, requested_max + 1)]
            for i in range(1, requested_max + 1):
                ref = required[(i - 1) % len(required)]
                mods.append({
                    "title": f"模块{i}", "idea": "核心方法", "bullets": ["规则一", "规则二", "规则三", "规则四"],
                    "refs": [ref],
                    "case_coverage": [{"ref": ref, "topic": "核心考点",
                                       "method": f"针对{ref}的操作步骤与易错提醒。"}],
                    "table": {"headers": ["项目", "正确", "错误"], "rows": [["甲", "对", "错"], ["乙", "对", "错"]]},
                    "examples": [{"title": f"针对性例题 {i}.1", "q": f"例题题干{i}a", "hint": "提示", "a": "解答"},
                                 {"title": f"针对性例题 {i}.2", "q": f"例题题干{i}b", "hint": "提示", "a": "解答"}],
                })
            return {"modules": mods}
        if "分层练习" in instructions:
            manual_refs = [
                str(item.get("ref")) for item in (data.get("manual_review_targets") or [])
                if isinstance(item, dict) and item.get("ref")
            ]
            out = {}
            for level, count in data["missing_counts"].items():
                if not count:
                    continue
                items = []
                for i in range(1, count + 1):
                    module_number = (i - 1) % len(data["modules"]) + 1
                    allowed = data["modules"][module_number - 1].get("case_refs") or ["Q001-1"]
                    case_refs = list(dict.fromkeys([*allowed[:1], *manual_refs]))
                    items.append({
                        "q": f"{level}新题{i}", "lines": 0 if i % 2 else 1, "answer": f"答案{i}",
                        "explanation": "思路", "module": module_number,
                        "case_refs": case_refs,
                    })
                out[level] = {"sections": [{"heading": "一、基础题", "items": items}]}
            return out
        if "审校" in instructions and "rejected" in instructions:
            return {"checked": [x["id"] for x in data["items"]], "rejected": []}
        raise RuntimeError("unexpected prompt: " + instructions[:80])


def recognized_fixture():
    rec = []
    for i in range(1, 6):
        rec.append({"file": f"p{i}.jpg", "image_hash": f"h{i}", "parsed": {
            "page_title": f"第{i}单元", "questions": [{
                "question_id": str(i), "question_text": f"题目{i}",
                "student_answer_raw": "对答" if i == 5 else "错答", "evidence_status": "clear",
            }],
        }})
    return rec


class LanguageMaterialTest(unittest.TestCase):
    def test_near_duplicate_knowledge_titles_merge_across_subjects(self):
        from src.language_material import _near_duplicate_module

        self.assertTrue(_near_duplicate_module("面积单位与长方形应用", "面积单位与四周垂下"))
        self.assertTrue(_near_duplicate_module("除法试商与商不变规律", "除法试商与商不变"))
        self.assertFalse(_near_duplicate_module("积的位数与估算比较", "数量关系与优化组合"))

    def test_regular_language_workflow_keeps_full_sections_across_grades(self):
        for grade in ("一年级", "二年级", "三年级", "四年级", "五年级", "六年级"):
            for subject in ("语文", "英语"):
                task = {"task_id": f"task-{grade}-{subject}", "subject": subject,
                        "grade": grade, "source_date": "12 月 29 日",
                        "source_folder": "/tmp", "student_id": "S001"}
                with self.subTest(grade=grade, subject=subject):
                    _, material = compile_language_pipeline(
                        FakeLanguageGateway(), task, recognized_fixture(), [],
                    )
                    self.assertEqual(len(material.premium["errors"]), 4)
                    self.assertEqual(len(material.premium["modules"]), 4)
                    self.assertTrue(all("对应知识点" in section["heading"]
                                        for tier in material.premium["practice"]["tiers"]
                                        for section in tier["sections"]))

    def test_manual_document_builds_full_language_guides_for_both_subjects(self):
        for subject in ("语文", "英语"):
            task = {"task_id": "task-manual", "subject": subject, "grade": "四年级",
                    "source_date": "12 月 29 日", "source_folder": "/tmp", "student_id": "S001",
                    "_manual_review_document": {"source": "人工核查.log", "subject": subject,
                        "grade": "四年级", "images": [{"image": "作业.jpg", "image_hash": "h1",
                            "questions": [{"question_id": "二-1", "section_title": "二、填空",
                                "question_text": "根据题意填写答案。", "student_answer_raw": "错答",
                                "teacher_mark": "incorrect", "topic_inferred": False,
                                "human_review": {"status": "incorrect", "topic": "题目要求与表达",
                                    "answer": "标准答案", "diagnosis": "没有按要求完整作答。",
                                    "steps": ["先圈出要求。", "逐项完成。"],
                                    "check": "逐项核对要求。",
                                    "source_label": "作业.jpg·二、填空：第1题"}}]}]}}
            recognized = [{"file": "作业.jpg", "image_hash": "h1", "parsed": {"questions": [
                {"question_id": "二-1", "section_title": "二、填空",
                 "question_text": "根据题意填写答案。", "student_answer_raw": "错答",
                 "teacher_mark": "incorrect", "evidence_status": "clear"},
            ]}}]
            with self.subTest(subject=subject):
                records, material = compile_language_pipeline(
                    FakeLanguageGateway(), task, recognized, [],
                )
                self.assertEqual(len(records), 1)
                self.assertEqual(len(material.premium["errors"]), 1)
                self.assertEqual(len(material.premium["modules"]), 1)
                self.assertEqual(material.premium["manual_review"], [])
                self.assertTrue(all("对应知识点" in sec["heading"]
                                    for tier in material.premium["practice"]["tiers"]
                                    for sec in tier["sections"]))

    def test_english_pipeline_produces_premium_pdf_and_all_sections(self):
        gateway = FakeLanguageGateway()
        task = {"task_id": "task-test", "subject": "英语", "grade": "三年级", "source_date": "12 月 25 日", "source_folder": "/tmp", "student_id": "S002"}
        records, material = compile_language_pipeline(gateway, task, recognized_fixture(), [])
        self.assertEqual(len(records), 5)
        self.assertTrue(material.premium)
        self.assertEqual(len(material.premium["errors"]), 4)
        self.assertGreaterEqual(len(material.premium["modules"]), 3)
        self.assertEqual(len(material.premium["practice"]["tiers"]), 3)
        self.assertTrue(all(row["title"] for row in material.premium["answers"]))
        self.assertNotIn("Q001", str(material.premium["errors"]))
        # review + core + modules + batched audits(errors/examples/modules) + practice + audit(practice)
        self.assertEqual(len(gateway.calls), 8)
        with tempfile.TemporaryDirectory() as tmp:
            preview = Path(tmp) / "preview.html"
            premium_html.render(material.premium, preview)
            text = preview.read_text(encoding="utf-8")
            for expected in ("周末辅导教材", "分层练习", "参考答案", "错题精讲", "给家长的使用说明", "不附临时搜索链接", "错题01"):
                self.assertIn(expected, text)
            self.assertNotRegex(text, r"Q\d{3}(?:-\d+)?")
            preview.unlink()
            output = Path(tmp) / "周末补习教材_三年级_英语_个性化.pdf"
            generated = generate_pdf(material, output)
            self.assertTrue(is_pdf(generated))
            self.assertGreater(generated.stat().st_size, 10_000)
            self.assertFalse(list(Path(tmp).glob("*.docx")))
            self.assertFalse(list(Path(tmp).glob(".premium-*.html")))
            self.assertFalse(list(Path(tmp).glob(".pdf-work-*")))
            docx_output = Path(tmp) / "周末补习教材_三年级_英语_个性化.docx"
            generated_docx = generate_docx(material, docx_output)
            self.assertTrue(is_docx(generated_docx))
            self.assertGreater(generated_docx.stat().st_size, 10_000)
            self.assertFalse(list(Path(tmp).glob(".docx-work-*")))
            self.assertFalse(list(Path(tmp).glob(f".premium-{docx_output.stem}.html")))

    def test_audit_rejections_remove_bad_items(self):
        class RejectOne(FakeLanguageGateway):
            def generate_json(self, model, instructions, data, *, image_path=None):
                result = super().generate_json(model, instructions, data, image_path=image_path)
                if "审校" in instructions and "rejected" in instructions:
                    ids = [x["id"] for x in data["items"]]
                    rejected = [{"id": "错题01", "reason": "test"}] if "错题01" in ids else []
                    return {"checked": ids, "rejected": rejected}
                return result
        gateway = RejectOne()
        task = {"task_id": "task-test", "subject": "语文", "grade": "四年级", "source_date": "12 月 25 日", "source_folder": "/tmp", "student_id": "S001"}
        _records, material = compile_language_pipeline(gateway, task, recognized_fixture(), [])
        self.assertEqual(len(material.premium["errors"]), 3)
        self.assertTrue(Path(__file__).resolve().parent.parent.joinpath("config/models.yaml").is_file())

    def test_audit_rejection_repairs_error_card_and_reaudits(self):
        class RepairOne(FakeLanguageGateway):
            def generate_json(self, model, instructions, data, *, image_path=None):
                if "修订老师" in instructions:
                    self.calls.append((model, instructions, image_path, data))
                    return {
                        "errors": [{
                            "id": "错题01", "answer": "修订答案",
                            "diagnosis": "修订解析：逐项排除错误项并说明理由。",
                            "steps": ["独立判断", "逐项核对"], "check": "回原文核对",
                        }],
                        "examples": [],
                    }
                if "审校" in instructions and "rejected" in instructions:
                    items = data.get("items") or []
                    if len(items) > 1 and any(str(x.get("id", "")).startswith("错题") for x in items):
                        return {
                            "checked": [x["id"] for x in items],
                            "rejected": [{"id": "错题01", "reason": "解析搭配不成立"}],
                        }
                return super().generate_json(model, instructions, data, image_path=image_path)

        gateway = RepairOne()
        task = {"task_id": "task-test", "subject": "语文", "grade": "四年级", "source_date": "12 月 25 日", "source_folder": "/tmp", "student_id": "S001"}
        _records, material = compile_language_pipeline(gateway, task, recognized_fixture(), [])
        self.assertEqual(len(material.premium["errors"]), 4)
        self.assertIn("修订解析", material.premium["errors"][0]["diagnosis"])
        self.assertTrue(any("修订老师" in call[1] for call in gateway.calls))

    def test_all_models_fail_without_publishing_partial_material(self):
        class UnavailableGateway(FakeLanguageGateway):
            def __init__(self):
                super().__init__()
                self.core_models = []

            def generate_json(self, model, instructions, data, *, image_path=None):
                if "先独立作答，再逐项比对" in instructions:
                    return super().generate_json(model, instructions, data, image_path=image_path)
                if "本周概况" in instructions:
                    self.core_models.append(model)
                raise RuntimeError("model down")

        gateway = UnavailableGateway()
        task = {"task_id": "task-fail", "subject": "语文", "grade": "四年级",
                "source_date": "12 月 29 日", "source_folder": "/tmp", "student_id": "S001"}
        with self.assertRaisesRegex(ValueError, "未通过质量校验"):
            compile_language_pipeline(gateway, task, recognized_fixture(), [])
        core_models = gateway.core_models
        routing = gateway.routing
        self.assertEqual(core_models, [
            routing.material, routing.material,
            routing.material_fallback, routing.material_fallback,
            routing.last_resort, routing.last_resort,
        ])

    def test_invalid_content_escalates_to_paid_fallback(self):
        class QualityGateway(FakeLanguageGateway):
            def __init__(self):
                super().__init__()
                self.core_models = []

            def generate_json(self, model, instructions, data, *, image_path=None):
                if "本周概况" in instructions:
                    self.core_models.append(model)
                    if model != self.routing.last_resort:
                        return {}
                return super().generate_json(model, instructions, data, image_path=image_path)

        gateway = QualityGateway()
        task = {"task_id": "task-escalate", "subject": "语文", "grade": "四年级",
                "source_date": "12 月 29 日", "source_folder": "/tmp", "student_id": "S001"}
        _records, material = compile_language_pipeline(gateway, task, recognized_fixture(), [])
        routing = gateway.routing
        self.assertEqual(gateway.core_models, [
            routing.material, routing.material,
            routing.material_fallback, routing.material_fallback,
            routing.last_resort,
        ])
        self.assertEqual(len(material.premium["errors"]), 4)

    def test_pipeline_records_and_reuses_experience_exemplars(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ExperienceStore(Path(tmp) / "experience.db")
            task = {"task_id": "task-exp-1", "subject": "语文", "grade": "四年级",
                    "source_date": "12 月 25 日", "source_folder": "/tmp", "student_id": "S001"}
            first = FakeLanguageGateway()
            compile_language_pipeline(first, task, recognized_fixture(), [], experience_store=store)
            self.assertEqual(store.stats("语文")["exemplar"], 4)
            store.publish_task_experiences("task-exp-1")

            second = FakeLanguageGateway()
            compile_language_pipeline(second, task, recognized_fixture(), [], experience_store=store)
            review_calls = [call for call in second.calls if "先独立作答，再逐项比对" in call[1]]
            self.assertTrue(review_calls)
            self.assertIn("历史解析范例", review_calls[0][1])


if __name__ == "__main__":
    unittest.main()
