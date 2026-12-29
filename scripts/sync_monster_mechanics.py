#!/usr/bin/env python3
"""Sync structured Genshin monster resistances/mechanics and Imaginarium Theater
season data from BWIKI MediaWiki JSON API (https://wiki.biligame.com/ys/api.php).

Design principles:
- Read-only with respect to `models/monsters/`: NEVER modifies `models/monsters/`.
- Writes synced cache with full provenance metadata to `assets/wiki/`.
- Zero invented stats: only records values explicitly present in the fetched
  Wiki infobox / wikitext.
- Uses Python stdlib only (no extra dependencies, no auth required).

Examples:
    python scripts/sync_monster_mechanics.py --monsters "火史莱姆,熔岩游像·流燃体,蕴光月守宫"
    python scripts/sync_monster_mechanics.py --from-index --limit 40
    python scripts/sync_monster_mechanics.py --theater-year 2026
    python scripts/sync_monster_mechanics.py --from-index --theater-year 2026 --dry-run
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INDEX_PATH = ROOT / "models" / "monsters" / "index.json"
DEFAULT_OUT_DIR = ROOT / "assets" / "wiki"
DEFAULT_MONSTER_OUT = DEFAULT_OUT_DIR / "monster_mechanics.json"
DEFAULT_THEATER_OUT = DEFAULT_OUT_DIR / "theater_stage_data.json"

BWIKI_API = "https://wiki.biligame.com/ys/api.php"
BWIKI_PAGE_BASE = "https://wiki.biligame.com/ys/"
USER_AGENT = (
    "Mozilla/5.0 (compatible; Pojun-Genshin-Assistant/0.6.0; "
    "+https://github.com/jingzejingjiang/Pojun-Genshin-Assistant)"
)

_RES_FIELDS = {
    "物抗": "Physical",
    "火抗": "Pyro",
    "水抗": "Hydro",
    "冰抗": "Cryo",
    "雷抗": "Electro",
    "风抗": "Anemo",
    "岩抗": "Geo",
    "草抗": "Dendro",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _api_get(
    params: dict[str, str],
    timeout: float = 20.0,
    max_retries: int = 3,
    base_backoff: float = 3.0,
) -> dict[str, Any]:
    url = BWIKI_API + "?" + urllib.parse.urlencode(params)
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 567) and attempt < max_retries:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    wait_s = float(retry_after) if retry_after else base_backoff * (2 ** attempt)
                except ValueError:
                    wait_s = base_backoff * (2 ** attempt)
                wait_s = min(max(wait_s, 1.0), 30.0)
                time.sleep(wait_s)
                continue
            raise
    raise RuntimeError("BWIKI API retry exhausted")


def _fetch_pages_batch(titles: list[str], timeout: float = 20.0) -> dict[str, dict[str, Any]]:
    """Fetch up to 25 BWIKI pages in one MediaWiki JSON API request."""
    if not titles:
        return {}
    data = _api_get(
        {
            "action": "query",
            "prop": "revisions",
            "rvprop": "content|timestamp|ids",
            "rvslots": "main",
            "redirects": "1",
            "format": "json",
            "titles": "|".join(titles),
        },
        timeout=timeout,
    )
    query = data.get("query") or {}
    # Resolve redirects/normalized titles back to requested names
    redirect_map: dict[str, str] = {}
    for item in query.get("redirects") or ():
        redirect_map[item.get("from", "")] = item.get("to", "")
    norm_map: dict[str, str] = {}
    for item in query.get("normalized") or ():
        norm_map[item.get("from", "")] = item.get("to", "")

    pages_by_title: dict[str, dict[str, Any]] = {}
    for page in (query.get("pages") or {}).values():
        if "missing" in page or not page.get("revisions"):
            continue
        title = page.get("title", "")
        rev = page["revisions"][0]
        content = (rev.get("slots") or {}).get("main", {}).get("*", "")
        if not content:
            content = rev.get("*", "")
        pages_by_title[title] = {
            "title": title,
            "pageid": page.get("pageid"),
            "revid": rev.get("revid"),
            "timestamp": rev.get("timestamp"),
            "content": content,
        }

    result: dict[str, dict[str, Any]] = {}
    for requested in titles:
        cur = norm_map.get(requested, requested)
        cur = redirect_map.get(cur, cur)
        if cur in pages_by_title:
            result[requested] = pages_by_title[cur]
    return result


def _clean_wikitext(raw: str, *, preserve_br: bool = False) -> str:
    text = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
    text = re.sub(r"<br\s*/?>", "\n" if preserve_br else " ", text, flags=re.I)
    text = re.sub(r"\[\[[^\]|]+\|([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    # Unwrap simple display templates such as {{颜色|红|210%}} or {{黑幕|...}}
    for _ in range(3):
        updated = re.sub(r"\{\{颜色\|[^|{}]+\|([^{}]+)\}\}", r"\1", text)
        updated = re.sub(r"\{\{黑幕\|([^{}]+)\}\}", r"\1", updated)
        if updated == text:
            break
        text = updated
    text = text.replace("'''", "")
    return text.strip()


_SHIELD_STATE_KEYWORDS = ("护甲", "护盾", "入战", "登场", "有盾", "护罩", "盾")
_WEAK_STATE_KEYWORDS = ("破甲", "破盾", "虚弱", "瘫痪", "击破", "晕厥", "无盾")
_BASE_STATE_KEYWORDS = ("常态", "通常", "普通", "常规")
_ABYSS_STATE_KEYWORDS = ("深境螺旋", "深渊")


def _parse_res_cell_values(raw: str) -> list[int | float | str]:
    """Parse one BWIKI resistance cell, preserving multiple `<br>`-separated values."""
    cleaned = _clean_wikitext(raw, preserve_br=True)
    if not cleaned:
        return []
    chunks = [c.strip() for c in cleaned.splitlines() if c.strip()]
    values: list[int | float | str] = []
    for chunk in chunks:
        if "∞" in chunk or "免" in chunk or "免疫" in chunk:
            values.append("immune")
            continue
        m = re.search(r"(-?\d+(?:\.\d+)?)\s*%", chunk)
        if m:
            num = float(m.group(1))
            values.append(int(num) if num.is_integer() else num)
    return values


def _is_shielded_state(label: str) -> bool:
    if not label:
        return False
    if any(k in label for k in _WEAK_STATE_KEYWORDS):
        return False
    return any(k in label for k in _SHIELD_STATE_KEYWORDS)


def _is_base_state(label: str) -> bool:
    if not label:
        return False
    if any(k in label for k in _ABYSS_STATE_KEYWORDS):
        return False
    return any(k in label for k in _BASE_STATE_KEYWORDS)


def _is_abyss_state(label: str) -> bool:
    return bool(label) and any(k in label for k in _ABYSS_STATE_KEYWORDS)


def _is_weak_state(label: str) -> bool:
    return bool(label) and any(k in label for k in _WEAK_STATE_KEYWORDS)


def _format_res_summary(res_map: dict[str, int | float | str]) -> str:
    if not res_map:
        return ""
    numeric_vals = [v for v in res_map.values() if isinstance(v, (int, float))]
    if len(numeric_vals) == len(res_map) and len(set(numeric_vals)) == 1:
        return f"全抗{numeric_vals[0]}%"
    parts: list[str] = []
    for el, val in res_map.items():
        parts.append(f"{el}免疫" if val == "immune" else f"{el}抗{val}%")
    return "、".join(parts)


def _parse_infobox(
    wikitext: str,
    template_name: str = "怪物信息栏",
    *,
    preserve_br: bool = False,
) -> dict[str, str]:
    """Extract top-level `|key=value` fields from a BWIKI infobox template."""
    marker = "{{" + template_name
    start = wikitext.find(marker)
    if start < 0:
        return {}
    # Walk balanced braces so nested templates like {{颜色|红1|免}} stay intact.
    depth = 0
    end = len(wikitext)
    i = start
    while i < len(wikitext) - 1:
        pair = wikitext[i : i + 2]
        if pair == "{{":
            depth += 1
            i += 2
            continue
        if pair == "}}":
            depth -= 1
            i += 2
            if depth == 0:
                end = i - 2
                break
            continue
        i += 1
    block = wikitext[start + len(marker) : end]
    fields: dict[str, str] = {}
    # Split only on `|` at brace depth 0
    parts: list[str] = []
    buf: list[str] = []
    d = 0
    j = 0
    while j < len(block):
        if block[j : j + 2] == "{{":
            d += 1
            buf.append("{{")
            j += 2
        elif block[j : j + 2] == "}}":
            d = max(0, d - 1)
            buf.append("}}")
            j += 2
        elif block[j] == "|" and d == 0:
            parts.append("".join(buf))
            buf = []
            j += 1
        else:
            buf.append(block[j])
            j += 1
    if buf:
        parts.append("".join(buf))

    for part in parts:
        if "=" not in part:
            continue
        k, _, v = part.partition("=")
        key = k.strip()
        if key:
            fields[key] = _clean_wikitext(v, preserve_br=preserve_br)
    return fields


def _extract_res_states(raw_fields: dict[str, str]) -> tuple[list[dict[str, Any]], bool]:
    """Extract numbered BWIKI resistance states (`抗性状态`, `抗性状态2`, ...).

    Returns `(states, has_multi_value_cell)`.
    """
    states: list[dict[str, Any]] = []
    has_multi_value_cell = False

    # Collect all suffixes: "" for state 1, "2", "3", ... in numeric order
    suffixes = [""]
    numbered = sorted(
        {
            m.group(1)
            for k in raw_fields
            for m in [re.match(r"^(?:抗性状态|物抗|火抗|水抗|冰抗|雷抗|风抗|岩抗|草抗)(\d+)$", k)]
            if m
        },
        key=int,
    )
    suffixes.extend(numbered)

    for suffix in suffixes:
        state_label = _clean_wikitext(raw_fields.get(f"抗性状态{suffix}", ""))
        cell_lists: dict[str, list[int | float | str]] = {}
        max_len = 0
        for zh_key, en_el in _RES_FIELDS.items():
            raw_val = raw_fields.get(f"{zh_key}{suffix}", "").strip()
            if not raw_val:
                continue
            vals = _parse_res_cell_values(raw_val)
            if vals:
                cell_lists[en_el] = vals
                if len(vals) > max_len:
                    max_len = len(vals)
        if not cell_lists:
            continue
        if max_len > 1:
            has_multi_value_cell = True
            for idx in range(max_len):
                res_map: dict[str, int | float | str] = {}
                for en_el, vals in cell_lists.items():
                    if idx < len(vals):
                        res_map[en_el] = vals[idx]
                states.append(
                    {
                        "state": state_label or f"状态{idx + 1}",
                        "resistances": res_map,
                        "multi_value_index": idx + 1,
                    }
                )
        else:
            res_map = {en_el: vals[0] for en_el, vals in cell_lists.items()}
            states.append({"state": state_label, "resistances": res_map})
    return states, has_multi_value_cell


def parse_monster_page(requested_name: str, page: dict[str, Any], fetched_at: str) -> dict[str, Any] | None:
    """Parse structured resistance/immunity/shield-state metadata from a BWIKI monster page."""
    raw_fields = _parse_infobox(page.get("content", ""), "怪物信息栏", preserve_br=True)
    if not raw_fields:
        return None
    fields = {k: re.sub(r"\s+", " ", v).strip() for k, v in raw_fields.items()}

    states, has_multi_value_cell = _extract_res_states(raw_fields)
    resistances: dict[str, int | float | str] = {}
    base_res: dict[str, int | float | str] = {}
    shield_res: dict[str, int | float | str] = {}
    shield_res_state = ""
    immune: list[str] = []
    high_res: dict[str, int | float] = {}
    state_notes_parts: list[str] = []

    def _collect_immune_and_high(res_map: dict[str, int | float | str]) -> tuple[list[str], dict[str, int | float]]:
        imm: list[str] = []
        hi: dict[str, int | float] = {}
        for en_el, val in res_map.items():
            if val == "immune":
                imm.append(en_el)
            elif isinstance(val, (int, float)) and val >= 70:
                hi[en_el] = int(round(val)) if float(val).is_integer() else val
        return imm, hi

    if len(states) == 1 and not has_multi_value_cell:
        only_state = states[0]
        only_label = only_state.get("state", "")
        only_map = dict(only_state.get("resistances") or {})
        if _is_shielded_state(only_label):
            # Single-state entry is explicitly tagged as shielded/entry-state:
            # do not blindly treat temporary high RES as permanent immunity/base high_res.
            shield_res = only_map
            shield_res_state = only_label
            resistances = dict(only_map)
            immune, _ = _collect_immune_and_high(only_map)
            state_notes_parts.append(f"{only_label}:{_format_res_summary(only_map)}(非永久常态)")
        else:
            resistances = only_map
            immune, high_res = _collect_immune_and_high(only_map)
    elif len(states) >= 2:
        # Classify states strictly by BWIKI state labels & values
        base_candidate = next((s for s in states if _is_base_state(s.get("state", ""))), None)
        shield_candidates = [
            s for s in states
            if _is_shielded_state(s.get("state", "")) and not _is_abyss_state(s.get("state", ""))
        ]
        if not shield_candidates:
            shield_candidates = [s for s in states if _is_shielded_state(s.get("state", ""))]

        if has_multi_value_cell and not base_candidate and not shield_candidates:
            # Multi-value `<br>` cells without per-row state labels (e.g., 千年珍珠骏麟):
            # pick the state with the lowest numeric average as likely base/normal,
            # and the highest numeric average as shielded/temporary-high RES.
            def _avg_res(st: dict[str, Any]) -> float:
                nums = [v for v in (st.get("resistances") or {}).values() if isinstance(v, (int, float))]
                return sum(nums) / len(nums) if nums else 0.0

            ordered = sorted(states, key=_avg_res)
            base_candidate = ordered[0]
            highest_candidate = ordered[-1]
            if highest_candidate is not base_candidate:
                shield_res = dict(highest_candidate.get("resistances") or {})
                shield_res_state = "多状态峰值(待结合备注)"
            base_res = dict(base_candidate.get("resistances") or {})
            resistances = dict(base_res)
            immune, high_res = _collect_immune_and_high(base_res)
            # Only record true immunities; high_res is left to base_res (never temporary peak)
            state_notes_parts.append(
                "多状态抗性:" + "；".join(
                    f"{s.get('state') or '状态'}({_format_res_summary(s.get('resistances') or {})})"
                    for s in states
                )
            )
        else:
            if base_candidate is not None:
                base_res = dict(base_candidate.get("resistances") or {})
                resistances = dict(base_res)
                immune, high_res = _collect_immune_and_high(base_res)
            if shield_candidates:
                primary_shield = shield_candidates[0]
                shield_res = dict(primary_shield.get("resistances") or {})
                shield_res_state = primary_shield.get("state", "")
                if not resistances:
                    # No explicit 常态 state (e.g., 魔像督军: 入战/护甲/破甲).
                    # Keep shield_res separate and do NOT populate permanent high_res.
                    non_abyss = [s for s in states if not _is_abyss_state(s.get("state", ""))]
                    non_weak = [s for s in non_abyss if not _is_weak_state(s.get("state", ""))]
                    # Prefer active combat `护甲` over brief `入战` animation if both exist
                    combat_state = next(
                        (s for s in non_weak if "入战" not in s.get("state", "") and "登场" not in s.get("state", "")),
                        primary_shield,
                    )
                    resistances = dict(combat_state.get("resistances") or {})
                    immune, _ = _collect_immune_and_high(resistances)
            elif not resistances:
                resistances = dict(states[0].get("resistances") or {})
                immune, high_res = _collect_immune_and_high(resistances)

            state_notes_parts.append(
                "；".join(
                    f"{s.get('state') or '常态'}:{_format_res_summary(s.get('resistances') or {})}"
                    for s in states
                )
            )

    title = page.get("title") or requested_name
    entry: dict[str, Any] = {
        "name_zh": requested_name,
        "wiki_title": title,
        "source_url": BWIKI_PAGE_BASE + urllib.parse.quote(title),
        "revid": page.get("revid"),
        "page_timestamp": page.get("timestamp"),
        "fetched_at": fetched_at,
    }
    if resistances:
        entry["resistances"] = resistances
    if base_res:
        entry["base_res"] = base_res
    if shield_res:
        entry["shield_res"] = shield_res
    if shield_res_state:
        entry["shield_res_state"] = shield_res_state
    if len(states) >= 2 or (len(states) == 1 and _is_shielded_state(states[0].get("state", ""))):
        entry["res_states"] = [
            {"state": s.get("state") or "常态", "resistances": s.get("resistances") or {}}
            for s in states
        ]
    if immune:
        entry["immune"] = immune
    if high_res:
        entry["high_res"] = high_res
    for src_key, dst_key in (
        ("自身附着属性", "element_aura"),
        ("元素属性", "element_type"),
        ("怪物类别", "rank"),
        ("抗性状态", "res_state"),
        ("护盾类型", "shield_type"),
        ("盾值", "shield_value"),
        ("实装版本", "version_added"),
        ("怪物分类", "category"),
        ("怪物类型", "family"),
        ("TAG", "raw_tags"),
    ):
        val = fields.get(src_key, "").strip()
        if val and val not in ("无", "暂无", "/"):
            entry[dst_key] = val

    res_notes = fields.get("抗性备注", "").strip()
    if not res_notes:
        fallback_note = fields.get("备注", "").strip()
        if fallback_note and "抗" in fallback_note:
            res_notes = fallback_note
    if res_notes and res_notes not in ("无", "暂无", "/"):
        entry["res_notes"] = res_notes
        state_notes_parts.append(res_notes)

    if state_notes_parts:
        entry["state_notes"] = " | ".join(state_notes_parts)

    # Build concise factual summary strictly from parsed fields
    parts: list[str] = []
    if immune:
        parts.append(f"免疫{'/'.join(immune)}元素伤害")
    if high_res:
        hr_text = "、".join(f"{el}抗{val}%" for el, val in high_res.items())
        parts.append(f"常态高抗:{hr_text}")
    if shield_res:
        sh_label = f"({shield_res_state})" if shield_res_state else ""
        parts.append(f"护盾/临时抗性{sh_label}:{_format_res_summary(shield_res)}")
    if entry.get("element_aura"):
        parts.append(f"常驻附着:{entry['element_aura']}")
    if entry.get("shield_type"):
        parts.append(f"护盾类型:{entry['shield_type']}")
    if entry.get("raw_tags"):
        parts.append(f"标签:{entry['raw_tags']}")
    if parts:
        entry["fact"] = "；".join(parts) + "。"
    return entry


def parse_theater_year_page(year: int, page: dict[str, Any], fetched_at: str) -> dict[str, Any]:
    """Extract structured season overview entries from `幻想真境剧诗/<year>`."""
    content = page.get("content", "")
    # Split by level-2 season headers: `==第XX期==`
    sections = re.split(r"(?m)^==\s*(第\d+期)\s*==\s*$", content)
    seasons: list[dict[str, Any]] = []
    for i in range(1, len(sections) - 1, 2):
        label = sections[i].strip()
        body = sections[i + 1]
        m_time = re.search(r"===\s*时间\s*===\s*\n([^\n]+)", body)
        period_text = _clean_wikitext(m_time.group(1)) if m_time else ""
        # Extract boss / stage links from wiki tables or lists when present
        # Match only first-column table cells (character name, not weapon icon in column 2)
        opening_names = list(dict.fromkeys(
            re.findall(r"(?m)^\|\s*\{\{图标\|小\|([^|}]+)\}\}", body.split("===特别邀请角色")[0])
        ))[:6]
        boss_names = list(dict.fromkeys(
            re.findall(r"(?:首领|BOSS|强敌)[^|\n]{0,12}\[\[([^\]|#]+)", body)
        ))[:8]
        seasons.append(
            {
                "season_label": label,
                "period": period_text,
                "opening_characters_zh": opening_names,
                "referenced_boss_pages": boss_names,
            }
        )
    title = page.get("title") or f"幻想真境剧诗/{year}"
    return {
        "schema_version": 1,
        "source": "BWIKI",
        "api_endpoint": BWIKI_API,
        "source_url": BWIKI_PAGE_BASE + urllib.parse.quote(title),
        "year": year,
        "revid": page.get("revid"),
        "page_timestamp": page.get("timestamp"),
        "fetched_at": fetched_at,
        "seasons": seasons,
    }


def _load_monster_names_from_index(index_path: Path, limit: int = 0) -> list[str]:
    data = json.loads(index_path.read_text(encoding="utf-8-sig"))
    names: list[str] = []
    seen: set[str] = set()
    for labels in data.values():
        if isinstance(labels, list) and len(labels) == 1:
            n = str(labels[0]).strip()
            if n and n not in seen:
                seen.add(n)
                names.append(n)
    return names[:limit] if limit > 0 else names


def sync_monsters(
    names: list[str],
    out_path: Path,
    *,
    batch_size: int = 20,
    delay_s: float = 0.15,
    dry_run: bool = False,
) -> dict[str, Any]:
    fetched_at = _utc_now_iso()
    existing_monsters: dict[str, Any] = {}
    if out_path.is_file():
        try:
            prev = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(prev.get("monsters"), dict):
                existing_monsters = dict(prev["monsters"])
        except (OSError, ValueError):
            pass

    parsed_count = 0
    missing: list[str] = []
    stopped_due_to_rate_limit = False
    for start in range(0, len(names), batch_size):
        batch = names[start : start + batch_size]
        try:
            pages = _fetch_pages_batch(batch)
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 567):
                stopped_due_to_rate_limit = True
                break
            raise
        for name in batch:
            page = pages.get(name)
            if not page:
                missing.append(name)
                continue
            entry = parse_monster_page(name, page, fetched_at)
            if entry is None:
                missing.append(name)
                continue
            existing_monsters[name] = entry
            parsed_count += 1
        if delay_s > 0 and start + batch_size < len(names):
            time.sleep(delay_s)

    payload = {
        "schema_version": 1,
        "source": "BWIKI",
        "api_endpoint": BWIKI_API,
        "fetched_at": fetched_at,
        "monster_count": len(existing_monsters),
        "last_run_parsed": parsed_count,
        "last_run_missing_count": len(missing),
        "monsters": dict(sorted(existing_monsters.items())),
    }
    if stopped_due_to_rate_limit:
        payload["stopped_due_to_rate_limit"] = True
    if not dry_run:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "parsed": parsed_count,
        "missing": missing,
        "total": len(existing_monsters),
        "stopped_due_to_rate_limit": stopped_due_to_rate_limit,
        "out": str(out_path),
    }


def sync_theater(year: int, out_path: Path, *, dry_run: bool = False) -> dict[str, Any]:
    title = f"幻想真境剧诗/{year}"
    pages = _fetch_pages_batch([title])
    page = pages.get(title)
    if not page:
        raise RuntimeError(f"BWIKI page not found: {title}")
    payload = parse_theater_year_page(year, page, _utc_now_iso())
    if not dry_run:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"year": year, "seasons": len(payload["seasons"]), "revid": payload["revid"], "out": str(out_path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync Genshin Wiki (BWIKI) monster & Theater data.")
    parser.add_argument("--monsters", help="Comma-separated Chinese monster names to fetch.")
    parser.add_argument("--from-index", action="store_true", help="Read unique monster names from models/monsters/index.json (read-only).")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of monsters when using --from-index.")
    parser.add_argument("--batch-size", type=int, default=20, help="MediaWiki batch size (max 25).")
    parser.add_argument("--delay", type=float, default=1.0, help="Delay between batches in seconds.")
    parser.add_argument("--theater-year", type=int, default=0, help="Sync 幻想真境剧诗/<year> season overview.")
    parser.add_argument("--monster-out", type=Path, default=DEFAULT_MONSTER_OUT)
    parser.add_argument("--theater-out", type=Path, default=DEFAULT_THEATER_OUT)
    parser.add_argument("--dry-run", action="store_true", help="Fetch and parse without writing files.")
    args = parser.parse_args(argv)

    if not args.monsters and not args.from_index and not args.theater_year:
        parser.print_help()
        return 1

    if args.monsters or args.from_index:
        names: list[str] = []
        if args.monsters:
            names.extend([s.strip() for s in args.monsters.split(",") if s.strip()])
        if args.from_index:
            names.extend(_load_monster_names_from_index(DEFAULT_INDEX_PATH, limit=args.limit))
        names = list(dict.fromkeys(names))
        res = sync_monsters(
            names,
            args.monster_out,
            batch_size=max(1, min(25, args.batch_size)),
            delay_s=max(0.0, args.delay),
            dry_run=args.dry_run,
        )
        print(json.dumps({"monsters": res}, ensure_ascii=False))

    if args.theater_year:
        res_t = sync_theater(args.theater_year, args.theater_out, dry_run=args.dry_run)
        print(json.dumps({"theater": res_t}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
