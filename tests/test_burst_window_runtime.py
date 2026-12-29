import pytest

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.manual_guide import GuidedRotation
TEAM = ["行秋","班尼特","香菱","砂糖"]
PARTY = dict(enumerate(TEAM,1))
def setup(grant):
    keys = GuidedRotation(["行秋 普攻x1","行秋 Q","班尼特 E"],())
    keys.q_policy = {"行秋":grant}
    coach = CombatCoach(True)
    assert coach.set_online_rotation(TEAM, keys)
    return coach
def hud(active=1, ready=True, **extra):
    return HudSnapshot("test","combat",active_slot=active,skill_ready=False,burst_ready=ready,
                       extra={"checks":dict({"q_cd":False,"buttons_dim":False}, **extra)})


def open_window(grant, *, manual=False, remaining=None, **extra):
    c = setup(grant)
    assert c.update(hud(),PARTY,0)["automation"]["action"] == "普攻"
    assert c.acknowledge_action(1,"普攻",0)
    if manual:
        c.note_manual_burst(60)
    return c, c.update(hud(**extra),PARTY,150,remaining_s=remaining)


@pytest.mark.parametrize("grant,readings,allowed", [
    (dict(mode="heal", hp=40), dict(stable_hp=40), True),
    (dict(mode="heal", hp=40), dict(hp=20), False),
    (dict(mode="heal", hp=40), dict(stable_hp=True), False),
    (dict(mode="heal", hp=40), dict(stable_hp=41), False),
    (dict(mode="damage"), dict(ready=False), False),
    (dict(mode="damage"), dict(ready=True), True),
    (dict(mode="damage"), dict(q_cd=True), False),
    (dict(mode="damage"), dict(q_cd=None), False),
    (dict(mode="damage"), dict(manual=True), False),
    (dict(mode="finish",enemy=30,left=5), dict(target_hp=28), True),
    (dict(mode="finish",enemy=30,left=5), dict(remaining=5,target_hp=66), True),
    (dict(mode="finish",enemy=30,left=5), dict(remaining=0,target_hp=0), False),
    (dict(mode="finish",enemy=30), dict(stable_hp=20), False),
    (dict(mode="damage"), dict(active=2), False),
])
def test_live_authorization(grant, readings, allowed):
    c, cue = open_window(grant, **readings)
    assert ((cue["automation"] or {}).get("action") == "Q") == allowed
    if allowed:
        assert c.acknowledge_action(1,"Q",155)
    elif "active" not in readings:
        assert cue["automation"]["slot"] == 2
        assert "保留Q" in c.cooldown_label(PARTY, 1, 151)


def test_lost_threshold_after_offer_cannot_reoffer():
    c, first = open_window(dict(mode="finish", enemy=30), target_hp=26)
    assert first["automation"]["action"] == "Q"
    assert c.update(hud(),PARTY,220)["automation"]["action"] == "切人"
    assert not c.acknowledge_action(1,"Q",221)


def test_action_identity_includes_grant_and_follows_actor():
    c = setup(dict(mode="heal", hp=40))
    reversed_team = TEAM[::-1]
    frozen = c.review_hand(reversed_team)
    assert "4 普攻×1 Q(治疗·血≤40%)" in c.preview(reversed_team)
    assert c.same_rotation(reversed_team, frozen)
    assert not c.same_rotation(TEAM, list(frozen))
    frozen.q_policy["行秋"]["hp"] = 80
    assert not c.same_rotation(TEAM, frozen)
    assert c.review_hand(TEAM).q_policy["行秋"]["hp"] == 40
    assert not CombatCoach(False).set_online_rotation(TEAM, frozen)


def test_no_skip_from_an_unconfirmed_setup_to_optional_burst():
    c = CombatCoach(True)
    keys = GuidedRotation(["行秋 E","行秋 Q","班尼特 E"],())
    keys.q_policy = {"行秋":dict(mode="damage")}
    assert c.set_online_rotation(TEAM, keys)
    for t in range(0,2000,100):
        cue = c.update(hud(q_cd=False,e_cd=True),PARTY,t)
        assert (cue["automation"] or {}).get("action") != "Q"


def test_stale_request_cannot_start_repair():
    from pojun.games.genshin_theater.request_time import RequestTime, timed_request
    timer = RequestTime()
    timer.is_current = lambda: False
    with pytest.raises(InterruptedError):
        timer.run(timed_request, object(), {}, 10)


def test_hot_reload_accepts_only_same_encounter_intent():
    from pojun.games.genshin_theater.rotation_memory import recover_intent
    battle = dict(act=3, enemies=["水"], objective="防御")
    record = dict(team=TEAM, model="test", primary=TEAM[2], strategy="输出", battle=battle, keys=["无效"])
    assert recover_intent(record, TEAM[::-1], battle, "test") == dict(primary=TEAM[2], strategy="输出")
    assert not recover_intent(record, TEAM, dict(battle, enemies=["火"]), "test")
    assert not recover_intent(record, TEAM, battle, "other")
    assert not recover_intent(record, TEAM, dict(battle, missed_challenge=True), "test")
