"""Rebuild compact Chinese talent facts from a pinned public genshin-db package.

python scripts/sync_theater_skills.py
python scripts/sync_theater_skills.py --archive path/to/genshin-db-5.2.18.tgz --check

Only public metadata is fetched. No Node scripts, account inputs or model calls.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "models" / "skills"
VERSION = "5.2.18"
SOURCE = f"https://registry.npmjs.org/genshin-db/-/genshin-db-{VERSION}.tgz"
INTEGRITY = "kcnOttA7et2gEpg3jygXGxKOMP6M8ETTx5FvCU73mSF/FVbxMrtYtp95PJ6pUtV4/8NGBHzk0MpfZDrDvBWTgQ=="
PARAM = re.compile(r"{(param\d+)(?::([^}]+))?}")
TERMS = (
    "月结晶", "月感电", "月绽放", "月兆", "满辉", "夜魂", "战意", "生命之契", "蛇之狡谋",
    "元素转化", "结晶", "扩散", "蒸发", "融化", "感电", "冻结", "超载", "绽放", "燃烧", "激化",
    "护盾", "治疗", "生命值恢复", "恢复生命值", "元素抗性", "抗打断", "元素精通", "暴击率",
    "伤害减免", "嘲讽", "牵引", "石化", "协同攻击", "连携攻击", "伤害提升", "伤害加成",
    "暴击伤害", "元素能量", "冷却时间", "后台", "附魔", "长按", "蓄力",
    "普通攻击", "重击", "下落攻击", "攻击力", "防御力", "生命值上限", "元素爆发", "元素战技",
)


def _section(raw, name, offset=0):
    # Decode only one object from the 190 MB multilingual JSON. The verified
    # version stores ChineseSimplified first, with shared numeric stats later.
    marker = ('"' + name + '":').encode()
    start = raw.index(marker, offset) + len(marker)
    fragment = raw[start:start + 4_000_000].decode("utf-8", errors="ignore")
    return json.JSONDecoder().raw_decode(fragment)[0]


def read_package(archive):
    if base64.b64encode(hashlib.sha512(archive).digest()).decode() != INTEGRITY:
        raise ValueError("genshin-db 版本或完整性不匹配，保留现有索引")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package:
        raw = package.extractfile("package/src/min/data.min.json").read()
    cn = raw.index(b'"ChineseSimplified":')
    return (_section(raw, "characters", cn), _section(raw, "talents", cn),
            _section(raw, "talents", raw.index(b'"stats":')))


def _tags(description):
    tags = [s for s in TERMS if s in description
            and not (s in ("结晶", "感电", "绽放") and "月" + s in description)]
    for element in re.findall(r"([水火雷冰风岩草])元素(?:范围)?伤害", description):
        tags.append(element + "伤")
    return list(dict.fromkeys(tags))


def _value(values):
    def fmt(n):
        return f"{n:.4f}".rstrip("0").rstrip(".")
    if len(set(values)) == 1:
        return fmt(values[0])
    return f"{fmt(min(values))}–{fmt(max(values))}"


def _skill(skill, stats):
    desc = skill.get("description", "")
    entry = {"name": skill["name"], "terms": _tags(desc), "seconds": {}}
    charges = re.search(r"初始拥有(\d+)次可(?:使)?用次数", desc)
    if charges:
        entry["terms"].insert(0, f"初始{charges[1]}次")
    consecutive = re.search(r"可(?:以)?连续施放(\d+)次", desc)
    if consecutive:
        entry["terms"].insert(0, f"连放{consecutive[1]}次")
    for line in skill.get("attributes", {}).get("labels", []):
        label, _, spec = line.partition("|")
        matches = PARAM.findall(spec)
        if not matches or any("P" in form or not stats.get(p) for p, form in matches):
            continue
        if label == "元素能量":
            energy = stats[matches[0][0]]
            if len(set(energy)) == 1:
                entry["energy"] = energy[0]
        elif spec.endswith("秒"):
            entry["seconds"][label] = PARAM.sub(lambda m: _value(stats[m[1]]), spec)
        elif spec.endswith("层"):
            entry.setdefault("layers", {})[label] = PARAM.sub(lambda m: _value(stats[m[1]]), spec)
    return entry


def _brief(record, note):
    parts = []
    for slot in ("E", "Q"):
        skill = record[slot]
        times = skill["seconds"]
        values = [label.replace("冷却时间", "CD").replace("冷却", "CD") + v
                  for label, v in times.items() if "冷却" in label]
        if "energy" in skill:
            values.append(f'{skill["energy"]}能量')
        parts.append(slot + ("/".join(values) or skill["name"]))
    for slot in ("E", "Q"):
        for label, value in record[slot]["seconds"].items():
            if "冷却" not in label and ("持续" in label or "时间" in label):
                short = label.replace("持续时间", "持续").replace("激活时间", "激活")
                parts.append(slot + short + value)
    if note:
        parts.extend(note.split("。"))
    else:
        for slot in ("E", "Q"):
            skill = record[slot]
            terms = "、".join(skill["terms"][:3])
            parts.append(slot + skill["name"] + ("涉及" + terms if terms else ""))
        terms = list(dict.fromkeys(t for p in record["passives"] for t in p["terms"]))
        if terms:
            parts.insert(2, "天赋涉及" + "、".join(terms[:4]))
    result = ""
    for part in parts:
        proposed = "。".join(filter(None, [result, part]))
        if len(proposed) <= 120:
            result = proposed
    return result


def build_index(characters, talents, stats, notes):
    records = {}
    for key, talent in sorted(talents.items()):
        if key not in stats:
            raise ValueError(f"缺少技能数值 {key}")
        name = talent["name"]
        character = characters.get(key, {})
        record = {"name": name, "talent_id": talent["id"], "element": character.get("elementText"),
                  "weapon": character.get("weaponText"), "passives": []}
        if key.startswith("traveler"):
            element = re.search(r"([水火雷冰风岩草])元素", name)[1]
            record.update(element=element, aliases=[element + "主", "旅行者" + element])
        for slot, field in (("E", "combat2"), ("Q", "combat3")):
            record[slot] = _skill(talent[field], stats[key][field])
        for field, value in talent.items():
            if field.startswith("passive") and value and value.get("description"):
                record["passives"].append({"name": value["name"], "terms": _tags(value["description"])})
        note = notes.get(key, "")
        if note:
            record["reviewed"] = note
        record["compact"] = _brief(record, note)
        records[key] = record
    return {"schema": 1, "package": "genshin-db", "version": VERSION, "source": SOURCE,
            "project": "https://github.com/theBowja/genshin-db", "locale": "ChineseSimplified",
            "units": "秒，范围表示天赋等级差异。词条只表明文本涉及该机制，不代表无条件生效。",
            "skills": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="使用已经下载的同版本 npm 压缩包")
    parser.add_argument("--check", action="store_true", help="只比对生成结果，不写入")
    args = parser.parse_args()
    notes = json.loads((ROOT / "reviewed.json").read_text(encoding="utf-8"))
    if notes["version"] != VERSION:
        raise ValueError("请核对人工摘要对应的版本")
    if args.archive:
        data = args.archive.read_bytes()
    else:
        with urllib.request.urlopen(SOURCE, timeout=60) as response:
            data = response.read(48 * 1024 * 1024)
    catalog = build_index(*read_package(data), notes["facts"])
    skills = catalog["skills"]
    if len(skills) != 131 or not set(notes["facts"]).issubset(skills):
        raise ValueError("技能索引不完整，保留现有版本")
    dest = ROOT / "catalog.json"
    payload = (json.dumps(catalog, ensure_ascii=False, indent=2) + "\n").encode()
    if args.check:
        if not dest.is_file() or dest.read_bytes() != payload:
            raise SystemExit("生成结果与现有文件不一致")
    else:
        pending = dest.with_suffix(".json.new")
        pending.write_bytes(payload)
        pending.replace(dest)
    print(f"genshin-db {VERSION} · {len(skills)} 组天赋 · {dest.name}")


if __name__ == "__main__":
    main()
