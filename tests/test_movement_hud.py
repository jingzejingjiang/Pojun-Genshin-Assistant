"""Local combat HUD checks. No game client or model access."""
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from pojun.games.genshin_theater.movement_hud import flight_controls


def _hud(directions=("down", "up"), keys=True, size=(1280, 720)):
    image = Image.new("RGB", size, (55, 70, 100))
    up = Image.new("RGB", (24, 36), (55, 70, 100))
    draw = ImageDraw.Draw(up)
    draw.line([(12, 10), (11, 13), (4, 17), (7, 9), (12, 3), (17, 8), (20, 14)],
              fill="white", width=3)
    draw.line([(20, 16), (14, 19), (9, 23), (9, 27), (12, 32), (14, 31)],
              fill="white", width=3)
    for x, direction in zip((size[0]-286, size[0]-217), directions):
        if direction:
            glyph = up if direction == "up" else up.transpose(Image.Transpose.ROTATE_180)
            image.paste(glyph, (x - 12, 643))
        if keys:
            key = ImageDraw.Draw(image)
            key.rounded_rectangle((x-21, 685, x+21, 700), radius=2, fill="white")
            key.text((x-15, 686), "Ctrl" if x == size[0]-286 else "Space", fill="black")
    return image


@pytest.mark.parametrize("width", (1280, 1680))
def test_both_controls_required_on_widescreen_and_standard(width):
    hud = _hud(size=(width, 720))
    assert flight_controls(hud)
    assert flight_controls(hud.resize((width * 2, 1440)))


@pytest.mark.parametrize("controls", [
    ("down", None), (None, "up"), ("up", "up"), ("up", "down"), ("down", "down"),
])
def test_missing_or_reversed_glyphs_rejected(controls):
    assert not flight_controls(_hud(controls))


def test_keycaps_required_and_blank_frames_ignored():
    assert not flight_controls(_hud(keys=False))
    for frame in (None, Image.new("L", (1280, 720), 255), Image.new("RGB", (2, 1))):
        assert not flight_controls(frame)


@pytest.mark.parametrize("name", ["skill-cooldown.png", "game-1798480371564529100.jpg"])
def test_saved_ground_hud(name):
    path = Path(__file__).resolve().parents[1] / "data/field_tests/20261229" / name
    if not path.is_file():
        pytest.skip("local game capture unavailable")
    with Image.open(path) as frame:
        assert not flight_controls(frame)
