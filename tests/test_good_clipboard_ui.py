import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node unavailable")
def test_good_clipboard_requires_confirmed_good_and_stable_account():
    html = (Path(__file__).resolve().parents[1]/"pojun/ui/bettergi_hub.html").read_text("utf8")
    src = html.split("  async function importSelectedGood",1)[1].split('  document.getElementById("tv-ri-good-file")',1)[0]
    js = "async function importSelectedGood" + src + r"""
const assert=require('node:assert/strict');
let uid="123456789", approved=false;
const calls=[], errors=[];
let duringConfirm = () => {};
async function confirmAction() { duringConfirm(); return approved; }
const getLockedUid=()=>uid;
const setRiState=(s,...args)=>{ if(s==="err")errors.push(args) };
const toast=()=>{};
const api=async(path,body)=>{calls.push([path,body]);return {ok:true,counts:{characters:1,weapons:0,artifacts:0}}};
(async()=>{
 const good=()=>'\uFEFF{"format":"GOOD","characters":[{}]}';
 const run=fn=>importSelectedGood(fn,'clipboard.json',true);
 await run(()=> 'private clipboard text');
 await run(()=> '{"format":"TheaterSightings"}');
 await run(good);
 approved=true;
 await run(()=>{uid="987654321";return good()});
 assert.equal(calls.length,0);
 assert.equal(errors.length,3);
 assert(!JSON.stringify(errors).includes("private clipboard"));
 duringConfirm=()=>{uid="123456789"};
 await run(good);
 assert.equal(calls.length,0);
 assert.equal(errors.length,4);
 duringConfirm=()=>{};
 await run(good);
 assert.equal(calls.length,1);
 assert.equal(calls[0][0],"/api/roster/import-good");
 assert.equal(calls[0][1].uid,uid);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node","-"],input=js,encoding="utf8",check=True)
