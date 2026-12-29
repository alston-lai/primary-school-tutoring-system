import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import premium_html
from src.db import Database
from src.document import generate_pdf, is_pdf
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
            for i in range(1, data["requested_modules"] + 1):
                mods.append({
                    "title": f"模块{i}", "idea": "核心方法", "bullets": ["规则一", "规则二", "规则三", "规则四"],
                    "table": {"headers": ["项目", "正确", "错误"], "rows": [["甲", "对", "错"], ["乙", "对", "错"]]},
                    "examples": [{"title": f"针对性例题 {i}.1", "q": f"例题题干{i}a", "hint": "提示", "a": "解答"},
                                 {"title": f"针对性例题 {i}.2", "q": f"例题题干{i}b", "hint": "提示", "a": "解答"}],
                })
            return {"modules": mods}
        if "分层练习" in instructions:
            out = {}
            for level, count in data["missing_counts"].items():
                if not count:
                    continue
                out[level] = {"sections": [{"heading": "一、基础题", "items": [
                    {"q": f"{level}新题{i}", "lines": 0 if i % 2 else 1, "answer": f"答案{i}", "explanation": "思路"}
                    for i in range(1, count + 1)
                ]}]}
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
        # review + core + modules + 2 batched audits(errors/examples) + practice + audit(practice)
        self.assertEqual(len(gateway.calls), 7)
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

    def test_audit_rejections_remove_bad_items(self):
        class RejectOne(FakeLanguageGateway):
            def generate_json(self, model, instructions, data, *, image_path=None):
                result = super().generate_json(model, instructions, data, image_path=image_path)
                if "审校" in instructions and "rejected" in instructions:
                    first = data["items"][0]["id"]
                    return {"checked": [x["id"] for x in data["items"]], "rejected": [{"id": first, "reason": "test"}]}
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
