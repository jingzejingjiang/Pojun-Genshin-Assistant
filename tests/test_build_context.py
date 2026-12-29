"""Only synthetic GOOD data and isolated per-test databases."""
import json
from types import SimpleNamespace

import pytest

from pojun.games.genshin_theater.account_store import AccountStore
from pojun.games.genshin_theater.build_context import build_context

UID = "123456789"


@pytest.fixture
def store(tmp_path):
    return AccountStore(db_path=tmp_path / "测试 #1.sqlite")


def inventory():
    return dict(
        format="GOOD", version=3, source="PRIVATE_SOURCE",
        characters=[
            dict(key="Mavuika", level=90, constellation=2, talent=dict(auto=6, skill=9, burst=10)),
            dict(key="芙宁娜", level=80, constellation=0),
            dict(key="KaedeharaKazuha", level=80, constellation=1),
        ],
        weapons=[
            dict(key="PrototypeArchaic", level=90, refinement=3, location="玛薇卡", id="PRIVATE_ID"),
            dict(key="Unequipped", level=80, refinement=5, location=""),
            dict(key="Other", level=50, refinement=2, location="Furina"),
        ],
        artifacts=[
            dict(setKey="ObsidianCodex", slotKey="sands", mainStatKey="eleMas", level=20, rarity=5,
                 location="Mavuika", substats=[dict(key="critRate_", value=6.2, initialValue=3.1),
                                               dict(key="atk_", value=4.1)]),
            dict(setKey="ObsidianCodex", slotKey="goblet", mainStatKey="pyro_dmg_", level=0, rarity=5,
                 location="玛薇卡", substats=[dict(key="critRate_", value=3.1), dict(key="atk", value=14)],
                 unactivatedSubstats=[dict(key="critDMG_", value=7.8)]),
            dict(setKey="Loose", slotKey="plume", mainStatKey="atk", level=20, rarity=5,
                 location="", substats=[dict(key="critRate_", value=9.3)]),
        ])


def test_good_english_key_chinese_equipment_no_private_fields(store):
    store.import_selected_good(UID, inventory())
    view = build_context(store, UID, ["玛薇卡", "MAVUIKA", "未知", "班尼特"])
    assert view == {"玛薇卡": {
        "等级": 90, "命座": 2, "天赋A/E/Q": [6, 9, 10],
        "武器": {"名称": "PrototypeArchaic", "等级": 90, "精炼": 3},
        "套装": {"ObsidianCodex": 2},
        "主词条": {"沙": "精通(5★+20)", "杯": "火伤%(5★+0)"},
        "副词条合计": {"暴击%": 9.3, "攻击%": 4.1, "攻击": 14},
    }}
    text = json.dumps(view)
    assert UID not in text and "PRIVATE" not in text
    assert build_context(store, UID, ["Furina", "Kaedehara Kazuha"]) == {
        "芙宁娜": {"等级": 80, "命座": 0, "武器": {"名称": "Other", "等级": 50, "精炼": 2}},
        "枫原万叶": {"等级": 80, "命座": 1}}


def test_no_implicit_account_or_creation(store, tmp_path):
    assert build_context(store, UID, ["玛薇卡"]) == {}
    store.import_selected_good(UID, inventory())
    for uid in (None, "", "123", 123456789, "111111111", "' OR 1=1 --"):
        assert build_context(store, uid, ["玛薇卡"]) == {}
    assert build_context(store, UID, []) == {}
    missing = SimpleNamespace(game_id="genshin_theater", db_path=tmp_path / "missing.db")
    assert build_context(missing, UID, ["玛薇卡"]) == {}
    assert not missing.db_path.exists()
    assert build_context(SimpleNamespace(game_id="other", db_path=store.db_path), UID, ["玛薇卡"]) == {}


def test_replace_equipment_cache_and_account_isolation(store):
    store.import_selected_good(UID, inventory())
    second = "987654321"
    store.import_selected_good(second, {"characters": [dict(key="Mavuika", level=75)]})
    first = build_context(store, UID, ["玛薇卡"])["玛薇卡"]
    first["武器"]["等级"] = 1
    assert build_context(store, UID, ["玛薇卡"])["玛薇卡"]["武器"]["等级"] == 90
    assert build_context(store, second, ["玛薇卡"]) == {"玛薇卡": {"等级": 75}}
    update = inventory()
    update["weapons"][0]["refinement"] = 5
    update["artifacts"][0]["substats"][0]["value"] = 12.4
    store.import_selected_good(UID, update)
    revised = build_context(store, UID, ["玛薇卡"])["玛薇卡"]
    assert revised["武器"]["精炼"] == 5
    assert revised["副词条合计"]["暴击%"] == 15.5


def test_trial_and_borrowed_suppression(store):
    store.import_selected_good(UID, inventory())
    with store.connect() as conn:
        conn.execute("UPDATE account_characters SET tags_json=? WHERE uid=? AND char_key=?",
                     ('["trial_opening"]', UID, "Mavuika"))
        conn.execute("UPDATE account_characters SET tags_json=? WHERE uid=? AND char_key=?",
                     ('["friend_support"]', UID, "芙宁娜"))
    assert build_context(store, UID, ["玛薇卡", "芙宁娜", "枫原万叶"]) == {"枫原万叶": {"等级": 80, "命座": 1}}


def test_localized_names_and_malformed_substats(store):
    store.import_selected_good(UID, inventory())
    with store.connect() as conn:
        conn.execute("UPDATE characters SET name_zh='玛薇卡',char_key='Opaque',name_en='X' WHERE char_key='Mavuika'")
        conn.execute("UPDATE weapons SET name_zh='试作古华' WHERE weapon_key='PrototypeArchaic'")
        conn.execute("UPDATE artifacts SET substats_json='malformed' WHERE slot_key='sands'")
    build = build_context(store, UID, ["玛薇卡"])["玛薇卡"]
    assert build["武器"]["名称"] == "试作古华"
    assert "副词条合计" not in build
    assert build["套装"] == {"ObsidianCodex": 2}


def test_ambiguous_slots_and_unsafe_labels_not_sent(store):
    store.import_selected_good(UID, inventory())
    with store.connect() as conn:
        conn.execute("UPDATE weapons SET weapon_key=?,name_zh=? WHERE weapon_key='PrototypeArchaic'", (UID, UID))
        conn.execute("UPDATE artifacts SET slot_key='sands',main_stat_key='atk_' WHERE slot_key='goblet'")
    build = build_context(store, UID, ["玛薇卡"])["玛薇卡"]
    assert build == {"等级": 90, "命座": 2, "天赋A/E/Q": [6, 9, 10]}
