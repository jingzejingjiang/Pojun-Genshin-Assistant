"""Dual-brain state store & GOOD/Enka roster importer for Pojun.

Separates:
- Fast cerebellum (`fast_vision.py` + `rotation.py`): <0.5 ms/frame combat HUD & teleprompter.
- Slow brain (`brain_state.py` + optional `ds4.1f` / VLM gateway): tracks full roster,
  constellations, weapons, artifacts (GOOD JSON or Enka showcase), current act, vigor,
  flowers, blessings, and boss plan for clearing Visionary/Lunar highest acts (6 -> 10/12).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any


@dataclass
class ArtifactSummary:
    set_key: str
    slot_key: str
    main_stat: str
    rarity: int = 5
    level: int = 20
    substats: dict[str, float] = field(default_factory=dict)


@dataclass
class CharacterProfile:
    key: str
    name: str
    element: str = ""
    role: str = "sub_dps"  # "carry" | "sub_dps" | "support" | "healer"
    level: int = 90
    constellation: int = 0
    weapon: str = ""
    crit_rate: float = 0.0
    crit_dmg: float = 0.0
    energy_recharge: float = 100.0
    vigor: int = 2
    power_tier: int = 2  # 1..3 derived from level/constellation/ER/CR
    artifacts: list[ArtifactSummary] = field(default_factory=list)


@dataclass
class TheaterBrainState:
    uid_label: str = ""
    season_id: str = "global-2026-12"
    mode: str = "visionary"  # "normal" | "hard" | "visionary" | "lunar"
    current_act: int = 1
    max_act: int = 10
    flowers: int = 100
    active_blessings: list[str] = field(default_factory=list)
    completed_acts: list[int] = field(default_factory=list)
    roster: dict[str, CharacterProfile] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "TheaterBrainState":
        raw = json.loads(path.read_text(encoding="utf-8"))
        roster: dict[str, CharacterProfile] = {}
        for k, v in raw.get("roster", {}).items():
            arts = [ArtifactSummary(**a) for a in v.get("artifacts", [])]
            item = dict(v)
            item["artifacts"] = arts
            roster[k] = CharacterProfile(**item)
        return cls(
            uid_label=str(raw.get("uid_label", "")),
            season_id=str(raw.get("season_id", "global-2026-12")),
            mode=str(raw.get("mode", "visionary")),
            current_act=int(raw.get("current_act", 1)),
            max_act=int(raw.get("max_act", 10)),
            flowers=int(raw.get("flowers", 100)),
            active_blessings=list(raw.get("active_blessings", [])),
            completed_acts=list(raw.get("completed_acts", [])),
            roster=roster,
            notes=list(raw.get("notes", [])),
        )


def import_good_json(path: Path, state: TheaterBrainState | None = None) -> TheaterBrainState:
    """Import character/weapon/artifact stats exported in community GOOD format.

    Compatible with Yas, Inventory Kamera, Amenoma, and Artiscan exports.
    """
    target = state or TheaterBrainState()
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("format") != "GOOD":
        raise ValueError("Expected GOOD JSON format (format == 'GOOD')")

    weapons_by_loc: dict[str, str] = {}
    for w in data.get("weapons", []):
        loc = w.get("location")
        if loc:
            weapons_by_loc[str(loc)] = f"{w.get('key', '')} Lv{w.get('level', 1)} R{w.get('refinement', 1)}"

    arts_by_loc: dict[str, list[ArtifactSummary]] = {}
    for a in data.get("artifacts", []):
        loc = a.get("location")
        if not loc:
            continue
        subs = {str(s.get("key", "")): float(s.get("value", 0.0)) for s in a.get("substats", [])}
        arts_by_loc.setdefault(str(loc), []).append(
            ArtifactSummary(
                set_key=str(a.get("setKey", "")),
                slot_key=str(a.get("slotKey", "")),
                main_stat=str(a.get("mainStatKey", "")),
                rarity=int(a.get("rarity", 5)),
                level=int(a.get("level", 20)),
                substats=subs,
            )
        )

    for c in data.get("characters", []):
        key = str(c.get("key", "")).strip()
        if not key:
            continue
        lvl = int(c.get("level", 1))
        cons = int(c.get("constellation", 0))
        arts = arts_by_loc.get(key, [])
        # Simple build tier estimate: level 80+/90 + full +20 artifacts + constellations
        full_arts = sum(1 for a in arts if a.level >= 16)
        tier = 3 if (lvl >= 85 and full_arts >= 4) else (2 if lvl >= 70 else 1)
        target.roster[key] = CharacterProfile(
            key=key,
            name=key,
            level=lvl,
            constellation=cons,
            weapon=weapons_by_loc.get(key, ""),
            vigor=2,
            power_tier=tier,
            artifacts=arts,
        )
    return target
