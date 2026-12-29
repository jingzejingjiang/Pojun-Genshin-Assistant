"""Frontend-only account synchronization checks. No hub, game or account files."""
from pathlib import Path
import shutil
import subprocess
import unittest


HTML = (Path(__file__).resolve().parents[1] / "pojun" / "ui" / "bettergi_hub.html").read_text("utf-8")


class AccountSyncUITests(unittest.TestCase):
    def test_sync_panel_is_separate_from_owned_characters(self):
        self.assertIn("renderAccountSync(s.account_sync)", HTML)
        self.assertIn("syncAccountOnGameOpen(s);", HTML)
        self.assertIn('id="btnSyncLocal"', HTML)
        self.assertIn("() => syncLocalAccount(true)", HTML)
        for element in ("syncMessage", "syncCharacters", "syncWeapons", "syncArtifacts", "syncObserved"):
            self.assertEqual(HTML.count(f'id="{element}"'), 1)
        self.assertIn("只自动导入能匹配该 UID 的本地 GOOD 文件", HTML)
        self.assertIn("不计入账号拥有数量", HTML)
        self.assertNotIn("自动按开幕阵容初始化", HTML)

    @unittest.skipUnless(shutil.which("node"), "Node is required to run the browser function without a live hub")
    def test_sync_refresh_preserves_zero_and_handles_old_services(self):
        script = HTML[HTML.index("function renderAccountSync("):HTML.index("function renderAccounts(")]
        script += """
const assert = require("node:assert/strict");
const fields = {};
const document = { getElementById: id => fields[id] ??= {classList: {toggle() {}}} };
const values = () => ["syncCharacters","syncWeapons","syncArtifacts","syncObserved"].map(id => fields[id].textContent);
renderAccountSync({status:"imported",message:"<本地 GOOD 已导入>",counts:{characters:3,weapons:0,artifacts:21},observed_count:11});
assert.equal(fields.syncMessage.textContent, "<本地 GOOD 已导入>");
assert.deepEqual(values(), ["3","0","21","11"]);
renderAccountSync({status:"waiting",message:"等待核对 UID。",observed_count:0});
assert.equal(fields.syncMessage.textContent, "等待核对 UID。");
assert.deepEqual(values(), ["—","—","—","0"]);
renderAccountSync(undefined);
assert.deepEqual(values(), ["—","—","—","—"]);
assert.equal(fields.rosterLabel, undefined);
assert.equal(fields.goodExportDesc, undefined);
"""
        subprocess.run(["node", "-"], input=script, encoding="utf-8", check=True, timeout=10)

    @unittest.skipUnless(shutil.which("node"), "Node is required to check the game lifecycle in isolation")
    def test_auto_sync_once_on_game_open_manual_retry_and_rearm(self):
        script = HTML[HTML.index("let accountSyncRequested ="):HTML.index("async function refreshState(")]
        script += """
const assert = require("node:assert/strict");
const button = {}, requests = [];
const document = { getElementById: id => button };
const toast = () => {};
async function api(path, payload) {
  requests.push([path,payload]);
  if (requests.length === 1) throw new Error("test failure");
  return {ok:true};
}
(async () => {
  const found = {genshin:{found:true},overlay_running:false};
  const closed = {genshin:{found:false}};
  const minimized = {genshin:{found:true,is_minimized:true}};
  syncAccountOnGameOpen(found);
  syncAccountOnGameOpen(found);
  await syncLocalAccount(true);
  assert.equal(requests.length,1);
  syncAccountOnGameOpen(minimized);
  syncAccountOnGameOpen({});
  syncAccountOnGameOpen(found);
  assert.equal(requests.length,1);
  await syncLocalAccount(true);
  assert.equal(requests.length,2);
  syncAccountOnGameOpen(closed);
  syncAccountOnGameOpen({...found,overlay_running:true});
  syncAccountOnGameOpen(minimized);
  assert.equal(requests.length,2);
  syncAccountOnGameOpen(found);
  syncAccountOnGameOpen(found);
  assert.deepEqual(requests,Array(3).fill(["/api/account/sync-local",{}]));
  await Promise.resolve();
  syncAccountOnGameOpen({...found,good_revision:2});
  await Promise.resolve();
  syncAccountOnGameOpen({...found,good_revision:2});
  assert.equal(requests.length,4);
  syncAccountOnGameOpen({...found,good_revision:3});
  assert.equal(requests.length,5);
})().catch(err => { console.error(err); process.exitCode=1; });
"""
        subprocess.run(["node", "-"], input=script, encoding="utf-8", check=True, timeout=10)
