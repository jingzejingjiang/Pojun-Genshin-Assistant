"""End-to-end GOOD file and database round trip, with an in-memory HTTP fixture."""
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from pojun.games.genshin_theater.account_store import AccountStore
from pojun.importers import showcase_sync as sync
from pojun.hub_account_sync import HubAccountSync

UID = '100123456'


@pytest.fixture
def account(tmp_path):
    store = AccountStore(tmp_path / 'accounts.db')
    store.set_active_uid(UID)
    return store


def sample(uid=UID):
    row = dict(avatarId=10000089,propMap={'4001':{'val':'90'},'1002':{'val':'6'}},
               skillLevelMap={'10891':6,'10892':9,'10895':10},
               equipList=[
                   dict(itemId=11401, weapon=dict(level=90,promoteLevel=6,affixMap={'111401':2}),
                        flat=dict(itemType="ITEM_WEAPON")),
                   dict(itemId=32543, reliquary=dict(level=21),
                        flat=dict(itemType="ITEM_RELIQUARY",rankLevel=5,equipType="EQUIP_BRACER",
                                  reliquaryMainstat=dict(mainPropId="FIGHT_PROP_HP"),
                                  reliquarySubstats=[dict(appendPropId="FIGHT_PROP_CRITICAL",statValue=7.8)]))])
    return 200, {}, json.dumps(dict(uid=uid,ttl=90,avatarInfoList=[row]))


def test_real_file_before_db_and_ttl(account):
    fetch = Mock(return_value=sample())
    result = sync.export_and_import(account, UID, fetch=fetch)
    assert result["status"] == "imported", result
    path = Path(result["file"])
    content = json.loads(path.read_bytes())
    assert content["format"] == "GOOD" and content["scope"] == "equipped_showcase"
    assert content["uid"] == UID
    assert result["counts"] == dict(characters=1,weapons=1,artifacts=1)
    assert HubAccountSync(account).status()["counts"] == result["counts"]
    assert account.export_account_good(UID)["weapons"][0]["refinement"] == 3
    assert sync.export_and_import(account, UID, fetch=fetch) == result
    assert fetch.call_count == 1
    later = sync.export_and_import(account, UID, fetch=fetch, clock=lambda:result["retry_at"]+1)
    assert later["file"] == str(path) and later["status"] == "unchanged"
    assert account.auto_import_good(uid=UID,search_dirs=[path.parent])["status"] == "invalid"


def test_original_good_priority(account):
    from pojun.importers.showcase_good import convert
    doc = convert(json.loads(sample()[2]), UID)
    doc.update(source="prior",uid=UID)
    doc["weapons"][0].update(refinement=5,id="original")
    account.import_selected_good(UID,doc)
    res = sync.export_and_import(account,UID,fetch=lambda *_:sample())
    assert res["counts"]["weapons"] == 1
    assert account.export_account_good(UID)["weapons"][0]["refinement"] == 5


@pytest.mark.parametrize("reply,expected", [
    ((424,{},""),"unavailable"), ((429,{"Retry-After":"190"},""),"unavailable"),
    (sample('100123457'),"mismatch"), ((200,{},json.dumps(dict(uid=UID))),"empty"),
    ((200,{},'bad'),"invalid")])
def test_fail_closed(account,reply,expected):
    res = sync.export_and_import(account,UID,fetch=lambda *_:reply,clock=lambda:0)
    assert res["status"] == expected
    if reply[0] == 429:
        assert res["retry_at"] == 190
    assert not account.get_account(UID)
    assert not list(account.db_path.parent.rglob("*.json"))


def test_switch_while_requesting(account):
    def swap(*_):
        account.set_active_uid('100123457')
        return sample()
    assert sync.export_and_import(account,UID,fetch=swap)["status"] == "cancelled"
    assert not account.get_account(UID) and not account.get_account('100123457')


def test_tampered_file_no_commit(account):
    with patch.object(Path,'read_bytes',return_value=b'{}'):
        assert sync.export_and_import(account,UID,fetch=lambda *_:sample())["status"] == "invalid"
    assert not account.get_account(UID)
