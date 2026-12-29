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
