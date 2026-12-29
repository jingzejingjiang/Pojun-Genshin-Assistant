from types import SimpleNamespace
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
import pytest
from PIL import Image
from pojun.games.genshin_theater import party_flow as p
from pojun.games.genshin_theater.live_session import LiveStep


@pytest.fixture
def ctx(monkeypatch):
    a = SimpleNamespace(t=1., slots=[""]*4, menu=Mock(), frame=Mock(size=(2560,1440)))
    a.menu.emergency_pressed.return_value = False
    a.step = LiveStep(False, "planning", "推荐", stage_label="配队", source="在线规划", squad=list("甲乙丙丁"))
    a.s = SimpleNamespace(_last_step=a.step, _last_screen_type="battle_team", _battle_context={"act":2},
                          _coach=Mock(), ocr=None, diagnostics=Mock(), auto=Mock(enabled=False,party=()))
    a.s._online = SimpleNamespace(result=a.step)
    a.flow = p.PartyFlow(a.s, a.menu, lambda:a.t)
    monkeypatch.setattr(p,"read_battle_team",lambda frame,ocr: {"act":2})
    monkeypatch.setattr(p,"party_targets",lambda frame: (a.slots,{name:(x,100) for x,name in enumerate(a.step.squad,1)}))
    monkeypatch.setattr(p,"start_button",lambda frame:(200,300))
    def observe():
        a.t += .4
        return a.flow.observe(a.frame,a.t,a.step)
    a.obs = observe
    return a


def test_select_each_once_and_start_only_after_verification(ctx):
    a=ctx
    a.obs()
    assert not a.menu.click.called
    assert a.flow.tick(True,True,False)
    for i, name in enumerate(a.step.squad):
        a.obs()
        assert a.menu.click.call_count == i
        a.obs()
        a.menu.click.assert_called_with(i+1,100,a.frame.size,a.t)
        a.obs()
        assert a.menu.click.call_count == i+1
        a.slots[i] = name
    a.s._coach.has_rotation.return_value=False
    a.obs()
    a.obs()
    assert a.menu.click.call_count==4
    a.s._coach.has_rotation.return_value=True
    a.obs()
    a.obs()
    a.menu.click.assert_called_with(200,300,a.frame.size,a.t)
    a.obs()
    assert a.menu.click.call_count==5
    a.step.in_combat=True
    a.obs()
    a.s.auto.tick.assert_not_called()
    a.s.auto.party=tuple(enumerate("乙甲丙丁",1))
    a.obs()
    a.obs()
    assert not a.flow.target
    a.s.diagnostics.emit.assert_called_with("party_flow_ready", team=tuple("甲乙丙丁"))
    a.s.auto.tick.assert_not_called()


def arm_auto(a, monkeypatch):
    a.s.auto.requested=False
    a.s._battle_context.update(enemies=["甲怪","乙怪"])
    a.step.partner={"battle":dict(a.s._battle_context)}
    a.s._online.key=("first",)
    a.flow.auto_select=True
    monkeypatch.setattr(p,"read_monsters",lambda f,s:["甲怪","乙怪"])
    a.poll=lambda: a.flow.handle_input(False,False,True,False)


def test_auto_select_uses_real_opt_in_and_runs_once_without_start(ctx, monkeypatch):
    a=ctx
    arm_auto(a,monkeypatch)
    a.flow.handle_input(False,False,False,False)
    assert not a.flow.target
    a.poll()
    assert a.flow.target and a.flow.select_only
    a.obs()
    for i,n in enumerate(a.step.squad):
        a.poll()
        a.obs()
        a.obs()
        assert a.menu.click.call_count==i+1
        a.slots[i]=n
    a.obs()
    a.obs()
    assert not a.flow.target
    a.slots[2]=""
    for _ in range(4):
        a.poll()
        a.obs()
    assert not a.flow.target and a.menu.click.call_count==4
    a.s._coach.has_rotation.assert_not_called()


@pytest.mark.parametrize("case",["manual","focus","cancel","other_enemies","request","off","warning","old"])
def test_auto_select_never_picks_stale_or_unverified_team(ctx,monkeypatch,case):
    a=ctx
    arm_auto(a,monkeypatch)
    if case=="old":
        a.step.partner["battle"]["enemies"]=["前一关"]
    if case=="warning":
        a.s._team_plan=(frozenset(a.step.squad), {"selection_warning":"免疫位待复核"})
    a.poll()
    a.obs()
    a.obs()
    if case=="off":
        a.flow.auto_select=False
    if case=="request":
        a.s._online.key=("second",)
    if case=="manual":
        a.slots[2]="戊"
    if case=="other_enemies":
        monkeypatch.setattr(p,"read_monsters",lambda *args:["不同敌人"])
    a.flow.handle_input(False,case=="cancel",case!="focus",False)
    for _ in range(5):
        a.poll()
        a.obs()
    a.menu.click.assert_not_called()


def test_cursor_outside_recovers_after_fresh_frames(ctx):
    a=ctx
    a.menu.click.side_effect=[p.CursorOutsideGame(),True]
    a.flow.tick(True,True,False)
    a.obs()
    assert "移回" in a.obs().automation_status
    assert a.flow.target and not a.flow.pending
    a.obs()
    assert a.menu.click.call_count==1
    a.obs()
    assert a.menu.click.call_count==2 and a.flow.pending=="甲"
    a.obs()
    assert a.menu.click.call_count==2


def test_return_click_waits_for_release_then_revalidates(ctx, monkeypatch):
    a = ctx
    arm_auto(a, monkeypatch)
    a.menu.click.side_effect = [p.CursorOutsideGame(), True]
    a.menu.cursor_return.side_effect = ["outside", "pressed", "pressed", "ready"]
    a.poll()
    a.obs()
    a.obs()
    assert "移回" in a.obs().automation_status
    assert "移回" in a.obs().automation_status
    assert "松开" in a.obs().automation_status
    a.poll()
    assert "松开" in a.obs().automation_status
    assert "重新核对" in a.obs().automation_status
    a.obs()
    assert a.menu.click.call_count == 1
    a.obs()
    assert a.menu.click.call_count == 2 and a.flow.pending == "甲"
    a.obs()
    assert a.menu.click.call_count == 2


@pytest.mark.parametrize("reason", ["focus", "f12", "manual", "after_release", "changed", "escape", "f7"])
def test_auto_return_never_overrides_user(ctx, monkeypatch, reason):
    a = ctx
    arm_auto(a, monkeypatch)
    a.menu.click.side_effect = [p.CursorOutsideGame(), True]
    a.menu.cursor_return.return_value = "pressed"
    a.poll()
    for _ in range(4):
        a.obs()
    assert a.flow.waiting_cursor
    if reason == "manual":
        a.slots[0] = "甲"
    if reason == "changed":
        a.s._online.key = ("other",)
    a.menu.emergency_pressed.return_value = reason == "f12"
    a.flow.handle_input(False, reason=="f7", reason!="focus", reason=="escape")
    a.menu.cursor_return.return_value = "ready"
    if reason == "after_release":
        a.obs()
        a.slots[0] = "乙"
    for _ in range(5):
        a.poll()
        a.obs()
    assert a.menu.click.call_count == 1 and not a.flow.target


def test_same_team_f9_does_not_erase_stop_reason(ctx, monkeypatch):
    a = ctx
    arm_auto(a, monkeypatch)
    a.poll()
    a.menu.click.side_effect = RuntimeError("检测到手动点击")
    for _ in range(3):
        a.obs()
    assert not a.flow.target
    a.flow.observe(a.frame, a.t, replace(a.step, stage_label="在线识图", squad=[]))
    a.poll()
    assert "手动点击" in a.obs().automation_status
    a.s._last_screen_type = "battle_detail"
    a.flow.observe(a.frame, a.t, replace(a.step, stage_label="等待画面", squad=[]))
    assert not a.flow.note


@pytest.mark.parametrize("issue", ["unknown","manual","cancel","expired","focus","wrong_scene","mismatch","no_button","error"])
def test_no_blind_repeat(ctx, issue,monkeypatch):
    a=ctx
    a.flow.tick(True,True,False)
    a.obs()
    if issue=="unknown":
        a.slots[1]=None
    if issue=="manual":
        a.slots[2]="戊"
    if issue=="cancel":
        a.flow.tick(True,True,False)
    if issue=="expired":
        a.t+=50
    if issue=="focus":
        a.flow.tick(False,False,False)
    if issue=="wrong_scene":
        a.s._last_screen_type="battle_detail"
    if issue=="mismatch":
        monkeypatch.setattr(p,"read_battle_team",lambda frame,ocr: {"act":1})
    if issue=="no_button":
        a.slots = a.step.squad.copy()
        monkeypatch.setattr(p,"start_button",lambda frame:None)
    if issue=="error":
        a.menu.click.side_effect=RuntimeError("失焦")
    for _ in range(10):
        a.obs()
    assert a.menu.click.call_count == int(issue=="error")
    a.s.auto.tick.assert_not_called()


def test_select_only_preserves_manual_choice_and_never_starts(ctx, monkeypatch):
    a = ctx
    a.s.auto.requested = False
    a.slots[0] = "丙"
    monkeypatch.setattr(p, "start_button", Mock(side_effect=AssertionError("不应读取挑战按钮")))
    assert "F7" in a.obs().automation_status
    a.flow.handle_input(False, True, True, False)
    a.s.auto.tick.assert_called_once_with(toggle=False, visible=True, cancel=False)
    for i, name in enumerate("甲乙丁", 1):
        a.obs()
        a.obs()
        assert a.menu.click.call_count == i
        assert a.menu.click.call_args.args[0] == a.step.squad.index(name)+1
        a.slots[i] = name
    a.obs()
    assert a.flow.target
    a.obs()
    assert not a.flow.target and a.menu.click.call_count == 3
    assert a.slots == list("丙甲乙丁")
    p.start_button.assert_not_called()
    a.s._coach.has_rotation.assert_not_called()
    a.s.diagnostics.emit.assert_called_with("party_flow_selected",team=tuple(a.slots))


@pytest.mark.parametrize("requested", [True, False])
@pytest.mark.parametrize("key", ["F7", "F8", "Esc", "focus"])
def test_selection_cancel_never_arms_battle(ctx, requested, key):
    a = ctx
    a.s.auto.requested = requested
    a.flow.handle_input(False, True, True, False)
    a.obs()
    a.flow.handle_input(key=="F8", key=="F7", key!="focus", key=="Esc")
    a.s.auto.tick.assert_called_with(toggle=requested and key=="F8", visible=key!="focus", cancel=key=="Esc")
    a.obs()
    assert not a.flow.target
    a.menu.click.assert_not_called()


@pytest.mark.parametrize("reason", ["offline", "different", "changed", "revoked", "deselected", "unknown"])
def test_no_selection_for_unconfirmed_or_changed_team(ctx, reason):
    a = ctx
    if reason == "offline":
        a.s._online.result = replace(a.step, source="本地规则")
    if reason == "different":
        a.s._online.result = replace(a.step, squad=list("乙丙丁戊"))
    if reason == "deselected":
        a.slots[0] = "乙"
    a.flow.tick(False, True, False, select=True)
    a.obs()
    if reason == "changed":
        a.s._online.result = replace(a.step, squad=list("乙丙丁戊"))
    if reason == "revoked":
        a.s._online.result = None
    if reason == "deselected":
        a.slots[0] = ""
    if reason == "unknown":
        a.slots[0] = None
    for _ in range(4):
        a.obs()
    a.menu.click.assert_not_called()


def test_no_retry_when_click_does_not_fill_a_slot(ctx):
    a = ctx
    a.flow.tick(False, True, False, select=True)
    for _ in range(12):
        a.obs()
    assert not a.flow.target and a.menu.click.call_count == 1
    assert a.flow.note == "未确认选中"


def test_f8_can_still_start_and_stop_on_team_page(ctx):
    a = ctx
    a.s.auto.requested = False
    a.flow.handle_input(True, False, True, False)
    assert a.flow.target and not a.flow.select_only
    a.s.auto.tick.assert_called_with(toggle=True, visible=True, cancel=False)
    a.s.auto.requested = True
    a.flow.handle_input(True, False, True, False)
    assert not a.flow.target
    a.s.auto.tick.assert_called_with(toggle=True, visible=True, cancel=False)


def test_f7_field_replay_scrolled_partial_to_complete():
    folder = Path(__file__).resolve().parents[1] / "data" / "field_tests" / "20261229"
    partial = folder / "game-1798481169936012300.jpg"
    full = folder / "game-1798481411745889000.jpg"
    if not (partial.is_file() and full.is_file() and any((folder.parents[2]/"models"/"avatar").rglob("*.onnx"))):
        pytest.skip("optional field capture unavailable")
    team = ["娜维娅", "希诺宁", "兹白", "班尼特"]
    step = LiveStep(False, "planning", "推荐", stage_label="配队", source="在线规划", squad=team)
    s = SimpleNamespace(_last_step=step, _last_screen_type="battle_team", _online=SimpleNamespace(result=step),
                        _battle_context={"act":2, "title":"战斗·普通"}, _coach=Mock(), ocr=None, diagnostics=Mock(),
                        auto=Mock(enabled=False, requested=True))
    t, menu = 1., Mock()
    menu.emergency_pressed.return_value = False
    flow = p.PartyFlow(s, menu, lambda:t)
    flow.handle_input(False, True, True, False)
    with Image.open(partial) as before, Image.open(full) as after:
        for frame in [before, before, before, after, after, after]:
            t += .4
            flow.observe(frame, t, step)
    menu.click.assert_called_once()
    assert menu.click.call_args.args[:2] == (630, 966)
    assert not flow.target
    s.diagnostics.emit.assert_called_with("party_flow_selected",team=tuple(team))
