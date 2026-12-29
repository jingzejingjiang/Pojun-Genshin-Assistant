"""Single-frame OCR tests. Saved captures are local and optional."""
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from pojun.games.genshin_theater.combat_observer import _tile
from pojun.games.genshin_theater.combat_progress import _templates
from pojun.games.genshin_theater.skill_timer import read_remaining_ms


def _timer():
    tile = np.zeros((34, 76, 3), dtype=np.uint8)
    for x in (17, 43):
        glyph = _templates(19, "")["4"][1:-1, 2:-2]
        tile[7:26, x:x+glyph.shape[1]] = glyph[:, :, None]
    tile[22:26, 35:39] = 255
    return tile


def test_require_visible_decimal_and_two_unambiguous_digits():
    tile = _timer()
    assert read_remaining_ms(tile) == 4400
    for start, end in [(35,39), (17,30), (43,50)]:
        broken = tile.copy()
        broken[:, start:end] = 0
        assert read_remaining_ms(broken) is None
    assert read_remaining_ms(np.roll(tile, 10, axis=1)) is None


def test_lit_skills_and_invalid_inputs_are_unknown():
    for value in (0, 210, 244, 255):
        assert read_remaining_ms(np.full((50,110,3), value, np.uint8)) is None
    for invalid in (None, _timer()[:4], _timer()[:,:,0], _timer().astype(float)):
        assert read_remaining_ms(invalid) is None


@pytest.mark.parametrize("filename,e,q", [
    ("skill-cooldown.png", 4400, None),
    ("game-1798480371564529100.jpg", 28000, None),
    ("game-1798480971951128100.jpg", None, 13200),
    ("game-1798481656665806500.jpg", 2500, 12000),
    ("game-1798482039081963400.jpg", 4200, 13000),
    ("game-1798482350852453900.jpg", None, 1100),
    ("game-1798483285375653800.jpg", 3200, 6000),
    ("game-1798487679726746100.jpg", 1800, 14000),
    ("game-1798488274964213000.jpg", 19700, None),
    ("game-1798489090927332200.jpg", None, 9400),
])
def test_saved_skill_crops(filename, e, q):
    path = Path(__file__).resolve().parents[1] / "data/field_tests/20261229" / filename
    if not path.is_file():
        pytest.skip("local game capture unavailable")
    with Image.open(path) as frame:
        for box, expected in [((2228,1306,2304,1340), e), ((2370,1274,2480,1324), q)]:
            tile = _tile(frame, box)
            assert read_remaining_ms(tile) == expected
            for scale in (.5, .75):
                small = cv2.resize(tile, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                assert read_remaining_ms(small) in (None, expected)
