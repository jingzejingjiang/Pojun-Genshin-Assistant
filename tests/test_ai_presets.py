"""Tests for AI provider presets priority ordering and HubBackend gateway switching."""

from pathlib import Path
import json
from unittest.mock import patch

from pojun.games.genshin_theater.ai_presets import (
    DEFAULT_PROVIDER_ID,
    get_provider_preset,
    list_provider_presets,
    resolve_provider_id,
    validate_online_gateway,
)
from pojun.hub_api import HubBackend


def test_presets_cover_required_tiers_and_no_secrets() -> None:
    presets = list_provider_presets()
    ids = [p["id"] for p in presets]
    assert ids == [
        "siliconflow",
        "openrouter",
        "gemini",
        "deepseek",
        "qwen",
        "custom",
    ]
    assert DEFAULT_PROVIDER_ID == "siliconflow"
    assert presets[0]["recommended"] is True
    assert all(p["requires_key"] for p in presets)
    assert presets[-1]["recommended"] is False
    for p in presets:
        assert "api_key" not in p
        assert not str(p.get("base_url", "")).startswith("sk-")


def test_resolve_provider_legacy_and_explicit() -> None:
    assert resolve_provider_id() == "siliconflow"
    assert resolve_provider_id(base_url="https://api.deepseek.com/v1", has_api_key=False) == "deepseek"
    assert resolve_provider_id(base_url="https://api.deepseek.com/v1", has_api_key=True) == "deepseek"
    assert resolve_provider_id(provider="siliconflow") == "siliconflow"
    assert get_provider_preset("offline") is None
    assert get_provider_preset("ollama") is None
    assert resolve_provider_id(base_url="https://example.invalid/v1", has_api_key=True) == "custom"


def test_hub_gateway_online_only(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg_path = tmp_path / "config.json"
    backend = HubBackend(config_path=cfg_path, db_path=tmp_path / "accounts.db")
    info = backend.get_gateway_info()
    assert info["provider"] == "siliconflow"
    assert info["requires_key"] is True
    assert len(info["presets"]) == 6
    for provider in ("offline", "ollama", "local"):
        assert not backend.save_gateway({"provider": provider, "api_key": "test"})["ok"]
        cfg_path.write_text(json.dumps({"AI_PROVIDER": provider}), encoding="utf-8")
        with patch("subprocess.Popen", side_effect=AssertionError), patch("urllib.request.urlopen", side_effect=AssertionError):
            assert not backend.test_gateway()["ok"]
            assert not backend.start_overlay()["ok"]


    for endpoint in ("http://127.0.0.1:11434/v1", "https://localhost./v1", "https://[::1]/v1",
                     "https://127.0.0.2/v1", "https://192.168.1.1", "https://10.0.0.1", "https://127.1",
                     "https://machine.local/v1", "http://example.invalid/v1", "https://127.000.000.001"):
        assert validate_online_gateway(endpoint, "model")
        assert not backend.save_gateway({"provider": "custom", "api_key": "test",
                                         "base_url": endpoint, "model": "vision"})["ok"]
    assert not backend.save_gateway({"provider": "gemini"})["ok"]
    assert not backend.save_gateway({"provider": "custom", "api_key": "test"})["ok"]
    res = backend.save_gateway({"provider": "gemini", "api_key": "dummy-test-only"})
    assert res["ok"] is True
    assert res["gateway"]["provider"] == "gemini"
    assert res["gateway"]["base_url"] == get_provider_preset("gemini")["base_url"]
    assert res["gateway"]["has_api_key"] is True

    # Switching non-loopback base_url without a new key is rejected
    res_switch = backend.save_gateway({"provider": "siliconflow"})
    assert res_switch["ok"] is False


def test_online_providers_and_optional_offline_hints_in_hub():
    from pojun.hub_api import UI_HTML_PATH
    html = UI_HTML_PATH.read_text(encoding="utf-8")
    assert "合成画面自检" in html
    assert "btnExportGood" in html
    assert "只发送规划所需的文字" in html and "本机识别角色头像" in html
    assert "立即识别" in html and "一帧遮挡 UID 的游戏画面" in html
    assert not any(k in html.lower() for k in ("ollama", 'value="offline"', "本地模型"))
    assert "离线规则" in html and "在线推荐失败时" in html
    switch = html.split('id="offlineRulesSwitch"',1)[1].split(">",1)[0]
    assert 'data-setting="offline_rules"' in switch and 'aria-checked="false"' in switch
