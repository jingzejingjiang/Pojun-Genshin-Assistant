import hashlib
import io
import json
from unittest.mock import Mock
import urllib.request

import pytest

from pojun import voice_pack, battle_chat
from pojun.overlay_settings import read_settings, settings_path, write_settings, read_theme, write_theme
from pojun.games.genshin_theater.battle_orders import OrderChannel, BattleOrders
from pojun.games.genshin_theater.hud_theme import GENSHIN_GOLD_THEME, POJUN_THEME
from pojun.hub_api import HubApiServer
from pojun.overlay_layered import ThemeBRenderer, OverlayState


def test_download_only_on_request_and_validate(tmp_path, monkeypatch):
    blob = b"example"
    monkeypatch.setattr(voice_pack, "FILES", {"model.bin": (len(blob),hashlib.sha256(blob).hexdigest())})
    monkeypatch.setattr(voice_pack, "cache_path", lambda: tmp_path/"missing")
    mock = Mock(return_value=io.BytesIO(b"damaged"))
    monkeypatch.setattr(voice_pack, "urlopen", mock)
    pack = voice_pack.VoicePack(tmp_path/"config.json")
    assert not pack.status()["enabled"]
    assert not pack.root.exists()
    mock.assert_not_called()
    with pytest.raises(ValueError):
        pack.change("download")
    assert not pack.model()
    assert not list(pack.local.glob("*.part"))
    mock.return_value = io.BytesIO(blob)
    pack.change("download")
    assert pack.model() == pack.local
    pack.change("disable")
    assert pack.model() is None
    pack.change("enable")
    assert mock.call_count == 2


def test_cancel_does_not_enable(tmp_path, monkeypatch):
    pack = voice_pack.VoicePack(tmp_path/"config.json")
    def cancel(*args, **kw):
        pack.change("cancel")
        return io.BytesIO(b"test")
    monkeypatch.setattr(voice_pack, "urlopen", cancel)
    with pytest.raises(ValueError, match="取消"):
        pack.change("download")
    assert not pack.model()
    assert not list(pack.local.glob("*.part"))


def test_theme_separate_from_flags(tmp_path):
    path = settings_path(tmp_path/"cfg.json")
    write_settings(path,dict(fast_requests=False))
    assert read_theme(path) == "mint"
    write_theme(path,"classic")
    write_settings(path,dict(auto_select_party=True))
    assert read_theme(path) == "classic"
    assert not read_settings(path)["fast_requests"]
    with pytest.raises(ValueError):
        write_theme(path,"unknown")
    for theme in (GENSHIN_GOLD_THEME, POJUN_THEME):
        r = ThemeBRenderer(400,170,theme=theme,icon_map={})
        r.render(OverlayState(in_combat=True, summary_line="测试"))
        assert r.chat_rect and r.chat_rect[2] < r.close_rect[0]
        r.render(OverlayState(in_combat=False))
        assert r.chat_rect is None


def test_chat_uses_same_hub_as_agent(tmp_path, monkeypatch):
    config = tmp_path/"config.json"
    server = HubApiServer(config_path=config,db_path=tmp_path/"accounts.db")
    server.start_background()
    try:
        monkeypatch.setenv("POJUN_BATTLE_PORT", str(server.port))
        channel = OrderChannel(config)
        order = BattleOrders(channel)
        order.update(100, list("甲乙丙丁"), {}, {}, {}, {})
        status = channel.status()
        applied = battle_chat.send_order(channel, status, "chat", "破盾后再开大")
        assert applied["pending"]
        with pytest.raises(ValueError):
            battle_chat.send_order(channel, status, "chat", "2号留大")
        assert not battle_chat.send_order(channel,applied,"undo")["can_undo"]
        with urllib.request.urlopen(server.url+"api/voice", timeout=3) as resp:
            assert not json.load(resp)["enabled"]
    finally:
        server.close()
