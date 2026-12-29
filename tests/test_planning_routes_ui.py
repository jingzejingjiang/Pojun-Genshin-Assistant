"""Isolate stage settings from credentials and exercise the real hub handler."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import shutil
import subprocess
import threading
from types import SimpleNamespace

import pytest

from pojun import planning_routes as routes
from pojun.hub_api import UI_HTML_PATH, _make_handler


def test_independent_routes_and_hub_api(tmp_path):
    config = tmp_path / "test.config.json"
    config.write_text("untouched", encoding="utf8")
    path = routes.settings_path(config)
    assert path == tmp_path / "test.config.routes.json"
    backend = SimpleNamespace(planning_routes_path=path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(backend))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(changes=None, code=200):
        client = HTTPConnection(*server.server_address, timeout=4)
        try:
            client.request("GET" if changes is None else "POST", "/api/gateway/routes",
                           None if changes is None else json.dumps(changes), {"Content-Type":"application/json"})
            reply = client.getresponse()
            assert reply.status == code
            return json.loads(reply.read())
        finally:
            client.close()

    try:
        assert ask()["routes"] == dict(choice="", team="", rotation="", guide="", precompute=False,
                                       split=True, thinking_off=False)
        assert not path.exists()
        assert ask(dict(team=" provider/model-v2:fast ", choice="abc.1"))["routes"]["team"] == "provider/model-v2:fast"
        ask(dict(guide="provider/season", precompute=False))
        ask(dict(split=False, thinking_off=True))
        assert ask()["routes"] == dict(choice="abc.1", team="provider/model-v2:fast", rotation="",
                                        split=False, thinking_off=True, guide="provider/season", precompute=False)
        before = path.read_bytes()
        for bad in ({}, {"choice":"a\nb"}, {"model":"x"}, {"team":1}, {"split":1},
                    {"guide":"https://host"}, {"precompute":1}, {"guide":True}, {"precompute":"true"},
                    {"thinking_off":"true"}, {"choice":"https://host"}, {"team":"sk-example"},
                    {"rotation":"../path"}, {"team":"ok", "choice":"<test>"}, {"rotation":"x"*129}):
            assert not ask(bad, 400)["ok"]
            assert path.read_bytes() == before
        assert ask({"choice":" "})["routes"]["choice"] == ""
        assert ask({"guide":" "})["routes"]["guide"] == ""
        assert config.read_text("utf8") == "untouched"
    finally:
        server.shutdown()
        server.server_close()


def test_invalid_disk_settings_do_not_escape(tmp_path):
    path = tmp_path / "test.routes.json"
    path.write_text(json.dumps(dict(choice="ok", team="invalid value", split=0, key="private")))
    assert routes.read_routes(path) == dict(choice="ok", team="", rotation="", split=True, thinking_off=False,
                                           guide="", precompute=False)


def test_legacy_routes_inherit_guide_without_mutating_on_read(tmp_path):
    path = tmp_path / "test.routes.json"
    previous = dict(choice="one", team="two", rotation="three", split=False, thinking_off=True)
    path.write_text(json.dumps(previous), encoding="utf8")
    assert routes.read_routes(path) == dict(previous, guide="", precompute=False)
    assert json.loads(path.read_text("utf8")) == previous
    assert routes.write_routes(path, {"precompute": False}) == dict(previous, guide="", precompute=False)


@pytest.mark.skipif(not shutil.which("node"), reason="Node unavailable")
def test_gateway_controls_preserve_user_edits_on_rejection():
    html = UI_HTML_PATH.read_text("utf8")
    assert "先配队，再为四人生成手法" in html and "不同模型时始终拆分请求" in html
    assert "默认关闭，优先读取随版本提供的搭配包" in html and "当期公开角色池" in html
    code = html[html.index("async function planningRoutes("):html.index("function switchPage(")]
    script = """
const assert = require("node:assert/strict"), dom = {}, calls = [];
const document = {getElementById(id) {return dom[id] ??= {
  dataset:{}, type:["routeSplit","routeThinkingOff","routePrecompute"].includes(id)?"checkbox":"text"
}}};
let answer = {ok:true,routes:{choice:"",team:"m1",rotation:"",guide:"",split:true,thinking_off:false,precompute:true}};
async function api(path, payload) {calls.push([path,payload]); return answer}
(async ()=>{
 await planningRoutes();
 assert.equal(dom.routeTeam.value,"m1");
 assert.equal(dom.routeSplit.checked,true);
 assert.equal(dom.routePrecompute.checked,true);
 assert.equal(dom.routeGuide.value,"");
 dom.routePrecompute.checked=false;
 dom.routeGuide.value="guide-model";
 dom.routeTeam.value="m2";
 dom.routeThinkingOff.checked=true;
 answer={ok:false,error:"无效"};
 await planningRoutes(true);
 assert.deepEqual(calls[1],["/api/gateway/routes",{choice:"",team:"m2",rotation:"",guide:"guide-model",precompute:false,split:true,thinking_off:true}]);
 assert.equal(dom.routeTeam.value,"m2");
 assert.equal(dom.routeGuide.value,"guide-model");
 assert.equal(dom.routePrecompute.checked,false);
 assert.equal(dom.btnSaveRoutes.disabled,false);
 assert.equal(dom.routeNotice.textContent,"无效");
 await planningRoutes();
 assert.equal(dom.btnSaveRoutes.disabled,true);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node","-"], input=code+script, encoding="utf8", timeout=8, check=True)
