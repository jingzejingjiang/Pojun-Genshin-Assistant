import json
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock

from pojun.games.genshin_theater.manual_guide import SessionGuide
from pojun.games.genshin_theater.online_choice import _rotation_keys
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.live_session import LiveStep
from pojun.games.genshin_theater.hud_theme import build_genshin_hud_view_model
from pojun.games.genshin_theater.runtime_engine import live_step_to_overlay_state


def test_guide_never_enters_actions():
    coach = CombatCoach(online_only=True)
    team = list("甲乙丙丁")
    keys = _rotation_keys(dict(blocks=[[n,"E"] for n in team],guide=["先破盾","站场","再换人"]), team)
    assert coach.set_online_rotation(team,keys)
    assert coach.guide == ("先破盾","站场","再换人")
    assert coach.preview(team) == "1 E → 2 E → 3 E → 4 E"
    coach.set_online_rotation([],[])
    assert not coach.guide


def test_lobby_and_actual_team_are_separate(tmp_path):
    path=tmp_path/"test.json"
    data=dict(parent=os.getppid(),expires=int(time.time())+300,act=4,enemies=["目标"],
              teams=[dict(names=list("甲乙丙丁"),lines=["本队打法"])],preview=["配队参考"])
    path.write_text(json.dumps(data),encoding="utf8")
    session=SimpleNamespace(_battle_context=dict(act=4,enemies=["目标"]),_coach=Mock())
    session._coach.has_rotation.return_value=False
    guide=SessionGuide(path)
    lobby=LiveStep(False,"planning","待命",stage_label="待命")
    state=live_step_to_overlay_state(lobby)
    state.manual_guide=guide.lines(lobby,session)
    vm=build_genshin_hud_view_model(state)
    assert vm.manual_guide==("配队参考",) and vm.ribbon_title=="手动打法"
    combat=LiveStep(True,"combat","战斗",stage_label="战斗中",squad=list("丁丙乙甲"))
    assert guide.lines(combat,session)==("本队打法",)
    assert not guide.lines(lobby,session)
    combat.squad=list("甲乙丙戊")
    assert not guide.lines(combat,session)
    combat.squad=list("甲乙丙丁")
    session._battle_context["act"]=5
    assert not guide.lines(combat,session)
    data["parent"]+=1
    path.write_text(json.dumps(data),encoding="utf8")
    assert not SessionGuide(path).lines(lobby,session)


def test_cached_guide_survives_slot_drag(tmp_path):
    from pojun.games.genshin_theater.rotation_memory import RotationMemory
    team = list("甲乙丙丁")
    keys = _rotation_keys(dict(blocks=[[n,"E"] for n in team],guide=["破盾再输出"]),team)
    ctx = dict(act=4,enemies=["目标"])
    store = RotationMemory(tmp_path/"cache.json")
    store.remember("online",ctx,team,keys)
    cached = store.lookup("online",ctx,team[::-1])
    assert cached==keys and cached.guide==("破盾再输出",)


def test_guide_keeps_online_failure_visible():
    step=LiveStep(True,"combat","在线手法未返回 · F9 重试",stage_label="战斗中",
                  automation_status="自动已开 · 核对战斗")
    state=live_step_to_overlay_state(step)
    state.in_combat=True
    state.manual_guide=("先破盾",)
    vm=build_genshin_hud_view_model(state)
    assert "请手打" in vm.status_text and "自动已开" in vm.status_text


def test_late_request_preview_requires_current_roster(tmp_path):
    g = SessionGuide(tmp_path/"absent.json")
    ctx = dict(act=2,enemies=["目标"])
    session=SimpleNamespace(_battle_context=ctx)
    g.data=dict(**ctx,expires=int(time.time())+300,recommended=list("甲乙丙丁"),preview=["本幕参考"])
    step=LiveStep(False,"planning","超时",stage_label="在线错误",
                  partner=dict(battle=ctx,roster=[dict(name=n,vigor=1) for n in "甲乙丙丁"]))
    assert g.lines(step,session)==("本幕参考",)
    step.partner["roster"][-1]["vigor"]=0
    assert g.lines(step,session)==()
