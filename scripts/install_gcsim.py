"""Prepare the optional simulator from a local release executable and source checkout."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS = {
    "gcsim_windows_amd64.exe": "527c42d45b77d367e90916748138a5f742a96b3261296fd796833b6e55a4c44d",
    "catalog.json": "4916ddd2ba9401c47f22980fdb22288ef0377730b8c67611aafac87d12a5fb86",
    "LICENSE": "bdef457104e8696158ed0f1bf4c165602b8f5db72d6c2f9bf564f21ee90a1906",
    "target_catalog.json": "6819f6c284be44a6533534e78c994cb93b9efe3ddf33216c6f266f17646e4662",
}
ENEMY_NAMES = ("https://raw.githubusercontent.com/theBowja/genshin-db/"
               "9388a11633b8a1d286b78742f4c93635cf7d8b89/src/data/index/ChineseSimplified/enemies.json")


def catalog(data):
    def load(name):
        return json.loads((data / name).read_bytes())

    def classes(name):
        return {k: v["weapon_class"] for k, v in load(name)["data"].items()}

    obj = dict(version="v2.52.1",
               source="https://github.com/genshinsim/gcsim/tree/v2.52.1/ui/packages/ui/src/data",
               characters=classes("character.dm.json"), weapons=classes("weapon.dm.json"),
               sets=sorted(load("artifact.dm.json")["data"]), main=load("artifact_main_gen.json"))
    return (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf8")


def target_catalog(source, enemy_names):
    data = source / "ui/packages/docs/src/components/Resist/monster.dm.json"
    resistance = json.loads(data.read_bytes())
    names = json.loads(enemy_names.read_bytes())["namemap"]
    # Exact, language-independent key intersection; never fuzzy-match variants.
    common = sorted(resistance.keys() & names.keys())
    rows = {names[k]: resistance[k] for k in common}
    if len(rows) != len(common):
        raise SystemExit("敌人中文名称冲突，未安装")
    return (json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")


def install(exe, source, enemy_names=None):
    dest = ROOT / "tools" / "gcsim"
    files = {"LICENSE": (source / "LICENSE").read_bytes().replace(b"\r\n", b"\n"),
             "catalog.json": catalog(source / "ui/packages/ui/src/data"),
             "gcsim_windows_amd64.exe": exe.read_bytes()}
    if enemy_names is not None:
        files["target_catalog.json"] = target_catalog(source, enemy_names)
    for name, data in files.items():
        if hashlib.sha256(data).hexdigest() != CHECKS[name]:
            raise SystemExit(f"版本或文件内容不符，未安装 {name}")
        target = dest / name
        if target.exists() and target.read_bytes() != data:
            raise SystemExit(f"保留已有文件 {target}，未安装")
    dest.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        target = dest / name
        if not target.exists():
            with target.open("xb") as stream:
                stream.write(data)
        if target.read_bytes() != data:
            raise SystemExit(f"写入后核验失败 {name}")
    print("gcsim v2.52.1 已核验", dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("--enemy-names", type=Path, help="可选，中文敌人映射本地文件，来源为 " + ENEMY_NAMES)
    opts = parser.parse_args()
    install(opts.exe, opts.source, opts.enemy_names)
