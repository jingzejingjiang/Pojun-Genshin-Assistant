from pojun.games.genshin_theater.party_reader import PartyReader


def test_two_consistent_matches_and_empty_animation_preserve_actual_order():
    p=PartyReader(None,None)
    team=dict(enumerate("甲乙丙丁",1))
    for _ in range(2):
        p._merge(p._state, {}, team)
    assert p.confirmed==team
    p._merge(p._state,{}, {})
    assert p.confirmed==team
    p.reset()
    for _ in range(2):
        p._merge(p._state,{1:"甲",4:"丁"}, {2:"乙"})
    assert p.confirmed==team
    p.forget()
    for _ in range(2):
        p._merge(p._state,{1:"甲",4:"丁"}, {2:"乙"})
    assert 3 not in p.confirmed


def test_reordered_party_invalidates_history_and_stale_worker():
    p=PartyReader(None,None)
    p.remember(list("甲乙丙丁"))
    stale=p._state
    p.reset()
    p._merge(stale,{},dict(enumerate("甲乙丙丁",1)))
    assert not p.confirmed
    for _ in range(2):
        p._merge(p._state,{1:"乙",4:"丁"},{2:"甲"})
    assert p.confirmed=={1:"乙",2:"甲",4:"丁"} and not p.previous_party


def test_conflict_cannot_use_saved_order():
    p=PartyReader(None,None)
    p.remember(list("甲乙丙丁"))
    for _ in range(2):
        p._merge(p._state,{1:"乙",2:"乙",3:"丙",4:"丁"}, {1:"甲"})
    assert not p.previous_party and 1 not in p.confirmed
