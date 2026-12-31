"""Build Pojun from a clean Python 3.12 x64 install on Windows."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
CSC = Path(os.environ.get("WINDIR", "C:/Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
WEBVIEW = "1.0.4370.26"
WEB_SHA = "1c0dacac84b70109b3fd42f90c53a0ba942abc3a87590d7a4e0ccd86e4a06cf4"
FILENAME = "Pojun-Genshin-Assistant.exe"


def compile_cs(dest, sources, refs, *extra):
    subprocess.run([str(CSC), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    "/codepage:65001", "/win32icon:" + str(ROOT / "assets/app.ico"),
                    "/out:" + str(dest), *["/reference:" + str(r) for r in refs],
                    *extra, *map(str, sources)], check=True)


def copy_tree(src, dst):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo",
                    "site-packages", "test", "tests", "idlelib", "ensurepip", "turtledemo"))


def run(work, site, sdk):
    stage = work / "payload"
    py = stage / "python-embed"
    py.mkdir(parents=True)
    base = Path(sys.base_prefix)
    for filename in ("python.exe", "pythonw.exe", "python312.dll", "python3.dll", "LICENSE.txt"):
        shutil.copyfile(base / filename, py / filename)
    for file in base.glob("vcruntime*.dll"):
        shutil.copyfile(file, py / file.name)
    for folder in ("Lib", "DLLs", "tcl"):
        copy_tree(base / folder, py / folder)
    (py / "python312._pth").write_text(".\n..\nLib\nDLLs\nLib\\site-packages\nimport site\n", encoding="ascii")
    libs = py / "Lib/site-packages"
    if site:
        copy_tree(site, libs)
    else:
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "--target", str(libs), "--no-compile", "--only-binary=:all:",
                        "-r", str(ROOT / "requirements.txt")], check=True)
    for folder in ("pojun", "assets"):
        copy_tree(ROOT / folder, stage / folder)
    for name in ["models/skills/catalog.json",
                 "models/skills/mechanics.json",
                 "models/skills/reviewed.json",
                 "models/skills/strategy_notes.json",
                 "models/skills/README.md",
                 "models/monsters/index.json",
                 "models/monsters/mechanics.json",
                 "models/monsters/README.md",
                 "models/avatar/icon_to_zh.json",
                 "models/avatar/side_to_zh.json",
                 "licenses/BetterGI.txt", "licenses/genshin-db.txt",
                 "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "config.example.json",
                 "scripts/install_icons.py", "models/scene_model.json", "scripts/run_launcher.py", "scripts/run_overlay_v2.py",
                 "scripts/self_check_live.py", "scripts/install_gcsim.py", "scripts/sync_theater_skills.py",
                 "scripts/sync_theater_season.py", "scripts/sync_monster_mechanics.py", "scripts/sync_bettergi_assets.py"]:
        (stage / name).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / name, stage / name)
    if not sdk:
        sdk = work / "webview.zip"
        urllib.request.urlretrieve("https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/"
                                   f"{WEBVIEW}/microsoft.web.webview2.{WEBVIEW}.nupkg", sdk)
    if hashlib.sha256(sdk.read_bytes()).hexdigest() != WEB_SHA:
        raise ValueError("WebView2 SDK checksum mismatch")
    dlls = ["Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll"]
    with ZipFile(sdk) as z:
        for dll in dlls:
            (stage / dll).write_bytes(z.read("lib/net462/" + dll))
        (stage / "WebView2Loader.dll").write_bytes(z.read("runtimes/win-x64/native/WebView2Loader.dll"))
        (stage / "WebView2-LICENSE.txt").write_bytes(z.read("LICENSE.txt"))
    common = ["System.Windows.Forms.dll", "System.Drawing.dll"]
    compile_cs(stage / "Pojun.exe", [ROOT / "scripts/launcher_stub.cs"],
               common + ["System.Net.Http.dll"] + [stage / d for d in dlls])
    payload = work / "runtime.zip"
    with ZipFile(payload, "w", compression=ZIP_DEFLATED, compresslevel=3) as z:
        for file in sorted(stage.rglob("*")):
            if file.is_file():
                rel = file.relative_to(stage)
                # The HTTP client used by local ASR ships certifi's public CA bundle.
                if rel.as_posix() == "python-embed/Lib/site-packages/certifi/cacert.pem":
                    bundle = file.read_bytes()
                    if b"-----BEGIN CERTIFICATE-----" not in bundle or b"PRIVATE KEY" in bundle:
                        raise ValueError("Unexpected contents in CA bundle")
                    z.write(file, rel.as_posix())
                    continue
                if (rel.parts[0] in {"data","logs","tools"} or file.suffix in {".pid",".db",".log",".pem",".key"}
                        or file.name in {".env", "config.routes.json", "config.overlay.json"}):
                    raise ValueError(f"Unexpected runtime data {rel}")
                z.write(file, rel.as_posix())
    key = hashlib.sha256(payload.read_bytes()).hexdigest()[:16]
    metadata = work / "build.cs"
    metadata.write_text('class BuildInfo { public const string Id = "' + key + '"; }', encoding="ascii")
    exe = work / FILENAME
    compile_cs(exe, [ROOT / "scripts/single_file.cs", metadata],
               common + ["System.IO.Compression.dll", "System.IO.Compression.FileSystem.dll"],
               "/resource:" + str(payload) + ",payload.zip")
    subprocess.run([str(exe), "--check"], check=True, timeout=120)
    unpacked = work / ("Pojun-" + key)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", TCL_LIBRARY=str(unpacked / "python-embed/tcl/tcl8.6"),
              TK_LIBRARY=str(unpacked / "python-embed/tcl/tk8.6"))
    python = unpacked / "python-embed/python.exe"
    subprocess.run([str(python), "-B", "-c",
                    "import tkinter,cv2,scipy,windows_capture,rapidocr_onnxruntime,onnxruntime,pojun.hub_api;"
                    "from pojun.games.genshin_theater import live_session,shield_plan;"
                    "import sounddevice, faster_whisper, pojun.battle_chat, pojun.voice_pack;"
                    "print('Runtime OK')"], cwd=unpacked, env=env, check=True, timeout=90)
    subprocess.run([str(python), "-B", "scripts/run_launcher.py", "--auto-close", "0.25"],
                   cwd=unpacked, env=env, check=True, timeout=40)
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    shutil.copyfile(exe, out / FILENAME)
    print("Verified:", out / FILENAME, hashlib.sha256(exe.read_bytes()).hexdigest())


if __name__ == "__main__":
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
        sys.exit("Requires Windows x64 and Python 3.12")
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", type=Path, help="Prepared dependency-only pip target for local tests")
    parser.add_argument("--sdk", type=Path, help="Cached WebView2 NuGet archive")
    args = parser.parse_args()
    run(Path(tempfile.mkdtemp(prefix="pj-")).resolve(), args.site, args.sdk)
