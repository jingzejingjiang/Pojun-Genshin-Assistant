"""Adversarial robustness regression tests for vision, OCR, and HUD probes."""
from __future__ import annotations

import pytest
from PIL import Image

from pojun.core.resolution_adapter import ResolutionAdapter
from pojun.fast_vision import FastHudAnalyzer, _mean_std_stats
from pojun.games.genshin_theater.card_ocr import (
    THEATER_3CARD_TITLE_RECTS_1080P,
    _scale_rect,
    detect_card_screen_heuristic,
)
from pojun.games.genshin_theater.hud_geometry import (
    GENSHIN_1080P_HUD,
    detect_burst_ready,
    detect_verdant_dew_shift_px,
    scan_boss_hp_ratio,
)
from pojun.games.genshin_theater.party_reader import PartyReader
from pojun.importers.ocr_inventory import inventory_roles


@pytest.mark.parametrize("mode", ["RGBA", "L", "P", "CMYK"])
def test_non_rgb_modes_do_not_crash_heuristics(mode: str) -> None:
    im = Image.new(mode, (640, 360))
    assert detect_card_screen_heuristic(im) is False
    sig = _mean_std_stats(im)
    assert len(sig) == 9


@pytest.mark.parametrize(
    "width,height",
    [
        (1920, 1080),
        (1280, 720),
        (2560, 1080),
        (3440, 1440),
        (1920, 1200),
        (2560, 1368),
        (1280, 752),
    ],
)
def test_card_ocr_scale_rect_matches_center_anchored_adapter(width: int, height: int) -> None:
    rect = THEATER_3CARD_TITLE_RECTS_1080P[0]
    expected = (
        ResolutionAdapter(width, height)
        .map_ref(rect.x, rect.y, rect.x + rect.w, rect.y + rect.h, anchor="center")
        .as_tuple()
    )
    assert _scale_rect(rect, width, height) == expected


@pytest.mark.parametrize(
    "color",
    [
        (0, 0, 0),
        (255, 255, 255),
        (255, 200, 120),
    ],
)
def test_uniform_and_warm_flash_frames_do_not_trigger_false_hud_ready(color: tuple[int, int, int]) -> None:
    im = Image.new("RGB", (640, 360), color)
    obs = FastHudAnalyzer().analyze_image(im, timestamp_ms=0)
    assert obs.active_slot is None
    assert obs.skill_e_ready is False
    assert obs.skill_q_ready is False
    assert obs.burst_ready_slots == []


def test_solid_black_frame_does_not_report_burst_ready() -> None:
    im = Image.new("RGB", (640, 360), (0, 0, 0))
    assert detect_burst_ready(im, GENSHIN_1080P_HUD) is False


def test_verdant_dew_shift_tolerates_1px_jitter_and_compression() -> None:
    im = Image.new("RGB", (1920, 1080), (20, 20, 24))
    for badge in GENSHIN_1080P_HUD.avatar_index_badges[:3]:
        left, top, _, _ = badge.to_pixels(1920, 1080)
        # Shifted +1px in both axes and slightly dimmed from JPEG ringing (246 vs 252)
        im.putpixel((left + 3, top - 4), (246, 246, 246))
    assert detect_verdant_dew_shift_px(im, GENSHIN_1080P_HUD) == -14


def test_boss_hp_ratio_survives_scanline_dropout_and_mild_dimming() -> None:
    def make_bar(color: tuple[int, int, int], drop_mid: bool = False) -> Image.Image:
        im = Image.new("RGB", (1920, 1080), (25, 25, 30))
        x1, y1, x2, y2 = GENSHIN_1080P_HUD.boss_hp_bar_rect.to_pixels(1920, 1080)
        fill_x2 = x1 + int((x2 - x1) * 0.65)
        mid_y = y1 + (y2 - y1) // 2
        for y in range(y1, y2):
            if drop_mid and y == mid_y:
                continue
            for x in range(x1, fill_x2):
                im.putpixel((x, y), color)
        return im

    assert scan_boss_hp_ratio(make_bar((210, 45, 45), drop_mid=True)) == pytest.approx(0.65, abs=0.01)
    assert scan_boss_hp_ratio(make_bar((164, 35, 35))) == pytest.approx(0.65, abs=0.01)


def test_party_reader_rejects_degenerate_height_partial_frame() -> None:
    reader = PartyReader(None, lambda _: "")
    reader.submit(Image.new("RGB", (1280, 10), (0, 0, 0)), 1000)
    assert reader._last != 1000


def test_inventory_roles_tolerates_malformed_level_and_missing_slot_key() -> None:
    payload = {
        "characters": [
            {"key": "Amber", "level": "90"},
            {"key": "Lisa", "level": None},
            {"key": "Kaeya", "level": True},
            {"key": "Jean", "level": 80},
        ],
        "weapons": [{"location": "Jean"}],
        "artifacts": [
            {"location": "Jean"},
            {"location": "Jean", "slotKey": "flower"},
            {"location": "Jean", "slotKey": "plume"},
            {"location": "Jean", "slotKey": "sands"},
            {"location": "Jean", "slotKey": "goblet"},
            {"location": "Jean", "slotKey": "circlet"},
        ],
    }
    owned, eligible, equipped = inventory_roles(payload)
    assert owned == {"amber", "lisa", "kaeya", "jean"}
    assert eligible == {"jean"}
    assert equipped == {"jean"}
