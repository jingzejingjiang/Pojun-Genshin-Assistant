import json
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw
import pytest

from pojun.core.plugin import HudSnapshot
from pojun.hub_api import HubApiServer
from pojun.games.genshin_theater import battle_meter as bm, online_choice, target_locator, element_response
from pojun.games.genshin_theater.battle_orders import BattleOrders, OrderChannel, interpret
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.combat_director import CombatDirector


NAMES = list("甲乙丙丁")
PARTY = dict(enumerate(NAMES, 1))
CONTEXT = dict(act=8, enemies=["目标"])


def post(channel, op="chat", **values):
    s = channel.status()
    return channel.apply(dict(session=s["session"], revision=s["revision"], op=op, **values))


def scene(orders, stamp, shield=None, track=1, hp=None):
    checks = dict(shield_state=shield, target_hp=hp)
    orders.update(stamp, NAMES, CONTEXT, dict(boss_track=track), checks, {})
    return checks.get("hold_q")


def test_parse():
    assert interpret("破盾后再开大", NAMES) == dict(mode="after_shield", slot=0)
    assert interpret("2号位，先别开Q", NAMES) == dict(mode="hold", slot=2)
    assert interpret("丙敌人血量到30％再开大", NAMES) == dict(mode="hp", slot=3, percent=30)
    for phrase in ("不要等破盾后再开大", "甲和乙留大", "4号留大并切2号", "5号留大", "执行脚本", "敌人0%再开大"):
        with pytest.raises(ValueError):
            interpret(phrase, NAMES)


def test_fresh_same_track_and_no_carryover(tmp_path):
    c = OrderChannel(tmp_path/"config.json")
    o = BattleOrders(c)
    scene(o, 0)
    s = post(c, text="破盾后再开大")
    assert s["pending"]
    assert scene(o, 100, "absent") == 0
    assert not c.status()["pending"]
    assert scene(o, 200, "present") == 0
    assert scene(o, 300, "absent", 2) == 0
    assert scene(o, 400, "present", 2) == 0
    assert scene(o, 500, None, 2) == 0
    assert scene(o, 600, "absent", 2) is None
    assert scene(o, 700, "present", 2) == 0
    o.reset()
    assert not c.status()["active"]
    assert scene(o, 800) is None
    with pytest.raises(ValueError):
        c.apply(dict(op="undo", session=s["session"], revision=1))


def test_header_skip_no_stale_or_multiple_targets(tmp_path, monkeypatch):
    meter = bm.BattleMeter(None)
    c = OrderChannel(tmp_path/"config.json")
    orders = BattleOrders(c)
    scene(orders, 0)
    post(c, text="2号敌方血量到30%再开大")
    row = dict(boss=True, x=30, y=10, width=60, height=4, percent=30, shield_percent=40)
    monkeypatch.setattr(bm, "_health", lambda f: [row])
    image = Image.new("RGB", (300, 200))
    for t in (0, 100):
        meter._checked = t
        meter._read_health(image, t, meter._epoch, [], False)
    data = meter.feedback(100)
    assert data["boss_track"] and data["shield_state"] == "present"
    assert scene(orders, 100, hp=bm.single_target_hp(data)) is None
    assert scene(orders, 200, hp=bm.single_target_hp(dict(data, visible_count=2))) == 2
    assert scene(orders, 500, hp=bm.single_target_hp(meter.feedback(500))) == 2
    post(c, "clear")
    assert scene(orders, 600) is None
    post(c, "undo")
    assert scene(orders, 700) == 2
    post(c, "undo")
    assert scene(orders, 800) is None


def test_late_translation_cannot_overwrite_and_invalid_output_cannot_execute(tmp_path, monkeypatch):
    c = OrderChannel(tmp_path/"config.json")
    orders = BattleOrders(c)
    scene(orders, 0)
    def late(*args, **kwargs):
        post(c, text="4号留大")
        return dict(mode="hold", slot=1)
    monkeypatch.setattr(online_choice, "_ask_json", late)
    with pytest.raises(ValueError, match="已有变动"):
        post(c, text="把第一位的爆发省下来", online=True)
    monkeypatch.setattr(online_choice, "_ask_json", lambda *a, **k: dict(mode="hold",slot=1,key="F8"))
    with pytest.raises(ValueError):
        post(c, text="把第一位的爆发省下来", online=True)
    assert scene(orders, 100) == 4
    assert c.status()["revision"] == 1


@pytest.mark.parametrize("hold, expected", [(0, "E"), (1, "E"), (2, "切人")])
def test_coach_skips_held_burst_before_switch(hold, expected):
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(NAMES, ["甲 Q","乙 E","丙 E","丁 E"])
    snap = HudSnapshot("test","combat", active_slot=2, skill_ready=True, burst_ready=True,
                       extra={"checks":{"hold_q":hold}})
    cmd = coach.update(snap, PARTY, 100)["automation"]
    assert cmd["action"] == expected
    if expected == "E":
        assert cmd["slot"] == 2


def test_no_legal_action_no_loop():
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(NAMES, [n+" Q" for n in NAMES])
    snap = HudSnapshot("test","combat",active_slot=1,burst_ready=True, extra={"checks":{"hold_q":0}})
    assert not coach.update(snap, PARTY, 100).get("automation")
    snap.extra["checks"] = {}
    assert coach.update(snap, PARTY, 200)["automation"]["action"] == "Q"


def test_target_crop_twice_reject_duplicates_expire_and_change(tmp_path, monkeypatch):
    pytest.importorskip("cv2")
    monkeypatch.setattr(target_locator, "TEMPLATES", tmp_path)
    image = Image.new("RGB", (960, 540))
    draw = ImageDraw.Draw(image)
    draw.ellipse((400,200,439,239), fill="white")
    draw.line((400,200,439,239), fill="black", width=4)
    label = "目标"
    tile = image.crop((400,200,440,240))
    assert target_locator.locate(image, label)["state"] == "no_template"
    tile.save(tmp_path/(label+".png"))
    meter = bm.BattleMeter(None)
    meter.track_target(label, 0)
    monkeypatch.setattr(meter, "_read_health", lambda *a: {"boss_percent":80})
    monkeypatch.setattr(bm, "_progress", lambda *a: {})
    monkeypatch.setattr(bm, "_target_prompt", lambda *a: True)
    for t in (100,400):
        meter._checked = t
        meter._read(image, t, meter._epoch)
        pos = meter.target_location(label,t)
        if t == 100:
            assert pos == {"state":"candidate"} and meter.track_target(label, 100)
    assert pos["state"] == "located" and abs(pos["x"]-420/960)<.01
    assert meter.target_location(label,1000)["state"] == "unknown"
    meter.track_target("",450)
    assert not meter.track_target(label,500)
    assert meter.target_location(label,500)["state"] == "unknown"
    image.paste(tile, (600,200))
    assert target_locator.locate(image,label)["state"] == "ambiguous"
    ev = element_response.target_event(["蕴光月守宫"], NAMES)
    assert ev["label"] == "月锚岩" and not ev["actors"]


def test_release_requires_debounced_clear_and_rearms(tmp_path, monkeypatch):
    c = OrderChannel(tmp_path/"config.json")
    orders = BattleOrders(c)
    meter = bm.BattleMeter(None)
    image = Image.new("RGB", (300, 200))
    bar = dict(x=10, y=20, width=100, height=6, percent=80, boss=True)
    scene(orders, 0)
    post(c, text="破盾后再开大")
    def sample(t, **evidence):
        monkeypatch.setattr(bm, "_health", lambda f: [dict(bar, **evidence)])
        meter._checked = t
        meter._read_health(image, t, meter._epoch, [], False)
        reading = meter.feedback(t)
        return scene(orders, t, reading.get("shield_state"), reading["boss_track"])
    assert sample(100, shield_percent=42) == 0
    assert sample(200, shield_percent=41) == 0
    assert sample(300, shield_clear=True) == 0
    assert sample(400) == 0
    assert sample(500, shield_clear=True) == 0
    assert sample(600, shield_clear=True) == 0
    assert sample(700, shield_clear=True) is None
    assert sample(800, shield_percent=100) == 0


def test_prompt_alone_never_redirects(tmp_path):
    c = OrderChannel(tmp_path/"config.json")
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(NAMES, [n+" E" for n in NAMES])
    director = CombatDirector(coach, Mock(), Mock(), BattleOrders(c))
    director.meter.feedback.return_value = {}
    director.meter.remaining.return_value = 55
    director.meter.track_target.return_value = True
    event = dict(label="测试目标", cue="瞄准目标", actors=("乙",))
    with patch("pojun.games.genshin_theater.combat_director.CombatObserver.observe", return_value={}), \
            patch.object(element_response, "target_event", return_value=event):
        for i, position in enumerate(({"state":"no_template"}, {"state":"located","x":0.1,"y":0.2})):
            director.meter.target_location.return_value = position
            snap = HudSnapshot("test", "combat", active_slot=1, skill_ready=True, extra={})
            director.step(Image.new("RGB",(1280,720)), snap, PARTY, i*400, True, None, CONTEXT, None, "")
            assert bool(snap.extra["checks"].get("counter_actors")) == bool(i)
            assert c.status()["target"]["prompt"] is True


def test_hub_to_director_undo_and_origin(tmp_path):
    cfg = tmp_path / "config.json"
    server = HubApiServer(config_path=cfg, db_path=tmp_path/"accounts.db")
    server.backend.stop_overlay = Mock()
    server.start_background()
    url = server.url + "api/battle"
    def call(body=None, origin=None):
        headers = {"Content-Type":"application/json"}
        if origin:
            headers["Origin"] = origin
        req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None, headers=headers)
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.load(r)
    try:
        assert not call()["active"]
        coach = CombatCoach(online_only=True)
        assert coach.set_online_rotation(NAMES, [n+" Q" for n in NAMES])
        director = CombatDirector(coach, Mock(), Mock(), BattleOrders(OrderChannel(cfg)))
        director.meter.feedback.return_value = {}
        director.meter.remaining.return_value = 55
        def tick(now):
            snap = HudSnapshot("test", "combat", active_slot=1, burst_ready=True, extra={})
            with patch("pojun.games.genshin_theater.combat_director.CombatObserver.observe", return_value={}):
                return director.step(Image.new("RGB",(1280,720)), snap, PARTY, now, True, None, CONTEXT, None, "")
        assert tick(0)["automation"]["action"] == "Q"
        s = call()
        assert s["slot"] == 1 and s["burst_ready"] is True
        payload = dict(op="set", session=s["session"], revision=0, rule=dict(mode="hold",slot=0))
        with pytest.raises(urllib.error.HTTPError) as exc:
            call(payload, "https://example.invalid")
        assert exc.value.code == 403
        assert call(payload)["pending"]
        assert not tick(100).get("automation")
        assert call()["applied"] == 1
        call(dict(op="undo", session=s["session"], revision=1))
        assert tick(200)["automation"]["action"] == "Q"
        director.reset()
        assert not call()["active"]
    finally:
        server.close()
