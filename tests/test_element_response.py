from PIL import Image

from test_boss_shield_state import _read
from test_flight_dispatch import Trial
from pojun.games.genshin_theater import battle_meter as bm
from pojun.games.genshin_theater.battle_detail import _advantages
from pojun.games.genshin_theater.element_response import counters, ready_visit


def test_real_catalog_needs_a_known_match():
    names = ["深渊咏者·渊火"]
    assert counters(names, ["希格雯","钟离"]) == {"火": ("希格雯",)}
    assert not counters(names+[""], ["希格雯"])
    assert _advantages("水元素角色优势护盾优势元素附着有利") == "水元素角色优势、护盾优势、元素附着有利"


def test_overhead_meter_never_arms_boss_phase(monkeypatch):
    meter = bm.BattleMeter(None, "light")
    image = Image.new("RGB", (1920,1080))
    rows = [dict(x=650,y=350,width=190,height=10,percent=19,shield_element="火",shield_percent=61)]
    monkeypatch.setattr(bm, "_health", lambda f: rows)
    assert _read(meter,image,0) is None
    assert "element_bar" not in meter.feedback(0)
    assert _read(meter,image,100) is None
    assert meter.feedback(100)["element_bar"]["element"] == "火"
    assert "火盾 61%" in meter._text(100)
    assert "element_bar" not in meter.feedback(401)
    rows.clear()
    assert _read(meter,image,500) is None
    assert "element_bar" not in meter.feedback(500)


def test_verified_visit_respects_cooldowns_and_burst_policy():
    args = [ [("甲","E",0), ("乙","Q",0), ("乙","E",0)], 0, ("乙",), {"乙":2}, 1, {2}, {2}]
    assert ready_visit(*args, {}, {}, {}, 0) == 1
    assert ready_visit(*args, {"乙":True}, {}, {}, 0) is None
    assert ready_visit(*args, {}, {("乙","Q"):1200}, {}, 0) is None
    assert ready_visit(*args, {}, {}, {("乙","Q"):1200}, 0) is None


def test_ready_counter_actor_keeps_field_instead_of_switching():
    run = Trial(owner="丙", moves=["甲 E","乙 E","丙 E","丁 E"])
    for t in range(0, 250, 50):
        run.frame(t, False, slot=2, counter_actors=("乙",))
    assert run.keys == ["E"]


def test_only_revisit_after_measured_timer_expires():
    args = [[("甲","E",0), ("乙","E",0)], 0, ("乙",), {"乙":2}, 1, set(), set(), {},
            {("乙","E"):2200}, {}]
    assert ready_visit(*args, 2200) is None
    assert ready_visit(*args, 2199, {("乙","E"):1000}) is None
    assert ready_visit(*args, 2200, {("乙","E"):1000}) == 1


def test_single_shield_can_be_tracked_between_two_visible_opponents():
    shield = dict(shield_element="水", shield_percent=60, track_id=3)
    assert bm.elemental_sample([dict(track_id=2),shield], 30) == (3,"水",30,60)
    assert bm.elemental_sample([dict(shield,track_id=2),shield], 30) is None


def test_manual_tip_is_weapon_aware():
    from types import SimpleNamespace
    from pojun.games.genshin_theater.element_response import counter_tip
    state = SimpleNamespace(skill_ready=False,burst_ready=False)
    assert "满蓄力" in counter_tip({"element":"火"}, ("希格雯",), ("希格雯",), 1, state)
    state.burst_ready=True
    assert "Q" in counter_tip({"element":"火"}, ("希格雯",), ("希格雯",), 1, state)


def test_missing_guide_explains_only_actual_planned_buttons():
    from pojun.games.genshin_theater.online_choice import _display_checked
    from pojun.games.genshin_theater.manual_guide import GuidedRotation
    keys = GuidedRotation(["希格雯 E","恰斯卡 E","恰斯卡 重击@9"], [])
    source = list(keys)
    context = dict(enemies=["深渊咏者·渊火"], team_plan=dict(primary="恰斯卡"))
    result = _display_checked(keys, context)
    assert list(result) == source
    assert "希格雯 E" in result.guide[0] and "Q" not in "".join(result.guide)
    assert "手动" in result.guide[1] and "恰斯卡" in result.guide[2]
