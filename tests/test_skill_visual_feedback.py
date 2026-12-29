"""E feedback when a lit button never switches to the decimal timer."""
from PIL import Image, ImageDraw
import pytest

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.combat_coach import CombatCoach


PARTY = dict(enumerate("甲乙丙丁", 1))


def glyph():
    image = Image.new("L", (72, 72), 100)
    draw = ImageDraw.Draw(image)
    draw.rectangle((32, 11, 40, 60), fill=245)
    draw.rectangle((15, 22, 25, 43), fill=245)
    return image


def sample(coach, now, icon, **checks):
    hud = HudSnapshot("test", "combat", active_slot=1, skill_ready=True, burst_ready=False,
                      extra={"checks": {"e_cd": False, "q_cd": False, **checks}})
    return coach.update(hud, PARTY, now, remaining_s=50, skill_icon=icon)


@pytest.fixture
def coach():
    c = CombatCoach(online_only=True)
    assert c.set_online_rotation(list(PARTY.values()), ["甲 E", "甲 普攻@2", "乙 Q"])
    assert sample(c, 0, glyph())["automation"]["action"] == "E"
    assert c.acknowledge_action(1, "E", 0)
    return c


def test_stable_partial_glyph_replacement_unlocks_followup(coach):
    other = glyph().transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    assert not sample(coach, 120, other).get("confirmed")
    cue = sample(coach, 215, other)
    assert cue["confirmed"]["reason"] == "图标变化"
    assert cue["automation"]["action"] == "普攻"
    decision = next(d for d in cue["decisions"] if d["decision"] == "E图标确认")
    assert decision["icon_state"] == "换形" and .4 < decision["icon_corr"] < .7


def test_alternating_changed_frames_do_not_confirm_or_retry(coach):
    for ms in range(100, 1401, 100):
        transform = Image.Transpose.FLIP_LEFT_RIGHT if ms % 200 else Image.Transpose.ROTATE_90
        cue = sample(coach, ms, glyph().transpose(transform))
        assert not cue.get("confirmed")
        assert (cue.get("automation") or {}).get("action") not in ("E", "普攻")
    assert cue["automation"]["action"] == "切人"


def test_candidate_on_deadline_gets_a_second_frame(coach):
    for ms in range(100, 1200, 100):
        assert not sample(coach, ms, None).get("confirmed")
    other = glyph().transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    cue = sample(coach, 1200, other)
    assert not cue.get("confirmed") and not cue["automation"]
    assert sample(coach, 1280, other)["confirmed"]["action"] == "E"


@pytest.mark.parametrize("image", [None, Image.new("L", (72, 72), 240), glyph().point(lambda p: p * .65)])
def test_no_blind_retry_with_blank_or_dim_button(coach, image):
    for ms in range(100, 1201, 100):
        cue = sample(coach, ms, image)
        assert not cue.get("confirmed")
        assert not cue.get("automation") or cue["automation"]["action"] == "切人"
    assert cue["automation"]["slot"] == 2
    assert cue["decisions"][0]["decision"] == "E暂缓"


def test_two_stable_misses_do_not_wait_for_third_offer(coach):
    for ms in range(100, 1201, 100):
        cue = sample(coach, ms, glyph())
        assert not cue.get("confirmed")
        if ms == 600:
            assert cue["automation"]["action"] == "E" and cue["automation"]["retry_ready"]
            assert coach.acknowledge_action(1, "E", ms)
        elif ms < 1200:
            assert not cue["automation"]
    assert cue["automation"]["slot"] == 2
    assert cue["decisions"][0]["attempts"] == 2
    assert cue["decisions"][0]["icon_state"] == "原图"
    assert not coach.cooldowns(1200)
