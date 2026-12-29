"""Only synthetic readings. The top clock is separate from the star objective."""
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import battle_meter as bm


@pytest.fixture
def sample(monkeypatch):
    log = Mock()
    meter = bm.BattleMeter(log)
    progress = Mock()
    monkeypatch.setattr(bm, "_progress", progress)
    monkeypatch.setattr(bm, "_health", lambda _: [])
    monkeypatch.setattr(bm, "_defense", lambda *_: None)

    def submit(ms, top, **raw):
        progress.return_value = dict(elapsed=top, **raw)
        meter.observe(object(), ms)
        meter._worker.join(2)
        assert not meter._worker.is_alive()
        return meter.remaining(ms)
    return meter, submit, log


def test_top_countdown_needs_two_credible_drops_and_never_arms_combat(sample):
    meter, submit, _ = sample
    assert submit(0, 120) is None
    assert submit(350, 119) is None
    assert submit(700, 119) is None
    assert submit(1350, 118) == 118
    assert not meter.active(1350)
    assert meter.observe(None, 1350) == ""
    assert meter.objective_snapshot(1350)["star_remaining_s"] is None
    assert meter.remaining(1349) is None
    assert meter.remaining(3051) is None
    meter.reset()
    assert submit(1650, 117) is None


@pytest.mark.parametrize("sequence", [
    [0, 1, 2, 3, 4], [12, 12, 12, 12, 12], [9, 10, 9, 10, 9],
    [72, 71, 3, 2, 1], [99, 98, 97, 96, 95], [True, -1, 6000, 3.0, "2"],
])
def test_unstable_or_counting_up_never_triggers_a_finisher(sample, sequence):
    _, submit, _ = sample
    for index, value in enumerate(sequence):
        assert submit(350 * index, value, defeated=1, total=3) is None


@pytest.mark.parametrize("bad", [12, 1, 0, True, 10.0])
def test_increase_jump_or_invalid_ocr_revokes_existing_direction(sample, bad):
    _, submit, _ = sample
    submit(0, 12)
    submit(1000, 11)
    assert submit(2000, 10) == 10
    assert submit(2350, bad) is None
    assert submit(2850, 9) is None


def test_ocr_gap_holds_last_observation_without_extrapolation(sample):
    meter, submit, log = sample
    for ms, value in [(0, 13), (1000, 12), (2000, 11), (2600, None), (3300, None)]:
        submit(ms, value, defeated=2, total=3)
    assert meter.remaining(3680) == 11
    assert meter.remaining(3701) is None
    # Two short gaps near the end of an observed countdown. A fresh sample
    # can re-establish the value; no clock is exposed during a stale gap.
    for ms, value in [(4105, 9), (5140, 7), (7176, 5), (7500, 5),
                      (8500, 4), (9500, 3), (10500, 2), (11500, 1), (12500, 0)]:
        assert submit(ms, value, defeated=2, total=3) == value
    assert log.emit.call_args.kwargs["stage_remaining_s"] == 0
    assert log.emit.call_args.kwargs["star_remaining_s"] is None
    assert "本幕剩 0秒" in meter.observe(None, 12500)
    assert "挑战剩" not in meter.observe(None, 12500)
    assert meter.remaining(14201) is None


def test_star_priority_and_defense_are_preserved(sample, monkeypatch):
    meter, submit, _ = sample
    for ms in (0, 1000, 2000):
        assert submit(ms, 90-ms//1000, remaining=23-ms//1000, limit=60) == 23-ms//1000
    snapshot = meter.objective_snapshot(2000)
    assert snapshot["stage_remaining_s"] == 88
    assert snapshot["star_remaining_s"] == 21
    assert meter.observe(None, 2000) == "挑战剩 21秒"
    assert submit(3000, 87) == 21
    assert submit(4000, 86) == 86
    monkeypatch.setattr(bm, "_defense", lambda _, seconds: (90, 35, seconds))
    assert submit(4500, 86) is None
    assert meter.objective_snapshot(4500)["defense_remaining_s"] == 86


def test_frozen_and_expired_direction_cannot_be_reused(sample):
    meter, submit, _ = sample
    submit(0, 12)
    submit(1000, 11)
    assert submit(2000, 10) == 10
    assert submit(3400, 10) is None
    assert submit(6200, 7) is None
    assert submit(7200, 6) is None
    assert submit(8200, 5) == 5
    assert submit(9200, 4, defeated=3, total=3) is None
    assert not meter.active(9200)
