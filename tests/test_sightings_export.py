import json
import urllib.request
from pathlib import Path

from pojun.games.genshin_theater.account_sync import remember_seen
from pojun.hub_api import HubApiServer


def test_export_observations_excludes_uid_and_unverified_equipment(tmp_path):
    server = HubApiServer(config_path=tmp_path/"config.json",db_path=tmp_path/"accounts.db")
    server.start_background()
    uid = "123456789"

    def post(owner):
        request = urllib.request.Request(server.url+"api/accounts/export_sightings",
            data=json.dumps({"uid":owner}).encode(), headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    try:
        store = server.backend.store
        store.set_active_uid(uid)
        assert not post(uid)["ok"]
        remember_seen(store,uid,"sample",{"试用甲":{"level":80,"equipment":"?"},"乙":{}})
        assert not post("123456788")["ok"]
        result = post(uid)
        assert result["count"] == 2
        path = Path(result["path"])
        assert path.parent == tmp_path/"exports"
        assert str(path) != post(uid)["path"]
        raw = path.read_text("utf-8")
        assert uid not in raw
        payload = json.loads(raw)
        assert payload["format"] == "TheaterSightings" and payload["ownership"] == "unknown"
        assert {entry["name"]:entry["level"] for entry in payload["cards"]} == {"试用甲":80,"乙":None}
        assert "weapons" not in payload and "characters" not in payload
    finally:
        server.close()
