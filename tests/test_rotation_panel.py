from pojun.rotation_panel import render_rotation_panel
from pojun.games.genshin_theater.runtime_engine import live_step_to_overlay_state
from pojun.games.genshin_theater.live_session import LiveStep


def test_queue_cache_changes_with_intervention_and_timer():
    rows=tuple(dict(slot=i%4+1, name="长角色名", cycle=1, step=i+1, seconds=2.5 if i==0 else 0,
                    action=key,note="进行中" if not i else "冷却约3秒")
               for i,key in enumerate(("普攻","重击","切人","长按E","E","Q")))
    live=LiveStep(True,"combat","测试",rotation_panel=rows)
    state=live_step_to_overlay_state(live)
    img=render_rotation_panel(state.rotation_panel)
    assert img.mode=="RGBA" and img.size==(356,308)
    assert img is render_rotation_panel(rows)
    rows[0]["mode"]="玩家闪避"
    assert img is not render_rotation_panel(rows)
    rows[0]["seconds"]=1.1
    assert img.tobytes()!=render_rotation_panel(rows).tobytes()
    live.in_combat=False
    assert render_rotation_panel(live_step_to_overlay_state(live).rotation_panel) is None


def test_short_tap_timer_only_samples_during_combat(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from pojun import overlay_layered as layer
    monkeypatch.setattr(layer.ctypes, "windll", SimpleNamespace(user32=Mock()), raising=False)
    obj = SimpleNamespace(_drag=None, _closed=False, state=SimpleNamespace(in_combat=False),
                          on_combat_input=Mock())
    for value in (False, True, False):
        obj.state.in_combat = value
        layer.LayeredTheaterOverlay._wnd_proc(obj, 1, layer.WM_TIMER, layer.TIMER_INPUT_ID, 0)
    obj.on_combat_input.assert_called_once_with()
