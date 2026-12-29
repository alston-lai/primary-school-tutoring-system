import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.db import Database
from src.model_config import ModelConfigStore, ModelRouting
from src.model_gateway import ModelGateway, ModelGatewayError


def paid_fallback_yaml(tmp: str) -> tuple[Path, Path]:
    key_file = Path(tmp) / "deepseek.key"
    key_file.write_text("unit-test-fake-key\n", encoding="utf-8")
    key_file.chmod(0o600)
    path = Path(tmp) / "models.yaml"
    path.write_text(
        f"""
providers:
  luxsan:
    name: 公司Luxsan
    base_url: http://example.invalid/lux/v1
    api_key_env: TEST_LUX_KEY
  gpustack:
    name: 公司GPUStack
    base_url: http://example.invalid/gpu/v1
    api_key_env: TEST_GPU_KEY
  deepseek_private:
    name: 付费兜底
    base_url: http://example.invalid/paid/v1
    api_key_env: TEST_PAID_KEY
    api_key_file: {key_file}
models:
  qwen35_luxsan:
    provider: luxsan
    model_id: Luxbuddy_Qwen3.5-397
    capabilities: [chat, structured_output]
  deepseek_flash_gpustack:
    provider: gpustack
    model_id: deepseek-v4-flash-0731
    capabilities: [chat, structured_output]
  deepseek_private_high:
    provider: deepseek_private
    model_id: deepseek-flash
    display_name: DeepSeek V4.1 Flash 1214 Private High
    capabilities: [chat, vision, structured_output]
    paid_fallback: true
    reasoning_effort: high
    max_tokens: 16384
routing:
  vision_primary: qwen35_luxsan
  vision_fallback: deepseek_flash_gpustack
  material: qwen35_luxsan
  material_fallback: deepseek_flash_gpustack
  review: qwen35_luxsan
  review_fallback: deepseek_flash_gpustack
  practice: qwen35_luxsan
  practice_fallback: deepseek_flash_gpustack
  audit: qwen35_luxsan
  audit_fallback: deepseek_flash_gpustack
  quality_audit: qwen35_luxsan
  quality_audit_fallback: deepseek_flash_gpustack
  last_resort: deepseek_private_high
""", encoding="utf-8")
    return path, key_file


class CompanyModelsAndUsageTest(unittest.TestCase):
    def test_only_five_company_models_are_loaded_and_private_is_filtered(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "models.yaml"
            path.write_text(
                """
providers:
  luxsan:
    name: 公司Luxsan
    base_url: http://example.invalid/llm/v1
    api_key_env: LUXSAN_API_KEY
  gpustack:
    name: 公司GPUStack
    base_url: http://example.invalid/gpu/v1
    api_key_env: GPUSTACK_API_KEY
  private_deepseek:
    name: 付费Private
    base_url: http://example.invalid/private/v1
    api_key_env: PRIVATE_KEY
models:
  qwen35_luxsan:
    provider: luxsan
    model_id: Luxbuddy_Qwen3.5-397
    capabilities: [chat, vision, structured_output]
  deepseek_flash_gpustack:
    provider: gpustack
    model_id: deepseek-v4-flash-0731
    capabilities: [chat, vision, structured_output]
  private_deepseek:
    provider: private_deepseek
    model_id: deepseek-chat
    capabilities: [chat, vision]
routing:
  vision_primary: deepseek_flash_gpustack
  vision_fallback: qwen35_luxsan
  material: deepseek_flash_gpustack
  review: deepseek_flash_gpustack
  audit: qwen35_luxsan
""", encoding="utf-8")
            providers, models, routing = ModelConfigStore(path).load()
            self.assertEqual(set(providers), {"luxsan", "gpustack"})
            self.assertEqual(set(models), {"qwen35_luxsan", "deepseek_flash_gpustack"})
            self.assertNotIn("private_deepseek", models)
            self.assertEqual(routing.audit, "qwen35_luxsan")
            with self.assertRaises(ValueError):
                ModelConfigStore(path).save_model(
                    "paid", provider="luxsan", model_id="deepseek-chat",
                    capabilities=["chat"], enabled=True, temperature=0.1,
                    max_tokens=1000, timeout_seconds=60,
                )

    def test_route_pointing_to_private_provider_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "models.yaml"
            path.write_text(
                """
providers:
  private_deepseek:
    name: 付费Private
    base_url: http://example.invalid
    api_key_env: PRIVATE_KEY
models: {}
routing:
  vision_primary: private_model
  vision_fallback: null
  material: null
  review: null
""", encoding="utf-8")
            with self.assertRaises(ValueError):
                ModelConfigStore(path).load()

    def test_usage_logging_and_token_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "test.db")
            db.initialize()
            gateway = ModelGateway()
            gateway.set_usage_sink(db.record_model_usage)
            # create a task row so the usage log foreign key can be satisfied
            from src.tasks import TaskRuntime
            image = Path(tmp) / "homework.jpg"
            image.write_bytes(b"fixture")
            task_id, _ = TaskRuntime(db).create_task(
                student_id="S001", grade_profile_id="G4", grade="四年级", subject="数学",
                source_date="12 月 25 日", source_folder=tmp, source_files=[image],
            )
            gateway.begin_task(task_id, token_limit=1000)
            provider, model = gateway.get_model(gateway.routing.material)
            gateway._record_usage(
                provider, model, stage="material", latency=1.2, prompt_tokens=200,
                completion_tokens=300, total_tokens=500, finish_reason="stop",
                raw_hash="a" * 64,
            )
            usage = db.usage_for_task(task_id)
            self.assertEqual(usage["calls"], 1)
            self.assertEqual(usage["total_tokens"], 500)
            self.assertEqual(usage["by_step"][0]["step"], "material")
            # second call would cross the 80% threshold; exceeding the budget raises.
            gateway._record_usage(provider, model, stage="practice", latency=1.0,
                                  prompt_tokens=300, completion_tokens=300, total_tokens=600,
                                  finish_reason="stop", raw_hash="b" * 64)
            with self.assertRaises(ModelGatewayError):
                gateway._before_request(provider, model, "practice")

    def test_paid_deepseek_is_third_fallback_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, key_file = paid_fallback_yaml(tmp)
            store = ModelConfigStore(path)
            providers, models, routing = store.load()
            self.assertEqual(routing.last_resort, "deepseek_private_high")
            self.assertTrue(models["deepseek_private_high"].paid_fallback)
            self.assertEqual(models["deepseek_private_high"].reasoning_effort, "high")
            self.assertEqual(store.resolve_api_key(providers["deepseek_private"]), "unit-test-fake-key")
            gateway = ModelGateway(store)
            called = []

            def fake_post(provider, model, content, timeout=None, *, json_mode=False):
                called.append(model.model_id)
                if model.model_id != "deepseek-flash":
                    raise ModelGatewayError("company model unavailable")
                return {"content": '{"ok": true}', "finish_reason": "stop", "latency_seconds": 0.1,
                        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

            gateway._post = fake_post
            result = gateway.generate_json("qwen35_luxsan", "只返回JSON", {"probe": True})
            self.assertEqual(result, {"ok": True})
            self.assertEqual(called, ["Luxbuddy_Qwen3.5-397", "deepseek-v4-flash-0731", "deepseek-flash"])

            called.clear()
            def fake_primary_ok(provider, model, content, timeout=None, *, json_mode=False):
                called.append(model.model_id)
                return {"content": '{"ok": true}', "finish_reason": "stop", "latency_seconds": 0.1,
                        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            gateway._post = fake_primary_ok
            gateway.generate_json("qwen35_luxsan", "只返回JSON", {"probe": True})
            self.assertEqual(called, ["Luxbuddy_Qwen3.5-397"])

    def test_configured_company_models_are_unlimited_and_paid_model_has_larger_cap(self):
        store = ModelConfigStore(Path(__file__).resolve().parent.parent / "config" / "models.yaml")
        _providers, models, routing = store.load()
        for name in ("qwen35_luxsan", "qwen38_luxsan", "dpv4_luxsan",
                     "deepseek_flash_gpustack", "qwen27_gpustack"):
            self.assertIsNone(models[name].max_tokens, name)
        self.assertEqual(models["deepseek_private_high"].max_tokens, 32768)
        self.assertEqual(routing.last_resort, "deepseek_private_high")
        self.assertIsNone(store.task_token_budget())

    def test_unlimited_model_omits_max_tokens_from_request_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = paid_fallback_yaml(tmp)
            raw = path.read_text(encoding="utf-8").replace(
                "  qwen35_luxsan:\n    provider: luxsan\n    model_id: Luxbuddy_Qwen3.5-397\n    capabilities: [chat, structured_output]",
                "  qwen35_luxsan:\n    provider: luxsan\n    model_id: Luxbuddy_Qwen3.5-397\n    capabilities: [chat, structured_output]\n    max_tokens: null",
            )
            path.write_text(raw, encoding="utf-8")
            store = ModelConfigStore(path)
            providers, models, _routing = store.load()
            self.assertIsNone(models["qwen35_luxsan"].max_tokens)
            gateway = ModelGateway(store)
            captured = {}

            class Result:
                returncode = 0
                stdout = (b'{"choices":[{"message":{"content":"{\\"ok\\": true}"},'
                          b'"finish_reason":"stop"}],"usage":{"total_tokens":5}}__HTTP_STATUS__200')
                stderr = b""

            def fake_run(command, **kwargs):
                captured["body"] = kwargs.get("input")
                return Result()

            model = models["qwen35_luxsan"]
            provider = providers[model.provider]
            with patch.dict("os.environ", {"TEST_LUX_KEY": "unit-test-key"}), \
                    patch("src.model_gateway.subprocess.run", side_effect=fake_run):
                gateway._post(provider, model, [{"type": "text", "text": "hi"}], json_mode=True)
            body = json.loads(captured["body"])
            self.assertNotIn("max_tokens", body)
            self.assertEqual(body["model"], "Luxbuddy_Qwen3.5-397")

    def test_failed_primary_is_skipped_for_rest_of_task_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = paid_fallback_yaml(tmp)
            gateway = ModelGateway(ModelConfigStore(path))
            gateway.begin_task("task-circuit-test", token_limit=100000)
            called = []

            def fake_post(provider, model, content, timeout=None, *, json_mode=False):
                called.append(model.model_id)
                if model.model_id == "Luxbuddy_Qwen3.5-397":
                    return {"content": None, "finish_reason": "length", "latency_seconds": 0.1,
                            "prompt_tokens": 10, "completion_tokens": 8192, "total_tokens": 8202}
                return {"content": '{"ok": true}', "finish_reason": "stop", "latency_seconds": 0.1,
                        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

            gateway._post = fake_post
            first = gateway.generate_json("qwen35_luxsan", "只返回JSON", {"probe": 1})
            self.assertEqual(first, {"ok": True})
            self.assertEqual(called, ["Luxbuddy_Qwen3.5-397", "deepseek-v4-flash-0731"])

            called.clear()
            second = gateway.generate_json("qwen35_luxsan", "只返回JSON", {"probe": 2})
            self.assertEqual(second, {"ok": True})
            self.assertEqual(called, ["deepseek-v4-flash-0731"])

            gateway.begin_task("task-circuit-test-2", token_limit=100000)
            called.clear()
            gateway.generate_json("qwen35_luxsan", "只返回JSON", {"probe": 3})
            self.assertEqual(called, ["Luxbuddy_Qwen3.5-397", "deepseek-v4-flash-0731"])

    def test_paid_model_cannot_be_primary_and_last_resort_must_be_paid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = paid_fallback_yaml(tmp)
            store = ModelConfigStore(path)
            with self.assertRaises(ValueError):
                store.save_routing({"material": "deepseek_private_high"})
            with self.assertRaises(ValueError):
                store.save_routing({"last_resort": "qwen35_luxsan"})
            # The original valid routing must remain untouched after rejected writes.
            _providers, models, routing = store.load()
            self.assertEqual(routing.material, "qwen35_luxsan")
            self.assertEqual(routing.last_resort, "deepseek_private_high")

    def test_stage_inference_covers_new_pipeline(self):
        self.assertEqual(ModelGateway._infer_stage("你是独立的小学审校员，检查错题"), "audit")
        self.assertEqual(ModelGateway._infer_stage("编写分层练习"), "practice")
        self.assertEqual(ModelGateway._infer_stage("编写知识点梳理与针对性例题"), "modules")
        self.assertEqual(ModelGateway._infer_stage("给孩子的本周概况和错题"), "material")
        from src.language_material import IMAGE_REVIEW_PROMPT, LANGUAGE_REVIEW_PROMPT
        self.assertEqual(ModelGateway._infer_stage(LANGUAGE_REVIEW_PROMPT), "review")
        self.assertEqual(
            ModelGateway._infer_stage(IMAGE_REVIEW_PROMPT + LANGUAGE_REVIEW_PROMPT),
            "review",
        )

    def test_transient_http_5xx_retries_fast_model_before_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _key_file = paid_fallback_yaml(tmp)
            gateway = ModelGateway(ModelConfigStore(path))
            called = []
            state = {"first": True}

            def fake_post(provider, model, content, timeout=None, *, json_mode=False):
                called.append(model.model_id)
                if state["first"]:
                    state["first"] = False
                    raise ModelGatewayError("模型请求失败 HTTP 503: temporary gateway error")
                return {"content": '{"ok": true}', "finish_reason": "stop", "latency_seconds": 0.1,
                        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

            gateway._post = fake_post
            result = gateway.generate_json("deepseek_flash_gpustack", "只返回JSON", {"probe": True})
            self.assertEqual(result, {"ok": True})
            self.assertEqual(called, ["deepseek-v4-flash-0731", "deepseek-v4-flash-0731"])

    def test_stage_timeout_caps_protect_high_volume_stages(self):
        from src.model_gateway import STAGE_TIMEOUT_CAPS
        self.assertEqual(STAGE_TIMEOUT_CAPS["vision"], 60)
        self.assertEqual(STAGE_TIMEOUT_CAPS["material"], 60)
        self.assertNotIn("audit", STAGE_TIMEOUT_CAPS)


if __name__ == "__main__":
    unittest.main()
