"""Offline discovery of previously exported, account-bound character detail pages."""
import json
from unittest.mock import patch

import pytest

from pojun.games.genshin_theater.account_store import AccountStore


UID = "100123456"


@pytest.fixture()
def ctx(tmp_path):
    store = AccountStore(tmp_path / "accounts.db")
    store.set_active_uid(UID)
    return store, tmp_path


def fixture():
    return {"role":{"role_id": UID}, "retcode":0,"data":{"list":[
        {"base":{"id":10000089,"level":90,"max_level":90,"actived_constellation_num":0},
         "skills":[{"skill_type":1,"level":i} for i in (6,9,10)],
         "weapon":{"id":11401,"level":90,"max_level":90,"affix_level":2}}]}}


def test_convert_saved_detail_once_without_login(ctx):
    store, tmp = ctx
    (tmp / 'battle_record.json').write_text(json.dumps(fixture()))
    with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
        outcome = store.auto_import_good(uid=UID,search_dirs=[tmp])
        assert outcome["status"] == "imported"
        assert outcome["counts"] == {"characters":1, "weapons":1, "artifacts":0}
        assert store.auto_import_good(uid=UID,search_dirs=[tmp])["status"] == "unchanged"
    path, = (tmp/'exports/record').glob("GOOD*.json")
    document = json.loads(path.read_bytes())
    assert document["scope"] == "equipped_record" and document["uid"] == UID
    assert document["weapons"][0]["refinement"] == 2
    with store.connect() as db:
        assert not db.execute("select 1 from local_good_freshness").fetchall()


@pytest.mark.parametrize("problem", ["wrong_uid","no_uid","trial","invalid","not_success"])
def test_rejects_anonymous_guest_and_invalid(ctx,problem):
    store,tmp = ctx
    obj=fixture()
    if problem == "wrong_uid": obj["uid"]="100000002"
    if problem == "no_uid": obj.pop("role")
    if problem == "trial": obj["data"]["list"][0]["base"]["trial"]=True
    if problem == "invalid": obj["data"]["list"][0].pop("skills")
    if problem == "not_success":obj["retcode"]=-100
    with pytest.raises(ValueError):
        store.import_selected_good(UID,obj)
    assert not store.get_account(UID)
    assert not list((tmp/"exports").rglob("*.json"))


def test_local_enka_snapshot_no_external_request(ctx):
    store,tmp = ctx
    obj={"uid":UID,"avatarInfoList":[{"avatarId":10000089,"propMap":{"4001":{"val":"90"},
        "1002":{"val":"6"}},"skillLevelMap":{"10891":6,"10892":9,"10895":10}}]}
    with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
        assert store.import_selected_good(UID,obj)[0]["characters"] == 1
    path, = (tmp/"exports/showcase").glob("GOOD*.json")
    assert json.loads(path.read_bytes())["scope"] == "equipped_showcase"
