import pytest
from PIL import Image, ImageDraw, ImageFilter

from pojun.games.genshin_theater import battle_meter as bm, combat_telemetry as ct


def _frame(*, boss=True, shield=True):
    image = Image.new("RGB", (2560, 1440), (82, 132, 162))
    draw = ImageDraw.Draw(image)
    if boss:
        draw.rectangle((1012, 109, 1480, 120), (249, 85, 85))
        draw.rectangle((928, 102, 969, 112), "white")
        draw.rectangle((1190, 36, 1350, 49), "white")
    if shield:
        draw.rectangle((1018, 130, 1343, 137), (255, 217, 98))
    return image


def _read(meter, frame, stamp):
    meter._checked = stamp
    errors = []
    meter._read_health(frame, stamp, meter._epoch, errors, False)
    assert not errors
    return meter.feedback(stamp).get("shield_state")


@pytest.mark.parametrize("width", (2560, 1920, 1600, 1280, 960))
def test_shield_disappears_and_reappears_only_after_fresh_evidence(width):
    meter = bm.BattleMeter(None, "light")
    size = width, width * 9 // 16
    gold = _frame().resize(size)
    clear = _frame(shield=False).resize(size)
    assert _read(meter, gold, 0) is None
    assert _read(meter, gold, 100) == "present"
    assert meter.feedback(100)["shield_percent"] == 62
    assert "敌盾 62%" in meter._text(100)
    assert _read(meter, clear, 200) is None
    assert _read(meter, gold, 300) is None
    assert _read(meter, gold, 400) == "present"
    assert _read(meter, clear, 500) is None
    assert _read(meter, clear, 600) is None
    assert _read(meter, clear, 700) == "absent"
    assert "未见黄盾" in meter._text(700)
    assert "shield_percent" not in meter.feedback(700)
    assert _read(meter, gold, 800) is None
    assert _read(meter, gold, 900) == "present"
    assert "shield_state" not in meter.feedback(1201)
    assert "shield_percent" not in meter.feedback(1201)
    assert "敌盾" not in meter._text(1201)


def test_ambiguous_and_missing_evidence_break_negative_sequence():
    meter = bm.BattleMeter(None, "light")
    clear = _frame(shield=False)
    partial = _frame()
    ImageDraw.Draw(partial).rectangle((1016, 130, 1170, 137), (82, 132, 162))
    tiny = clear.copy()
    ImageDraw.Draw(tiny).rectangle((1018, 130, 1021, 137), (255, 217, 98))
    for frame in (partial, tiny, _frame(boss=False), _frame().filter(ImageFilter.GaussianBlur(5))):
        meter.reset()
        assert _read(meter, clear, 0) is None
        assert _read(meter, clear, 100) is None
        assert _read(meter, frame, 200) is None
        assert _read(meter, clear, 300) is None
        assert _read(meter, clear, 400) is None
        assert _read(meter, clear, 500) == "absent"


@pytest.mark.parametrize("color", ("white", "black", (255, 217, 98)))
def test_flash_or_occlusion_is_not_negative_evidence(color):
    frame = _frame()
    ImageDraw.Draw(frame).rectangle((1016, 124, 1544, 145), color)
    assert ct.boss_shield_sample(frame) is None


def test_shield_samples_do_not_cross_resets_track_changes_or_long_gaps(monkeypatch):
    meter = bm.BattleMeter(None, "light")
    row = dict(x=1010, y=109, width=540, height=12, percent=60, boss=True, shield_clear=True)
    monkeypatch.setattr(bm, "_health", lambda _: [row.copy()])
    for stamp in (0, 100, 500, 600):
        assert _read(meter, None, stamp) is None
    row["percent"] = 95
    assert _read(meter, None, 700) is None
    assert _read(meter, None, 800) is None
    meter.reset()
    assert _read(meter, None, 900) is None
    assert _read(meter, None, 1000) is None
    assert _read(meter, None, 1100) == "absent"
    assert "shield_state" not in meter.feedback(1401)
    del row["shield_clear"]
    for stamp in (1200, 1300, 1400):
        assert _read(meter, None, stamp) is None
