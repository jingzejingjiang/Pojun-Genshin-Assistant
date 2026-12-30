"""No game input. Fire positives are synthetic, field replays are non-fire controls."""
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from pojun.games.genshin_theater.enemy_health import read_enemy_bars
from pojun.games.genshin_theater.enemy_shield import read_enemy_shield


def _scene(percent=64, color="#ff7736", *, offset=0):
    frame = Image.new("RGB", (2560,1440), "#74afd5")
    draw = ImageDraw.Draw(frame)
    draw.text((1014,344),"Lv.85",anchor="mm",font_size=27,fill="#d0d0d0")
    draw.polygon([(900,366),(906,360),(1122,360),(1128,366),(1122,372),(906,372)], fill="#48535f")
    draw.polygon([(900,366),(906,360),(999,360),(999,372),(906,372)], fill="#ff5a5a")
    if percent:
        x = 903 + offset
        points = [(x,381),(x+4,377),(x+218,377),(x+222,381),(x+218,385),(x+4,385)]
        draw.polygon(points,fill="#505050")
        end = x + round(2.22*percent)
        shape = points if percent == 100 else points[:2]+[(end,377),(end,385),points[-1]]
        draw.polygon(shape,fill=color)
    return frame


@pytest.mark.parametrize("width",[2560,1920,1600,1280])
@pytest.mark.parametrize("percent",[27,64,100])
def test_use_full_parent_track_not_red_fill(width,percent):
    frame = _scene(percent).resize((width,width*9//16))
    bar, = read_enemy_bars(frame)
    assert abs(bar["percent"]-44)<=2
    sample = read_enemy_shield(frame,bar)
    assert sample and sample["shield_element"]=="火"
    assert abs(sample["shield_percent"]-percent)<=3


@pytest.mark.parametrize("color",["#ff5a5a","#ffdc65","#ffd181","#51aafe","#bd96ff","#ffffff"])
def test_red_yellow_and_uncalibrated_colors_never_classified_as_fire(color):
    frame = _scene(color=color)
    bar, = read_enemy_bars(frame)
    assert read_enemy_shield(frame,bar) is None


@pytest.mark.parametrize("issue",["background","numbers","fragments","offset","above","occluded","stale","no_track"])
def test_require_separate_clean_left_anchored_track(issue):
    frame = _scene(0 if issue in ("background","numbers","fragments","above","no_track") else 64,
                   offset=45 if issue=="offset" else 0)
    bar, = read_enemy_bars(frame)
    draw = ImageDraw.Draw(frame)
    orange="#ff7736"
    if issue=="background":
        draw.rectangle((850,373,1210,454),fill=orange)
    if issue=="numbers":
        draw.text((900,373),"25888884557",font_size=18,fill=orange)
    if issue=="fragments":
        for x in range(903,1100,36):
            draw.rectangle((x,377,x+26,385),fill=orange)
    if issue=="above":
        draw.rectangle((902,348,1118,354),fill=orange)
    if issue=="occluded":
        draw.rectangle((974,375,987,387),fill="white")
    if issue=="stale":
        draw.rectangle((895,357,1134,373),fill="#7dabbe")
    assert read_enemy_shield(frame,bar) is None
    assert read_enemy_shield(frame,dict(bar,boss=True)) is None


@pytest.mark.parametrize("stamp",[1798481645124072600,1798482577898771400,1798482589373108800,
                                  1798485607092495700,1798485643219192100])
def test_field_yellow_tracks_and_fire_effects_not_treated_as_pyro_shields(stamp):
    path = Path(__file__).resolve().parents[1]/"data"/"field_tests"/"20261229"/f"game-{stamp}.jpg"
    if not path.exists():
        pytest.skip("local field sample absent")
    with Image.open(path) as frame:
        bars = read_enemy_bars(frame)
        assert bars
        assert not any(read_enemy_shield(frame,bar) for bar in bars)


def test_green_level_with_pale_fire_fill_and_short_damage_flash():
    image = _scene(64, "#ff9866")
    draw = ImageDraw.Draw(image)
    draw.rectangle((885,320,1140,358),fill="#74afd5")
    draw.text((1014,344),"Lv.92",anchor="mm",font_size=27,fill="#8acd6a")
    draw.rectangle((1046,377,1055,385),fill="#ffcf80")
    draw.rectangle((610,640,890,650),fill="#ff9866")  # detached orange stripe
    bar, = read_enemy_bars(image)
    sample = read_enemy_shield(image, bar)
    assert sample["shield_element"] == "火"
    assert sample["shield_percent"] == pytest.approx(64,abs=2)


def test_local_film_paired_fire_track_and_neighbor_without_shield():
    folder = Path(__file__).resolve().parents[3] / "_tmp" / "pojun-film-20261230"
    path = folder / "game-1798571665823765300.mp4"
    if not path.is_file():
        pytest.skip("local field film unavailable")
    import cv2

    cap = cv2.VideoCapture(str(path))
    try:
        for index in (20,21,22,23,105,244,245):
            cap.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, pixels = cap.read()
            assert ok
            image = Image.fromarray(cv2.cvtColor(pixels,cv2.COLOR_BGR2RGB))
            bars = read_enemy_bars(image)
            assert len(bars) == (2 if index >= 244 else 1)
            samples = [read_enemy_shield(image,bar) for bar in bars]
            if index == 105:
                assert samples == [None]
            else:
                assert samples[0]["shield_element"] == "火"
                assert samples[0]["shield_percent"] == pytest.approx(61 if index >= 244 else 85,abs=2)
                if index >= 244:
                    assert samples[1] is None
    finally:
        cap.release()
