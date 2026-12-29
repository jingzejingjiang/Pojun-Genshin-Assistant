"""Exercise the online response parser, execution gate, feedback and disk roundtrip."""
import pytest

from pojun.games.genshin_theater.online_choice import _rotation_keys, _valid_rotation
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.rotation_memory import RotationMemory
from pojun.core.plugin import HudSnapshot

TEAM=list("甲乙丙丁")
PARTY=dict(enumerate(TEAM,1))
BLOCKS=[["甲","E"],["乙","E"],["丙","E"],["丁","普攻x1","Q"]]


def hand(window):
    return _rotation_keys(dict(blocks=BLOCKS,burst_if=window),TEAM)


def cue(c,t,hp=90,left=60,q=True,slot=4,cd=False):
    s=HudSnapshot("test","combat",active_slot=slot,skill_ready=True,burst_ready=q,
                  extra={"checks":{"e_cd":False,"q_cd":cd,"stable_hp":hp}})
    return c.update(s,PARTY,t,remaining_s=left)


def prepared():
    c=CombatCoach(True)
    assert c.set_online_rotation(TEAM,hand([30,6]))
    cue(c,0)
    c._seek(3)
    assert cue(c,100)["automation"]["action"]=="普攻"
    assert c.acknowledge_action(4,"普攻",110)
    return c


@pytest.mark.parametrize("hp,left,ready,use",[(None,None,True,False),(75,55,True,False),
    (20,60,False,False),(30,None,True,True),(None,6,True,True),(50,0,True,False)])
def test_window_is_a_restriction_not_a_new_action(hp,left,ready,use):
    c=prepared()
    out=cue(c,410,hp,left,ready)
    if use:
        assert out["automation"]["action"]=="Q"
        assert c.acknowledge_action(4,"Q",420)
        assert not cue(c,500,q=False,cd=True).get("confirmed")
        result=cue(c,610,q=False,cd=True)
        assert result["confirmed"]["action"]=="Q"
        assert "已确认" in c.cooldown_label(PARTY,4,610)
    else:
        assert out["automation"]["action"]=="切人"
        assert out["automation"]["slot"]==1
        assert not c.acknowledge_action(4,"Q",420)


def test_cannot_jump_to_q_and_cache_keeps_conditions(tmp_path):
    c=prepared()
    assert "血≤30%或剩≤6秒" in c.preview(TEAM)
    c._seek(4)
    assert cue(c,410,20,5)["automation"]["slot"]==1
    store=RotationMemory(tmp_path/"test.json")
    ctx=dict(act=1,enemies=["目标"])
    store.remember("model",ctx,TEAM,hand([30,6]))
    restored=store.lookup("model",ctx,TEAM)
    assert restored.burst_if==[30,6]
    assert c.same_rotation(TEAM,restored) and not c.same_rotation(TEAM,list(restored))


@pytest.mark.parametrize("bad",[{},[True,1],[0,0],[99,-1],[50,31],["100",2],[30]])
def test_invalid_window_cannot_become_unconditional_input(bad):
    assert not _valid_rotation(TEAM,hand(bad))
    assert not CombatCoach(True).set_online_rotation(TEAM,hand(bad))
