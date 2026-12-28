from __future__ import annotations

import os
import json
import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .config import MODEL_CONFIG_PATH


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    base_url: str
    api_key_env: str
    enabled: bool = True
    api_key_file: str | None = None


@dataclass(frozen=True)
class ModelConfig:
    name: str
    provider: str
    model_id: str
    capabilities: tuple[str, ...]
    enabled: bool
    temperature: float
    max_tokens: int | None
    timeout_seconds: int
    display_name: str = ""
    paid_fallback: bool = False
    reasoning_effort: str | None = None


COMPANY_PROVIDERS = {"luxsan", "gpustack"}
COMPANY_MODEL_IDS = {
    "Luxbuddy_Qwen3.5-397",
    "Luxbuddy_Qwen3.8",
    "Luxbuddy_DPV4-Flash",
    "deepseek-v4-flash-0731",
    "Qwen3.8-27B-FP8",
}
# 付费兜底仅允许这一个 Provider + 模型；不能作为主路由或公司备用路由。
PAID_FALLBACK_PROVIDER = "deepseek_private"
PAID_FALLBACK_MODEL_ID = "deepseek-flash"


@dataclass(frozen=True)
class ModelRouting:
    vision_primary: str | None
    vision_fallback: str | None
    material: str | None
    review: str | None
    material_fallback: str | None = None
    review_fallback: str | None = None
    practice: str | None = None
    practice_fallback: str | None = None
    audit: str | None = None
    audit_fallback: str | None = None
    quality_audit: str | None = None
    quality_audit_fallback: str | None = None
    last_resort: str | None = None

    def fallback_for(self, role_or_model: str) -> str | None:
        """Return a configured fallback only when the primary is a company model."""
        primary = getattr(self, role_or_model, None) if role_or_model in self.__dataclass_fields__ else role_or_model
        if role_or_model == "vision_primary":
            return self.vision_fallback
        if role_or_model in {"material", "review", "practice", "audit", "quality_audit"}:
            return getattr(self, role_or_model + "_fallback", None)
        return None


def vision_config_fingerprint(provider: ProviderConfig, model: ModelConfig, subject: str) -> str:
    """A text-only routing change must not invalidate image recognition."""
    identity = {
        "provider": asdict(provider), "model": asdict(model),
        "prompt": "english" if subject == "英语" else "general",
    }
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _parse_yaml(path: Path) -> dict[str, Any]:
    try:
        import yaml
    except ImportError:
        return _parse_simple_yaml(path)

    with path.open("r", encoding="utf-8") as stream:
        value = yaml.safe_load(stream) or {}
    if not isinstance(value, dict):
        raise ValueError("模型配置根节点必须是映射")
    return value


def _parse_simple_yaml(path: Path) -> dict[str, Any]:
    """当PyYAML未安装时只读取本项目配置所需的基础映射。"""
    result: dict[str, Any] = {"providers": {}, "models": {}, "routing": {}}
    section: str | None = None
    item: str | None = None
    with path.open("r", encoding="utf-8") as stream:
        for raw in stream:
            line = raw.rstrip()
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            indent = len(line) - len(line.lstrip())
            stripped = line.strip()
            if indent == 0 and stripped.endswith(":"):
                section = stripped[:-1]
                continue
            if indent == 2 and ":" in stripped:
                key, value = stripped.split(":", 1)
                value = value.strip()
                if section in {"providers", "models"}:
                    item = key.strip()
                    result[section][item] = {}
                elif section == "routing":
                    result["routing"][key.strip()] = (None if value in {"", "null"} else value)
                continue
            if indent == 4 and item and ":" in stripped:
                key, value = stripped.split(":", 1)
                value = value.strip()
                if value in {"", "null"}:
                    parsed: Any = None
                elif value in {"true", "false"}:
                    parsed = value == "true"
                elif value.startswith("[") and value.endswith("]"):
                    parsed = [part.strip() for part in value[1:-1].split(",") if part.strip()]
                else:
                    try:
                        parsed = float(value) if "." in value else int(value)
                    except ValueError:
                        parsed = value
                result[section][item][key.strip()] = parsed
    return result


class ModelConfigStore:
    def __init__(self, path: str | Path = MODEL_CONFIG_PATH) -> None:
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(f"模型配置不存在: {self.path}")

    def load(self) -> tuple[dict[str, ProviderConfig], dict[str, ModelConfig], ModelRouting]:
        raw = _parse_yaml(self.path)
        providers: dict[str, ProviderConfig] = {}
        for name, value in (raw.get("providers") or {}).items():
            # 公司 Provider + 唯一允许的付费兜底 Provider；其他一律过滤。
            if name not in COMPANY_PROVIDERS and name != PAID_FALLBACK_PROVIDER:
                continue
            providers[name] = ProviderConfig(
                name=str(value.get("name") or name),
                base_url=str(value["base_url"]).rstrip("/"),
                api_key_env=str(value["api_key_env"]),
                enabled=bool(value.get("enabled", True)),
                api_key_file=(str(value["api_key_file"]) if value.get("api_key_file") else None),
            )

        models: dict[str, ModelConfig] = {}
        for name, value in (raw.get("models") or {}).items():
            provider_name = str(value["provider"])
            model_id = str(value["model_id"])
            is_company = provider_name in COMPANY_PROVIDERS and model_id in COMPANY_MODEL_IDS
            is_paid_fallback = provider_name == PAID_FALLBACK_PROVIDER and model_id == PAID_FALLBACK_MODEL_ID
            if not (is_company or is_paid_fallback):
                continue
            if provider_name not in providers:
                continue
            effort = value.get("reasoning_effort")
            raw_max_tokens = value.get("max_tokens", 8192)
            if raw_max_tokens is None or str(raw_max_tokens).strip().lower() in {"", "null", "none", "unlimited"}:
                max_tokens = None
            else:
                max_tokens = int(raw_max_tokens)
            models[name] = ModelConfig(
                name=name,
                provider=provider_name,
                model_id=model_id,
                capabilities=tuple(str(item) for item in value.get("capabilities", [])),
                enabled=bool(value.get("enabled", True)),
                temperature=float(value.get("temperature", 0.1)),
                max_tokens=max_tokens,
                timeout_seconds=int(value.get("timeout_seconds", 300)),
                display_name=str(value.get("display_name") or name),
                paid_fallback=is_paid_fallback,
                reasoning_effort=str(effort) if effort else None,
            )

        routing_raw = raw.get("routing") or {}
        routing = ModelRouting(
            vision_primary=routing_raw.get("vision_primary"),
            vision_fallback=routing_raw.get("vision_fallback"),
            material=routing_raw.get("material"),
            review=routing_raw.get("review"),
            material_fallback=routing_raw.get("material_fallback"),
            review_fallback=routing_raw.get("review_fallback"),
            practice=routing_raw.get("practice"),
            practice_fallback=routing_raw.get("practice_fallback"),
            audit=routing_raw.get("audit"),
            audit_fallback=routing_raw.get("audit_fallback"),
            quality_audit=routing_raw.get("quality_audit"),
            quality_audit_fallback=routing_raw.get("quality_audit_fallback"),
            last_resort=routing_raw.get("last_resort"),
        )
        # 普通路由只能指向公司模型；last_resort 只能指向付费兜底模型。
        for field_name in ModelRouting.__dataclass_fields__:
            model_name = getattr(routing, field_name)
            if not model_name:
                continue
            if model_name not in models:
                raise ValueError(f"模型路由 {field_name} 指向未配置或未允许的模型：{model_name}")
            model = models[model_name]
            if field_name == "last_resort":
                if not model.paid_fallback:
                    raise ValueError("last_resort 只能配置为付费兜底模型 deepseek-flash")
            elif model.paid_fallback:
                raise ValueError(f"付费兜底模型只能放在 last_resort，不能放在 {field_name}")
        return providers, models, routing

    def task_token_budget(self) -> int | None:
        raw = _parse_yaml(self.path)
        budgets = raw.get("budgets") or {}
        configured = budgets.get("weekly_task_tokens", 260000)
        if configured is None or str(configured).strip().lower() in {"", "null", "none", "unlimited", "0"}:
            return None
        try:
            value = int(configured)
        except (TypeError, ValueError):
            value = 260000
        return max(20000, value)

    def resolve_api_key(self, provider: ProviderConfig) -> str:
        key = os.environ.get(provider.api_key_env)
        if key:
            return key.strip()
        # 付费/敏感 Provider 优先从受保护的本地文件读取；Key 不进入仓库或日志。
        if provider.api_key_file:
            key_path = Path(provider.api_key_file).expanduser()
            try:
                if key_path.is_file():
                    value = key_path.read_text(encoding="utf-8").strip()
                    if value:
                        return value
            except OSError:
                pass
        opencode_config = Path.home() / ".config" / "opencode" / "opencode.json"
        try:
            raw = json.loads(opencode_config.read_text(encoding="utf-8"))
            provider_name = {
                "LUXSAN_API_KEY": "luxsan",
                "GPUSTACK_API_KEY": "gpustack",
            }.get(provider.api_key_env)
            if provider_name:
                key = (
                    raw.get("provider", {})
                    .get(provider_name, {})
                    .get("options", {})
                    .get("apiKey")
                )
                if key:
                    return str(key).strip()
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass
        hint = f"请设置环境变量 {provider.api_key_env}"
        if provider.api_key_file:
            hint += f"，或检查受保护文件 {provider.api_key_file}"
        raise RuntimeError(f"未找到模型API Key：{hint}")

    def save_model(
        self,
        name: str,
        *,
        provider: str,
        model_id: str,
        capabilities: list[str],
        enabled: bool,
        temperature: float,
        max_tokens: int | None,
        timeout_seconds: int,
        display_name: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        import yaml

        is_company = provider in COMPANY_PROVIDERS and model_id in COMPANY_MODEL_IDS
        is_paid_fallback = provider == PAID_FALLBACK_PROVIDER and model_id == PAID_FALLBACK_MODEL_ID
        if not (is_company or is_paid_fallback):
            raise ValueError("只允许公司模型，或唯一的付费兜底 deepseek-flash")
        raw = _parse_yaml(self.path)
        if provider not in (raw.get("providers") or {}):
            raise ValueError(f"Provider不存在或未允许：{provider}")
        raw.setdefault("models", {})
        previous = (raw["models"].get(name) or {})
        entry = {
            "provider": provider,
            "model_id": model_id,
            "capabilities": capabilities,
            "enabled": enabled,
            "temperature": temperature,
            "max_tokens": max_tokens if max_tokens and max_tokens > 0 else None,
            "timeout_seconds": timeout_seconds,
        }
        if display_name or previous.get("display_name"):
            entry["display_name"] = display_name or previous.get("display_name")
        if is_paid_fallback:
            entry["paid_fallback"] = True
            entry["reasoning_effort"] = reasoning_effort or previous.get("reasoning_effort") or "high"
        elif reasoning_effort:
            entry["reasoning_effort"] = reasoning_effort
        raw["models"][name] = entry
        with self.path.open("w", encoding="utf-8") as stream:
            yaml.safe_dump(raw, stream, allow_unicode=True, sort_keys=False)

    def save_routing(self, routing: dict[str, str | None]) -> None:
        import yaml

        raw = _parse_yaml(self.path)
        models = raw.get("models") or {}
        for role, model_name in routing.items():
            if not model_name:
                continue
            if model_name not in models:
                raise ValueError(f"路由 {role} 指向未配置的模型：{model_name}")
            model = models[model_name] or {}
            is_paid = (
                model.get("provider") == PAID_FALLBACK_PROVIDER
                and model.get("model_id") == PAID_FALLBACK_MODEL_ID
            )
            if role == "last_resort":
                if not is_paid:
                    raise ValueError("last_resort 只能配置为付费兜底模型 deepseek-flash")
            elif is_paid:
                raise ValueError(f"付费兜底模型只能放在 last_resort，不能放在 {role}")
            elif model.get("provider") not in COMPANY_PROVIDERS or model.get("model_id") not in COMPANY_MODEL_IDS:
                raise ValueError(f"路由 {role} 只能使用公司内部模型")
        raw.setdefault("routing", {})
        raw["routing"].update(routing)
        with self.path.open("w", encoding="utf-8") as stream:
            yaml.safe_dump(raw, stream, allow_unicode=True, sort_keys=False)
