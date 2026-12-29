"""Synthetic grids exercise the same fast path as the real battle roster."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from pojun.core import avatar_matcher
from pojun.games.genshin_theater import roster_scan as scan


@pytest.fixture
def match(monkeypatch):
    scan._identify.cache_clear()
    def infer(bgr):
        red = int(bgr[40, 40, 2])
        return SimpleNamespace(matched=True, score=.96, is_disabled=False,
                               character_key=str(red))
    mock = Mock(side_effect=infer)
    monkeypatch.setattr(avatar_matcher, "match_avatar", mock)
    yield mock
    scan._identify.cache_clear()


def grid(values, vigor, level):
    frame = Image.new("RGB", (2560, 1440), "#393a3f")
    draw = ImageDraw.Draw(frame)
    for i, value in enumerate(values):
        x = round(268 + i * 180.8)
        draw.rectangle((x-77, 560, x+76, 714), fill=(value, 90, 80))
        draw.rectangle((x-70, 719, x+70, 750), fill=(level+150, 240, 230))
        for off in (-14, 14)[:vigor]:
            draw.rectangle((x+off-5, 692, x+off+5, 713), fill="#fff2aa")
    return frame


def test_new_face_only_and_independent_vigor_level(monkeypatch, match):
    def levels(ocr, strips):
        return {s: f"Lv.{s[2][-3]-150}" for s in strips}
    monkeypatch.setattr(scan, "_recognize", levels)
    first = scan.scan_battle_roster(grid([75, 105, 135], 2, 90))
    assert [c["name"] for c in first] == ["75", "105", "135"]
    assert match.call_count == 3
    second = scan.scan_battle_roster(grid([76, 165, 135], 1, 80))
    assert [c["name"] for c in second] == ["75", "165", "135"]
    assert match.call_count == 4
    assert all((c["vigor"], c["level"]) == (2, 90) for c in first)
    assert all((c["vigor"], c["level"]) == (1, 80) for c in second)
    third = scan.scan_battle_roster(grid([200, 135, 165, 76], 2, 80))
    assert [c["name"] for c in third] == ["200", "135", "165", "75"]
    assert match.call_count == 5


def test_bounded_and_no_gradual_drift(match):
    def read(red):
        return scan._identify(bytes([red, 90, 70]) * (115 * 115))
    assert [read(v) for v in (100, 104, 108)] == ["100", "100", "108"]
    for i in range(128):
        scan._identify(bytes([i*10 % 250, i//25*15, 0]) * (115 * 115))
    assert scan._identify.cache_info().currsize == 96
    assert len(scan._identify._faces) == 96


def test_parallel_slots_keep_levels_even_when_a_face_is_unknown_or_repeated(monkeypatch):
    screen = grid([75, 105, 135, 165, 195], 2, 90)
    draw = ImageDraw.Draw(screen)
    for i in range(5):
        center = round(268 + i * 180.8)
        draw.rectangle((center-70, 719, center+70, 750), fill=(220+i, 240, 230))
    names = {75: "甲", 105: "", 135: "甲", 165: "乙", 195: "丙"}
    monkeypatch.setattr(scan, "_identify", lambda rgb: names[rgb[3*(40*115+40)]])
    monkeypatch.setattr(scan, "_recognize",
                        lambda _, strips: {s: f"Lv.{s[2][-3]-150}" for s in strips})
    result = scan.scan_battle_roster(screen)
    assert [(r["name"], r["level"]) for r in result] == [("甲", 70), ("乙", 73), ("丙", 74)]
