"""Exercise the account-page controls with synthetic state. No hub or game."""
from pathlib import Path
import shutil
import subprocess
import unittest


HTML = (Path(__file__).resolve().parents[1] / "pojun/ui/bettergi_hub.html").read_text("utf-8")


class InventoryScanUI(unittest.TestCase):
    def test_scan_card_separate_from_good_and_irminsul(self):
        accounts = HTML.split('id="page-accounts"', 1)[1].split('id="page-gateway"', 1)[0]
        self.assertLess(accounts.index('id="syncMessage"'), accounts.index('id="btnScanInventory"'))
        self.assertLess(accounts.index('id="inventoryAutoSwitch"'), accounts.index('id="tv-roster-import-card"'))
        card = accounts.split('class="card inventory-card"', 1)[1].split("</section>", 1)[0]
        for phrase in ("OCR 扫描背包", "登录时缺装备自动扫描", "默认关闭", "管理员", "关闭浮窗",
                       "简体中文", "16:9", "清空背包筛选", "鼠标右键", "扫描时请勿操作",
                       "角色、武器和圣遗物", "扫描工具支持", "仍会自动导入本地 GOOD"):
            self.assertIn(phrase, card)
        self.assertIn('aria-checked="false"', card)
        self.assertNotIn("无头自动首扫", accounts)
        self.assertIn('() => requestInventoryScan("scan")', HTML)
        self.assertIn('() => requestInventoryScan("settings")', HTML)
        self.assertIn("renderInventoryScan(s.inventory_scan, s)", HTML)

    @unittest.skipUnless(shutil.which("node"), "Node is required for isolated UI tests")
    def test_controls_use_only_explicit_requests_and_server_confirmed_settings(self):
        logic = HTML[HTML.index("let inventoryState ="):HTML.index("let accountSyncRequested =")]
        self.assertNotIn("setInterval", logic)
        self.assertNotIn("setTimeout", logic)
        logic += """
const assert = require("node:assert/strict");
const dom = {}, calls = [];
const document = {getElementById(id) {return dom[id] ??= {
  setAttribute(k,v){this[k]=v}, classList:{toggle(){}}
}}};
const toast = () => {};
const stateCache = {is_admin:true, overlay_running:false, genshin:{found:true}};
const idle = {available:true, enabled:false, running:false, status:"idle", message:"等待扫描"};
const running = {...idle, enabled:true, running:true, status:"running", message:"正在读取武器"};
let reply;
async function api(path, payload) { calls.push([path, payload]); return reply; }
(async () => {
  renderInventoryScan(undefined, stateCache);
  const {btnScanInventory:button, inventoryAutoSwitch:toggle, inventoryStatus:status} = dom;
  assert.ok(button.disabled && toggle.disabled);
  await requestInventoryScan("settings");
  for (const changed of [{overlay_running:true}, {is_admin:false}, {genshin:{found:false}}, {genshin:{is_minimized:true}}]) {
    renderInventoryScan(idle, {...stateCache, ...changed});
    assert.ok(button.disabled);
    await requestInventoryScan("scan");
  }
  renderInventoryScan({...idle, available:false}, stateCache);
  assert.ok(button.disabled && toggle.disabled);
  renderInventoryScan({...idle, running:true}, stateCache);
  assert.ok(button.disabled && toggle.disabled);
  renderInventoryScan(idle, stateCache);
  assert.equal(toggle["aria-checked"], "false");
  assert.equal(calls.length,0);
  reply = {ok:true, inventory_scan:{...idle, enabled:true}};
  const request = requestInventoryScan("settings");
  assert.ok(button.disabled && toggle.disabled);
  await requestInventoryScan("settings");
  await request;
  assert.equal(toggle["aria-checked"],"true");
  assert.equal(calls.length,1);
  reply = {ok:true, inventory_scan:running};
  await requestInventoryScan("scan");
  assert.ok(button.disabled);
  assert.equal(status.textContent,"正在读取武器");
  await requestInventoryScan("scan");
  renderInventoryScan({...idle, available:false, enabled:true}, stateCache);
  assert.ok(!toggle.disabled);
  reply = {ok:false,error:"<保存失败>"};
  await requestInventoryScan("settings");
  assert.equal(toggle["aria-checked"],"true");
  assert.equal(status.textContent,"<保存失败>");
  reply = {ok:true,inventory_scan:idle};
  await requestInventoryScan("settings");
  assert.equal(toggle["aria-checked"],"false");
  assert.deepEqual(calls, [
    ["/api/account/inventory-settings",{enabled:true}],
    ["/api/account/scan-inventory",{}],
    ["/api/account/inventory-settings",{enabled:false}],
    ["/api/account/inventory-settings",{enabled:false}]
  ]);
})().catch(err=>{console.error(err);process.exitCode=1});
"""
        subprocess.run(["node", "-"], input=logic, encoding="utf-8", timeout=12, check=True)
