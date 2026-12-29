"""BetterGI-compatible combat_avatar.json catalog loader + built-in meta seed."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class CombatAvatarSpec:
    id: str
    name: str
    name_en: str
    element: str
    skill_cd: float
    burst_cd: float
    skill_hold_cd: float | None = None
    weapon: str = ""
    aliases: tuple[str, ...] = ()

    @classmethod
    def from_bettergi_dict(cls, raw: dict) -> "CombatAvatarSpec":
        hold = raw.get("skillHoldCD")
        return cls(
            id=str(raw.get("id", "")),
            name=str(raw.get("name", "")),
            name_en=str(raw.get("nameEn", "")),
            element=str(raw.get("elementalType") or ""),
            skill_cd=float(raw.get("skillCD", 0.0)),
            burst_cd=float(raw.get("burstCD", 0.0)),
            skill_hold_cd=float(hold) if hold is not None else None,
            weapon=str(raw.get("weapon", "")),
            aliases=tuple(str(a) for a in raw.get("alias", [])),
        )


BUILTIN_META_SEED: tuple[dict, ...] = (
    {"id": "10000089", "name": "芙宁娜", "nameEn": "Furina", "elementalType": "Hydro", "skillCD": 20, "burstCD": 15, "weapon": "1", "alias": ["芙宁娜", "Furina", "水神", "芙芙"]},
    {"id": "10000087", "name": "那维莱特", "nameEn": "Neuvillette", "elementalType": "Hydro", "skillCD": 12, "burstCD": 18, "weapon": "10", "alias": ["那维莱特", "Neuvillette", "水龙", "龙王"]},
    {"id": "10000096", "name": "阿蕾奇诺", "nameEn": "Arlecchino", "elementalType": "Pyro", "skillCD": 30, "burstCD": 15, "weapon": "13", "alias": ["阿蕾奇诺", "Arlecchino", "仆人"]},
    {"id": "10000106", "name": "玛薇卡", "nameEn": "Mavuika", "elementalType": "Pyro", "skillCD": 15, "burstCD": 18, "weapon": "11", "alias": ["玛薇卡", "Mavuika", "火神"]},
    {"id": "10000103", "name": "希诺宁", "nameEn": "Xilonen", "elementalType": "Geo", "skillCD": 7, "burstCD": 15, "weapon": "1", "alias": ["希诺宁", "Xilonen", "岩猫"]},
    {"id": "10000047", "name": "枫原万叶", "nameEn": "Kazuha", "elementalType": "Anemo", "skillCD": 6, "skillHoldCD": 9, "burstCD": 15, "weapon": "1", "alias": ["枫原万叶", "Kazuha", "万叶"]},
    {"id": "10000032", "name": "班尼特", "nameEn": "Bennett", "elementalType": "Pyro", "skillCD": 5, "burstCD": 15, "weapon": "1", "alias": ["班尼特", "Bennett", "点赞"]},
    {"id": "10000023", "name": "香菱", "nameEn": "Xiangling", "elementalType": "Pyro", "skillCD": 12, "burstCD": 20, "weapon": "13", "alias": ["香菱", "Xiangling", "锅巴"]},
    {"id": "10000025", "name": "行秋", "nameEn": "Xingqiu", "elementalType": "Hydro", "skillCD": 21, "burstCD": 20, "weapon": "1", "alias": ["行秋", "Xingqiu"]},
    {"id": "10000060", "name": "夜兰", "nameEn": "Yelan", "elementalType": "Hydro", "skillCD": 10, "skillHoldCD": 10, "burstCD": 18, "weapon": "12", "alias": ["夜兰", "Yelan"]},
    {"id": "10000073", "name": "纳西妲", "nameEn": "Nahida", "elementalType": "Dendro", "skillCD": 5, "skillHoldCD": 6, "burstCD": 13.5, "weapon": "10", "alias": ["纳西妲", "Nahida", "草神"]},
    {"id": "10000052", "name": "雷电将军", "nameEn": "Shougun", "elementalType": "Electro", "skillCD": 10, "burstCD": 18, "weapon": "13", "alias": ["雷电将军", "Raiden", "Shougun", "雷神"]},
    {"id": "10000030", "name": "钟离", "nameEn": "Zhongli", "elementalType": "Geo", "skillCD": 4, "skillHoldCD": 12, "burstCD": 12, "weapon": "13", "alias": ["钟离", "Zhongli"]},
    {"id": "10000107", "name": "茜特菈莉", "nameEn": "Citlali", "elementalType": "Cryo", "skillCD": 16, "burstCD": 15, "weapon": "10", "alias": ["茜特菈莉", "Citlali", "奶奶"]},
    {"id": "10000031", "name": "菲谢尔", "nameEn": "Fischl", "elementalType": "Electro", "skillCD": 25, "burstCD": 15, "weapon": "12", "alias": ["菲谢尔", "Fischl", "皇女"]},
    {"id": "10000114", "name": "丝柯克", "nameEn": "SkirkNew", "elementalType": "Cryo", "skillCD": 8, "burstCD": 15, "weapon": "1", "alias": ["丝柯克", "Skirk", "SkirkNew"]},
    {"id": "10000046", "name": "胡桃", "nameEn": "Hutao", "elementalType": "Pyro", "skillCD": 16, "burstCD": 15, "weapon": "13", "alias": ["胡桃", "Hutao", "Hu Tao"]},
    {"id": "10000082", "name": "白术", "nameEn": "Baizhuer", "elementalType": "Dendro", "skillCD": 10, "burstCD": 20, "weapon": "10", "alias": ["白术", "Baizhu", "Baizhuer"]},
)


class AvatarCatalog:
    def __init__(self, specs: Iterable[CombatAvatarSpec] = ()) -> None:
        self._by_key: dict[str, CombatAvatarSpec] = {}
        self.specs: list[CombatAvatarSpec] = []
        for spec in specs:
            self.add(spec)

    def add(self, spec: CombatAvatarSpec) -> None:
        self.specs.append(spec)
        for k in (spec.id, spec.name, spec.name_en, *spec.aliases):
            norm = k.strip().lower()
            if norm:
                self._by_key[norm] = spec

    def resolve(self, query: str) -> CombatAvatarSpec | None:
        return self._by_key.get(query.strip().lower())

    @classmethod
    def load_default(cls, json_path: str | Path | None = None) -> "AvatarCatalog":
        if json_path is not None:
            p = Path(json_path)
            if p.exists():
                raw_list = json.loads(p.read_text(encoding="utf-8"))
                return cls(CombatAvatarSpec.from_bettergi_dict(item) for item in raw_list)
        return cls(CombatAvatarSpec.from_bettergi_dict(item) for item in BUILTIN_META_SEED)
