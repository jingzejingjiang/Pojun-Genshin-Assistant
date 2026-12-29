"""AI / Analysis Brain provider presets for Pojun.

Online text planning providers only.
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse
from typing import Any

DEFAULT_PROVIDER_ID = "siliconflow"

AI_PROVIDER_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "siliconflow",
        "label": "SiliconFlow 硅基流动",
        "badge": "在线规划",
        "tier": "cloud",
        "recommended": True,
        "requires_key": True,
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-7B-Instruct",
        "placeholder_key": "sk-...",
        "key_url": "https://cloud.siliconflow.cn",
        "note": "请使用账号已开通的文字模型，核对模型名称及计费方式。",
    },
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "badge": "在线规划",
        "tier": "cloud",
        "recommended": False,
        "requires_key": True,
        "base_url": "https://openrouter.ai/api/v1",
        "model": "google/gemini-2.5-flash",
        "placeholder_key": "sk-or-v1-...",
        "key_url": "https://openrouter.ai/keys",
        "note": "选择支持文字对话的模型，并确认账号可使用该服务。",
    },
    {
        "id": "gemini",
        "label": "Gemini",
        "badge": "在线规划",
        "tier": "cloud",
        "recommended": False,
        "requires_key": True,
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "placeholder_key": "AIza...",
        "key_url": "https://aistudio.google.com/apikey",
        "note": "请确认项目已开通所选文字模型。",
    },
    {
        "id": "deepseek",
        "label": "DeepSeek",
        "badge": "在线规划",
        "tier": "cloud",
        "recommended": False,
        "requires_key": True,
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "placeholder_key": "sk-...",
        "key_url": "https://platform.deepseek.com/api_keys",
        "note": "使用 DeepSeek 对话模型，根据本机识别的角色与事件文字进行规划。",
    },
    {
        "id": "qwen",
        "label": "Qwen 通义千问（百炼）",
        "badge": "在线规划",
        "tier": "cloud",
        "recommended": False,
        "requires_key": True,
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "placeholder_key": "sk-...",
        "key_url": "https://bailian.console.aliyun.com",
        "note": "请确认服务区域、文字模型名称和密钥相匹配。",
    },
    {
        "id": "custom",
        "label": "自定义 OpenAI 兼容",
        "badge": "自定义",
        "tier": "custom",
        "recommended": False,
        "requires_key": True,
        "base_url": "",
        "model": "",
        "placeholder_key": "sk-...",
        "key_url": "",
        "note": "请输入支持文字对话的 HTTPS 接口地址、模型名和密钥。",
    },

)

_PRESETS_BY_ID: dict[str, dict[str, Any]] = {p["id"]: p for p in AI_PROVIDER_PRESETS}


def list_provider_presets() -> list[dict[str, Any]]:
    """Return a JSON-serializable copy of all provider presets."""
    return [dict(item) for item in AI_PROVIDER_PRESETS]


def get_provider_preset(provider_id: str | None) -> dict[str, Any] | None:
    """Look up a provider preset by id (case-insensitive)."""
    key = (provider_id or "").strip().lower()
    preset = _PRESETS_BY_ID.get(key)
    return dict(preset) if preset else None


def resolve_provider_id(
    *,
    provider: str | None = None,
    base_url: str | None = None,
    has_api_key: bool = False,
) -> str:
    """Infer the active provider id from saved config, preferring real LLM presets."""
    explicit = (provider or "").strip().lower()
    if explicit in _PRESETS_BY_ID:
        return explicit

    norm_url = (base_url or "").strip().rstrip("/").lower()
    if not norm_url:
        return DEFAULT_PROVIDER_ID

    for item in AI_PROVIDER_PRESETS:
        p_url = str(item["base_url"]).strip().rstrip("/").lower()
        if p_url and norm_url == p_url:
            return str(item["id"])

    return "custom"

def validate_online_gateway(base_url: str, model: str, provider: str = "") -> str:
    """Return a public error message without logging credentials or resolving DNS."""
    name = (provider or "").strip().lower()
    if name in {"offline", "offline-rules", "local", "ollama", "localhost"}:
        return "请重新选择在线文字模型服务"
    clean_model = (model or "").strip().lower()
    if not clean_model or clean_model in {"offline", "offline-rules", "local", "ollama"} or clean_model.startswith(("ollama/", "ollama:")):
        return "请填写在线文字模型名称"
    try:
        url = urlparse(base_url.strip())
        host = (url.hostname or "").lower().rstrip(".")
        port = url.port
    except (ValueError, AttributeError):
        return "网关地址格式无效"
    if url.scheme != "https" or not host or port == 0:
        return "请填写在线 HTTPS 网关地址"
    if url.username is not None or url.password is not None or url.query or url.fragment:
        return "网关地址不能带有凭据、查询参数或片段"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if ("." not in host or host.endswith((".localhost", ".local", ".lan", ".internal", ".home.arpa"))
                or not all(re.fullmatch(r"[a-z0-9-]+", part) for part in host.split("."))
                or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:[.](?:0x[0-9a-f]+|[0-9]+))*", host)):
            return "请使用公网模型服务地址"
    else:
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            return "请使用公网模型服务地址"
    return ""
