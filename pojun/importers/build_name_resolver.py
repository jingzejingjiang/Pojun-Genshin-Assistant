"""
build_name_resolver.py — 零硬编码的外部中英文映射构建器。

功能：
1. 支持离线输入本地 JSON（EnkaNetwork API-docs 格式的 characters.json / loc.json，
   以及可选的 weapons / artifacts / aliases JSON），也支持显式 CLI --fetch-enka 在线拉取。
2. 输出标准 name_map_zh_en.json，可直接被 good_importer.NameResolver.from_json_file() 加载。
3. 自动处理旅行者元素变体（Traveler<Element>），保留别名映射，并生成结构化校验报告
   （重复 key、缺失中文名、缺失英文名、版本号与各域计数）。
4. 零硬编码原则：不内置任何具体角色名单、配队或演示数据。
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

ENKA_DEFAULT_CHARACTERS_URL = (
    "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/characters.json"
)
ENKA_DEFAULT_LOC_URL = (
    "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/loc.json"
)

# 协议级元素映射（用于生成旅行者元素变体，不含具体用户数据）
ELEMENT_CODE_TO_SUFFIX: Mapping[str, Tuple[str, str]] = {
    "Wind": ("Anemo", "风"),
    "Rock": ("Geo", "岩"),
    "Electric": ("Electro", "雷"),
    "Grass": ("Dendro", "草"),
    "Water": ("Hydro", "水"),
    "Fire": ("Pyro", "火"),
    "Ice": ("Cryo", "冰"),
    "Anemo": ("Anemo", "风"),
    "Geo": ("Geo", "岩"),
    "Electro": ("Electro", "雷"),
    "Dendro": ("Dendro", "草"),
    "Hydro": ("Hydro", "水"),
    "Pyro": ("Pyro", "火"),
    "Cryo": ("Cryo", "冰"),
}

# Enka 常见的中文语言键优先级
ZH_LANG_KEYS = ("zh-CN", "zh_CN", "zh", "CHS")
EN_LANG_KEYS = ("en", "en-US", "EN")

DEFAULT_USER_AGENT = (
    "Pojun-Genshin-Assistant/1.0 (read-only metadata builder; +https://enka.network/)"
)


@dataclass
class BuildReport:
    schema_version: str
    generated_at: str
    source_mode: str
    characters_count: int = 0
    weapons_count: int = 0
    artifacts_count: int = 0
    aliases_count: int = 0
    duplicate_keys: List[Dict[str, str]] = field(default_factory=list)
    missing_zh: List[Dict[str, str]] = field(default_factory=list)
    missing_en: List[Dict[str, str]] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return not self.duplicate_keys and not self.missing_zh

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["is_clean"] = self.is_clean
        return d


def to_good_key(raw_name: str) -> str:
    """将英文名称或内部名归一化为 GOOD 规范 PascalCase key（移除符号与空格）。"""
    if not raw_name:
        return ""
    tokens = re.findall(r"[A-Za-z0-9]+", raw_name)
    if not tokens:
        return raw_name.strip()
    return "".join(tok[0].upper() + tok[1:] if len(tok) > 1 else tok.upper() for tok in tokens)


def _extract_loc_table(loc_json: Mapping[str, Any], candidates: Sequence[str]) -> Mapping[str, str]:
    for key in candidates:
        table = loc_json.get(key)
        if isinstance(table, Mapping):
            return table
    return {}


def _lookup_text(table: Mapping[str, str], text_hash: Any) -> str:
    if text_hash is None:
        return ""
    val = table.get(str(text_hash))
    return str(val).strip() if val is not None else ""


def _record_entry(
    domain: str,
    target: Dict[str, Dict[str, Any]],
    good_key: str,
    name_zh: str,
    name_en: str,
    source_id: str,
    aliases: Optional[Sequence[str]],
    report: BuildReport,
) -> None:
    if not good_key:
        return
    if good_key in target:
        report.duplicate_keys.append(
            {"domain": domain, "key": good_key, "source_id": source_id}
        )
        # 合并已有条目，避免覆盖丢失非空名称
        existing = target[good_key]
        if not existing.get("zh") and name_zh:
            existing["zh"] = name_zh
        if not existing.get("en") and name_en:
            existing["en"] = name_en
        if aliases:
            merged = list(dict.fromkeys([*(existing.get("aliases") or []), *aliases]))
            existing["aliases"] = merged
        return

    entry: Dict[str, Any] = {"zh": name_zh, "en": name_en}
    if aliases:
        entry["aliases"] = list(dict.fromkeys(a.strip() for a in aliases if a and a.strip()))
    target[good_key] = entry

    if not name_zh:
        report.missing_zh.append({"domain": domain, "key": good_key, "source_id": source_id})
    if not name_en:
        report.missing_en.append({"domain": domain, "key": good_key, "source_id": source_id})


def _ingest_enka_characters(
    enka_chars: Mapping[str, Any],
    zh_table: Mapping[str, str],
    en_table: Mapping[str, str],
    report: BuildReport,
) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for avatar_id, info in enka_chars.items():
        if not isinstance(info, Mapping):
            continue
        name_hash = info.get("NameTextMapHash")
        name_zh = _lookup_text(zh_table, name_hash)
        name_en = _lookup_text(en_table, name_hash)
        raw_en = name_en or str(info.get("SideIconName") or avatar_id)
        base_key = to_good_key(name_en) if name_en else to_good_key(str(avatar_id))

        # 检测旅行者（Enka avatar_id 以 10000005 / 10000007 开头，或带元素后缀 -Element）
        is_traveler = str(avatar_id).startswith(("10000005", "10000007"))
        elem_raw = str(info.get("Element") or "")
        if is_traveler and elem_raw in ELEMENT_CODE_TO_SUFFIX:
            en_suffix, zh_suffix = ELEMENT_CODE_TO_SUFFIX[elem_raw]
            good_key = f"Traveler{en_suffix}"
            disp_zh = f"{name_zh}（{zh_suffix}）" if name_zh else ""
            disp_en = f"{name_en} ({en_suffix})" if name_en else good_key
            _record_entry(
                "characters",
                out,
                good_key,
                disp_zh,
                disp_en,
                str(avatar_id),
                aliases=[f"{en_suffix}Traveler", f"{zh_suffix}主"] if name_zh else [f"{en_suffix}Traveler"],
                report=report,
            )
            continue

        _record_entry(
            "characters",
            out,
            base_key,
            name_zh,
            name_en or raw_en,
            str(avatar_id),
            aliases=None,
            report=report,
        )
    return out


def _ingest_generic_domain(
    domain: str,
    raw_items: Union[Mapping[str, Any], Sequence[Mapping[str, Any]], None],
    zh_table: Mapping[str, str],
    en_table: Mapping[str, str],
    report: BuildReport,
) -> Dict[str, Dict[str, Any]]:
    """
    支持两种通用离线格式：
    1) 字典映射：{ "<GoodKey或ID>": { "zh": "...", "en": "...", "aliases": [...] } }
       或带 NameTextMapHash 的 Enka 样式条目。
    2) 数组条目：[{ "id": "...", "key": "...", "zh": "...", "en": "...", "NameTextMapHash": ... }]
    """
    out: Dict[str, Dict[str, Any]] = {}
    if not raw_items:
        return out

    pairs: List[Tuple[str, Mapping[str, Any]]] = []
    if isinstance(raw_items, Mapping):
        for k, v in raw_items.items():
            if isinstance(v, Mapping):
                pairs.append((str(k), v))
    elif isinstance(raw_items, Sequence) and not isinstance(raw_items, (str, bytes)):
        for idx, v in enumerate(raw_items):
            if isinstance(v, Mapping):
                pairs.append((str(v.get("key") or v.get("id") or idx), v))

    for source_id, info in pairs:
        name_zh = str(info.get("zh") or "").strip()
        name_en = str(info.get("en") or "").strip()
        if not name_zh and info.get("NameTextMapHash") is not None:
            name_zh = _lookup_text(zh_table, info.get("NameTextMapHash"))
        if not name_en and info.get("NameTextMapHash") is not None:
            name_en = _lookup_text(en_table, info.get("NameTextMapHash"))

        raw_key = str(info.get("key") or source_id).strip()
        good_key = raw_key if re.fullmatch(r"[A-Z][A-Za-z0-9]*", raw_key) else to_good_key(name_en or raw_key)
        aliases = info.get("aliases") if isinstance(info.get("aliases"), list) else None

        _record_entry(domain, out, good_key, name_zh, name_en, source_id, aliases, report)
    return out


def _apply_aliases(
    name_map: Dict[str, Dict[str, Dict[str, Any]]],
    aliases_json: Optional[Mapping[str, Mapping[str, Sequence[str]]]],
) -> int:
    if not aliases_json:
        return 0
    total = 0
    for domain in ("characters", "weapons", "artifacts"):
        domain_aliases = aliases_json.get(domain)
        if not isinstance(domain_aliases, Mapping):
            continue
        target = name_map.get(domain, {})
        for good_key, alias_list in domain_aliases.items():
            if good_key not in target or not isinstance(alias_list, Sequence):
                continue
            existing = list(target[good_key].get("aliases") or [])
            for a in alias_list:
                a_clean = str(a).strip()
                if a_clean and a_clean not in existing:
                    existing.append(a_clean)
                    total += 1
            if existing:
                target[good_key]["aliases"] = existing
    return total


def build_name_map(
    *,
    enka_characters: Optional[Mapping[str, Any]] = None,
    loc_json: Optional[Mapping[str, Any]] = None,
    weapons_data: Union[Mapping[str, Any], Sequence[Mapping[str, Any]], None] = None,
    artifacts_data: Union[Mapping[str, Any], Sequence[Mapping[str, Any]], None] = None,
    aliases_data: Optional[Mapping[str, Mapping[str, Sequence[str]]]] = None,
    schema_version: str = "1.0.0",
    source_mode: str = "offline",
) -> Tuple[Dict[str, Any], BuildReport]:
    """构建标准 name_map_zh_en.json 字典与校验报告。"""
    now_iso = datetime.now(timezone.utc).isoformat()
    report = BuildReport(
        schema_version=schema_version,
        generated_at=now_iso,
        source_mode=source_mode,
    )

    loc_map = loc_json or {}
    zh_table = _extract_loc_table(loc_map, ZH_LANG_KEYS)
    en_table = _extract_loc_table(loc_map, EN_LANG_KEYS)

    characters = _ingest_enka_characters(enka_characters or {}, zh_table, en_table, report)
    weapons = _ingest_generic_domain("weapons", weapons_data, zh_table, en_table, report)
    artifacts = _ingest_generic_domain("artifacts", artifacts_data, zh_table, en_table, report)

    name_map: Dict[str, Any] = {
        "meta": {
            "schema_version": schema_version,
            "generated_at": now_iso,
            "source_mode": source_mode,
        },
        "characters": dict(sorted(characters.items())),
        "weapons": dict(sorted(weapons.items())),
        "artifacts": dict(sorted(artifacts.items())),
    }

    aliases_count = _apply_aliases(name_map, aliases_data)
    report.characters_count = len(name_map["characters"])
    report.weapons_count = len(name_map["weapons"])
    report.artifacts_count = len(name_map["artifacts"])
    report.aliases_count = aliases_count
    return name_map, report


def _load_json(path: Optional[str]) -> Optional[Any]:
    if not path:
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _fetch_json(url: str, timeout: int = 20) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": DEFAULT_USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="构建 Pojun-Genshin-Assistant 外部中英文 JSON 映射表")
    parser.add_argument("--characters-json", help="本地 Enka characters.json 路径")
    parser.add_argument("--loc-json", help="本地 Enka loc.json 路径")
    parser.add_argument("--weapons-json", help="本地武器映射 JSON 路径")
    parser.add_argument("--artifacts-json", help="本地圣遗物套装映射 JSON 路径")
    parser.add_argument("--aliases-json", help="可选别名补充 JSON 路径")
    parser.add_argument("--fetch-enka", action="store_true", help="显式在线拉取 EnkaNetwork API-docs 公开 JSON")
    parser.add_argument("--version", default="1.0.0", help="输出映射表版本号")
    parser.add_argument("--output", required=True, help="输出 name_map_zh_en.json 路径")
    parser.add_argument("--report-json", help="可选输出校验报告 JSON 路径")
    args = parser.parse_args(argv)

    if args.fetch_enka:
        enka_chars = _fetch_json(ENKA_DEFAULT_CHARACTERS_URL)
        loc_json = _fetch_json(ENKA_DEFAULT_LOC_URL)
        source_mode = "enka_api_docs_online"
    else:
        enka_chars = _load_json(args.characters_json)
        loc_json = _load_json(args.loc_json)
        source_mode = "offline"

    weapons_data = _load_json(args.weapons_json)
    artifacts_data = _load_json(args.artifacts_json)
    aliases_data = _load_json(args.aliases_json)

    name_map, report = build_name_map(
        enka_characters=enka_chars,
        loc_json=loc_json,
        weapons_data=weapons_data,
        artifacts_data=artifacts_data,
        aliases_data=aliases_data,
        schema_version=args.version,
        source_mode=source_mode,
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(name_map, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.report_json:
        rep_path = Path(args.report_json)
        rep_path.parent.mkdir(parents=True, exist_ok=True)
        rep_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"[OK] Built {out_path} (v{report.schema_version}, mode={report.source_mode}): "
        f"chars={report.characters_count}, weapons={report.weapons_count}, "
        f"artifacts={report.artifacts_count}, dup={len(report.duplicate_keys)}, "
        f"missing_zh={len(report.missing_zh)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
