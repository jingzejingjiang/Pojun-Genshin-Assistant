"""Fast health-only probes cannot refresh the OCR gate or compare stale tracks."""
from threading import Event
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import battle_meter as bm
from pojun.games.genshin_theater.enemy_tracker import EnemyTracker


def _bar(hp):
    return dict(x=650, y=245, width=210, height=10, percent=hp)


def test_feedback_published_before_ocr_and_continues_when_ocr_stalls(monkeypatch):
    entered, release = Event(), Event()
    def slow(_):
        entered.set()
        release.wait(3)
        return {"defeated": 0, "total": 4}
    progress = Mock(side_effect=slow)
    monkeypatch.setattr(bm, "_progress", progress)
    monkeypatch.setattr(bm, "_health", lambda f: [_bar(f)])
    meter = bm.BattleMeter(None, "light")
    meter.observe(90, 0)
    try:
        assert entered.wait(1)
        assert meter.feedback(5)["lowest_hp"] == 90
        meter.observe(80, 100)
        meter._fast.join(1)
        assert meter.feedback(120)["drop_pp"] == 10
        assert progress.call_count == 1 and not meter.active(120)
    finally:
        release.set()
        meter._worker.join(2)
    assert meter.feedback(140)["lowest_hp"] == 80


def test_objective_cadence_and_gate_ignore_extra_hp_samples(monkeypatch):
    progress = Mock(return_value={"defeated": 1, "total": 4})
    health = Mock(return_value=[_bar(90)])
    monkeypatch.setattr(bm, "_progress", progress)
    monkeypatch.setattr(bm, "_health", health)
    meter = bm.BattleMeter(None, "light")
    for t in (0, 100, 200, 300):
        meter.observe(object(), t)
        meter._worker.join(1)
        if meter._fast:
            meter._fast.join(1)
        assert meter.active(t) == (t >= 100)
    assert progress.call_count == 2 and health.call_count == 4
    assert meter.objective_snapshot(300)["count_age_ms"] == 200
    assert not meter.active(1210)


@pytest.mark.parametrize("reset", [False, True])
def test_late_fast_read_cannot_overwrite_new_sample_or_reset(monkeypatch, reset):
    entered, release = Event(), Event()
    def slow(f):
        if f == 80:
            entered.set()
            release.wait(3)
        return [_bar(f)]
    monkeypatch.setattr(bm, "_progress", lambda _: {})
    monkeypatch.setattr(bm, "_health", slow)
    meter = bm.BattleMeter(None, "light")
    meter.observe(90, 0)
    meter._worker.join(1)
    meter.observe(80, 100)
    try:
        assert entered.wait(1)
        if reset:
            meter.reset()
        else:
            meter.observe(70, 300)
            meter._worker.join(1)
    finally:
        release.set()
        meter._fast.join(1)
    assert meter.feedback(320).get("lowest_hp") == (None if reset else 70)


def test_slow_drain_is_counted_once_and_never_across_ambiguity():
    tracker = EnemyTracker("light")
    def loss(stamp, hp):
        return tracker.update([_bar(hp)], stamp, (2560, 1440))[0]["drop_pp"]
    assert [loss(t*100, hp) for t, hp in enumerate([90,89,88,87,87,87])] == [None,0,0,3,0,0]
    assert loss(600, 86) == 0
    tracker.update([], 700, (2560, 1440))
    assert loss(800, 84) is None
    assert loss(900, 83) == 0
    assert loss(1000, 84) == 0
    assert loss(1100, 82) == 0
    assert loss(1900, 81) is None


@pytest.mark.parametrize("step,scale", [(1, .75), (1, .5), (2, 1)])
def test_saturated_effects_and_sparse_bottom_edge_keep_native_grid(step, scale):
    import cv2
    import numpy as np
    from PIL import Image
    from pojun.games.genshin_theater.enemy_health import _red_rows

    for dense in (True, False):
        height, width = 91, 130
        rgb = np.zeros((height*step, width*step, 3), dtype=np.uint8)
        if dense:
            rng = np.random.default_rng(137)
            rgb[rng.random(rgb.shape[:2]) > .5] = (240, 80, 90)
        else:
            rgb[-7*step:, 14:90] = (240, 80, 90)
            rgb[:5*step, 10:20] = (240, 80, 90)
        frame = Image.fromarray(rgb)
        expected = np.asarray(frame.resize((width, height), Image.Resampling.NEAREST))
        expected = cv2.inRange(expected, (225,45,50), (255,117,119))
        assert np.array_equal(expected, _red_rows(frame, width, height, step, scale))
