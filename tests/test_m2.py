import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from src.db import Database
from src.image_processing import generate_preprocessed_copy
from src.model_config import ModelConfigStore, vision_config_fingerprint
from src.model_gateway import (
    VISION_PROMPT_VERSION,
    VISION_SCHEMA_VERSION,
    ModelGateway,
    extract_json,
)
from src.recognition_cache import RecognitionCache
from src.verifier import (
    calculate_cropped_rectangle,
    calculate_expression,
    verify_answer,
)


class M2Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "learning.db")
        self.db.initialize()

    def tearDown(self):
        self.temp.cleanup()

    def test_model_config_loads_existing_providers(self):
        config = ModelConfigStore(
            Path(__file__).resolve().parent.parent / "config" / "models.yaml"
        )
        providers, models, routing = config.load()
        self.assertIn("luxsan", providers)
        self.assertIn("gpustack", providers)
        self.assertIn("qwen35_luxsan", models)
        self.assertIn("deepseek_flash_gpustack", models)
        # 四个公司模型全部可加载（Luxbuddy_Qwen3.8 与 Qwen3.5-397 同后端，已移除），
        # 默认路由器依据公司模型测试选择。
        self.assertEqual(
            {model.model_id for model in models.values()},
            {"Luxbuddy_Qwen3.5-397", "Luxbuddy_DPV4-Flash",
             "deepseek-v4-flash-0731", "Qwen3.8-27B-FP8", "deepseek-flash"},
        )
        self.assertEqual(routing.vision_primary, "deepseek_flash_gpustack")
        self.assertEqual(routing.audit, "deepseek_flash_gpustack")
        self.assertEqual(routing.quality_audit, "qwen35_luxsan")
        # material / practice 的备用必须是独立后端的 27B-FP8，不能是与审校同后端的 Qwen3.8。
        self.assertEqual(routing.material_fallback, "qwen27_gpustack")
        self.assertEqual(routing.practice_fallback, "qwen27_gpustack")
        # quality_audit 的备用也不能是生成主模型 deepseek_flash_gpustack，否则降级后独立审校失效。
        self.assertEqual(routing.quality_audit_fallback, "qwen27_gpustack")
        self.assertNotEqual(routing.quality_audit_fallback, routing.material)
        self.assertNotEqual(routing.quality_audit_fallback, routing.practice)
        self.assertNotEqual(routing.quality_audit_fallback, routing.quality_audit)
        self.assertNotIn("vision", models["dpv4_luxsan"].capabilities)
        # 付费 DeepSeek 只能出现在最后兜底位，且显式使用 High 档。
        paid = models["deepseek_private_high"]
        self.assertTrue(paid.paid_fallback)
        self.assertEqual(paid.model_id, "deepseek-flash")
        self.assertEqual(paid.reasoning_effort, "high")
        self.assertEqual(routing.last_resort, "deepseek_private_high")
        for role in ("vision_primary", "vision_fallback", "material", "material_fallback",
                     "review", "review_fallback", "practice", "practice_fallback",
                     "audit", "audit_fallback", "quality_audit", "quality_audit_fallback"):
            self.assertNotEqual(getattr(routing, role), "deepseek_private_high", role)

    def test_extract_json_rejects_explanation_only(self):
        self.assertIsNone(extract_json("识别完成"))
        parsed = extract_json('说明{"questions":[]}')
        self.assertEqual(parsed, {"questions": []})

    def test_vision_cache_key_depends_on_vision_settings_and_prompt(self):
        providers, models, routing = ModelConfigStore().load()
        model = models[routing.vision_primary]
        provider = providers[model.provider]
        key = vision_config_fingerprint(provider, model, "数学")
        self.assertEqual(key, vision_config_fingerprint(provider, model, "语文"))
        self.assertNotEqual(key, vision_config_fingerprint(provider, model, "英语"))
        self.assertNotEqual(key, vision_config_fingerprint(provider, replace(model, max_tokens=1024), "数学"))

    def test_basic_arithmetic_verification(self):
        self.assertEqual(str(calculate_expression("3.6×2.5")), "9.00")
        result = verify_answer("9.0", "3.6×2.5")
        self.assertEqual(result["answer_status"], "correct")
        self.assertEqual(result["verified_correct_answer"], "9")

    def test_cropped_rectangle(self):
        result = calculate_cropped_rectangle("15", "9", "2", "3")
        self.assertEqual(str(result["area"]), "129")
        self.assertEqual(str(result["perimeter"]), "48")

    def test_preprocessing_keeps_original_and_creates_copy(self):
        source = Path(self.temp.name) / "source.jpg"
        source.write_bytes(b"\xff\xd8\xff\xd9")
        destination = Path(self.temp.name) / "copy.jpg"
        metadata = generate_preprocessed_copy(source, destination)
        self.assertEqual(source.read_bytes(), b"\xff\xd8\xff\xd9")
        self.assertTrue(destination.exists())
        self.assertIn(metadata["preprocessing_version"], {"image-v1", "original-fallback"})

    def test_json_parse_failure_triggers_fallback(self):
        gateway = ModelGateway(
            ModelConfigStore(
                Path(__file__).resolve().parent.parent / "config" / "models.yaml"
            )
        )
        calls = {"count": 0}

        def mock_post(provider, model, content, timeout=None):
            calls["count"] += 1
            if calls["count"] == 1:
                return {"content": "{truncated", "latency_seconds": 1}
            return {
                "content": '{"questions":[],"unrecognized_content":[],"overall_confidence":1}',
                "latency_seconds": 1,
            }

        gateway._post = mock_post
        source = Path(self.temp.name) / "source.png"
        source.write_bytes(b"png")
        response = gateway.recognize_image(source)
        self.assertEqual(calls["count"], 2)
        self.assertTrue(response["fallback_used"])
        self.assertEqual(response["parsed"]["questions"], [])

    def test_recognition_cache_reuses_uncertain_result(self):
        cache = RecognitionCache(self.db)
        image_hash = hashlib.sha256(b"image").hexdigest()
        parsed = {
            "questions": [
                {
                    "question_id": "17",
                    "evidence_status": "blurred",
                    "uncertainty_reason": "数字潦草",
                }
            ]
        }
        cache.put(
            image_hash=image_hash,
            preprocessing_version="image-v1",
            model_id="Luxbuddy_Qwen3.5-397",
            model_config_hash="config-hash",
            prompt_version=VISION_PROMPT_VERSION,
            schema_version=VISION_SCHEMA_VERSION,
            recognition_status="success",
            parsed=parsed,
            evidence_status="blurred",
            verification_status="unverified",
        )
        reused = cache.get(
            image_hash=image_hash,
            preprocessing_version="image-v1",
            model_id="Luxbuddy_Qwen3.5-397",
            model_config_hash="config-hash",
            prompt_version=VISION_PROMPT_VERSION,
            schema_version=VISION_SCHEMA_VERSION,
        )
        self.assertEqual(reused, parsed)


if __name__ == "__main__":
    unittest.main()
