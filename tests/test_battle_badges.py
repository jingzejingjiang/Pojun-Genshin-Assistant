"""Battle badges are optional positive evidence, independent of the portrait cache."""
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from pojun.games.genshin_theater import roster_scan as scan


def grid():
    image = Image.new("RGB", (2560, 1440), "#393a3f")
    pen = ImageDraw.Draw(image)
    for i, color in enumerate((None, "#df7391", "#3c9d94", "#df7391", None)):
        x = round(268 + i * 180.8)
        pen.rectangle((x - 77, 553, x + 76, 709), fill=(50 + i * 25, 85, 80))
        pen.rectangle((x - 70, 712, x + 70, 743), fill="#efeee5")
        pen.rectangle((x - 20, 685, x - 10, 706), fill="#fff2aa")
        if color:
            pen.rounded_rectangle((x + 30, 546, x + 85, 578), radius=13, fill=color)
            for dx in (40, 61):
                pen.rectangle((x + dx, 552, x + dx + i + 6, 568), fill="white")
        if i == 4:
            pen.rectangle((x + 40, 548, x + 76, 587), fill="#b5ea31")
            pen.text((x + 55, 553), "4", fill="black")
    return image


def test_batch_alignment_named_badges_and_unknowns(monkeypatch):
    def recognize(_, strips):
        candidates = [s for s in strips if s[0] == 51]
        assert len(candidates) == 3
        return {**{s: "Lv.90" for s in strips if s[0] == 96},
                **dict(zip(candidates, ["试用", "助 演", "试"]))}
    reader = Mock(side_effect=recognize)
    monkeypatch.setattr(scan, "_recognize", reader)
    # Unknown first face cannot shift the badges to the next character.
    keys = {50: "", 75: "甲", 100: "乙", 125: "丙", 150: "丁"}
    monkeypatch.setattr(scan, "_identify", lambda rgb: keys[rgb[3 * (40 * 115 + 40)]])
    cards = scan.scan_battle_roster(grid())
    reader.assert_called_once()
    assert cards == [
        dict(name="甲", level=90, vigor=1, trial=True),
        dict(name="乙", level=90, vigor=1, is_friend_support=True),
        dict(name="丙", level=90, vigor=1),
        dict(name="丁", level=90, vigor=1),
    ]


def test_color_without_text_never_implies_trial(monkeypatch):
    monkeypatch.setattr(scan, "_recognize", lambda *_: {})
    monkeypatch.setattr(scan, "_identify", lambda rgb: str(rgb[3 * (40 * 115 + 40)]))
    assert all(set(card) == {"name", "level", "vigor"} for card in scan.scan_battle_roster(grid()))


@pytest.mark.parametrize("width", [2560, 1920, 1280])
def test_recorded_trial_badge_when_fixture_present(width):
    source = Path(__file__).resolve().parents[1] / "data/field_tests/20261229/battle-team.png"
    if not source.exists():
        pytest.skip("local game fixture unavailable")
    pytest.importorskip("rapidocr_onnxruntime")
    with Image.open(source) as frame:
        cards = scan.scan_battle_roster(frame.resize((width, width * 9 // 16)))
    assert len(cards) == 8
    assert [i for i, card in enumerate(cards) if card.get("trial")] == [5]
    assert not any(card.get("is_friend_support") for card in cards)
