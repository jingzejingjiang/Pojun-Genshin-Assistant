from PIL import Image, ImageDraw
from pojun.games.genshin_theater import battle_meter as bm, combat_telemetry as ct
from pojun.games.genshin_theater.combat_director import CombatReport, _validation_detail
from pojun.games.genshin_theater.online_choice import _shield_advice


def test_yellow_track_requires_boss_and_contiguous_fill(monkeypatch):
    frame = Image.new("RGB",(2560,1440))
    draw = ImageDraw.Draw(frame)
    gold = (255,217,98)
    draw.rectangle((1018,130,1279,137),fill=gold)
    assert not bm._health(frame)
    monkeypatch.setattr(ct,"theater_boss",lambda _: 87)
    assert bm._health(frame)[0]["shield_percent"] == 50
    draw.rectangle((1210,130,1240,137),fill="black")
    assert "shield_percent" not in bm._health(frame)[0]
    draw.rectangle((1016,120,1544,145),fill=gold)
    assert "shield_percent" not in bm._health(frame)[0]


def test_star_expiry_and_fresh_shield(monkeypatch):
    meter = bm.BattleMeter(None,"light")
    monkeypatch.setattr(bm,"_health",lambda _: [dict(boss=True,percent=87,shield_percent=62,
                                                 x=1010,y=109,width=540,height=12)])
    monkeypatch.setattr(ct,"_stage_clock",lambda _: 28-meter._checked//1000)
    monkeypatch.setattr(bm,"_progress",lambda _: dict(defeated=0,total=1,remaining=0,limit=65))
    for t in range(0,2100,500):
        meter._checked=t
        meter._read(None,t,meter._epoch)
    assert meter.remaining(2000) == 26
    assert meter.objective_snapshot(2000)["star_remaining_s"] == 0
    assert "本幕剩 26秒" in meter._text(2000)
    assert "敌盾 62%" in meter._text(2000)
    assert "敌盾" not in meter._text(2600)
    assert meter.feedback(2000)["shield_percent"] == 62


def test_review_separates_shield_samples_and_drops_missing_evidence():
    report = CombatReport()
    for t in range(0,8100,100):
        report.observe(t,1,{},dict(age_ms=0,boss_percent=87,shield_percent=62,drop_pp=0,compared_count=1),None)
    summary = report.summary(8000)
    assert summary["recent"]["shield_last_percent"] == 62
    assert _shield_advice(dict(combat_feedback=summary))
    report.observe(8100,1,{},dict(age_ms=0,boss_percent=87),None)
    assert "shield_last_percent" not in report.summary(8100)["recent"]
    assert not _shield_advice({})
    assert _shield_advice(dict(enemy_hazards=dict(shield={"unknown":["甲"]})))


def test_flat_hp_with_falling_shield_is_still_progress():
    for loss in (0, 1):
        report = CombatReport()
        for t in range(0, 8100, 100):
            cast = {"confirmed":dict(actor="甲",action="E")} if t in (1000,4000) else {}
            issued = ("甲","E",t) if t % 1000 == 0 else None
            report.observe(t,1,cast,dict(age_ms=0,boss_percent=87,
                           shield_percent=90-loss*(t//1000),drop_pp=0,compared_count=1),issued)
        assert report.needs_review(8000) == (loss == 0)


def test_diagnostics_do_not_echo_arbitrary_exceptions():
    try:
        raise ValueError("untrusted service output")
    except ValueError as error:
        fields = _validation_detail(error)
        assert "line" in fields and "untrusted" not in str(fields)
