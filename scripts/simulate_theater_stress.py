"""Standalone Monte Carlo stress simulator for Genshin Imaginarium Theater.

Zero changes to `pojun/` runtime code. Uses `assets/seasons/2026-12.json`
for official boss/element/vigor rules and generates anonymized, parameterized
stress-test roster profiles (never pretends to be a real user account).

Key questions answered:
- Act 3 / 6 / 8 / 10 clear rates under `execution_efficiency` = 0.70 / 0.80 / 0.90
- Planned reserve ("提前留主力 + 留 20-30% 手法冗余") vs naive ("有啥上啥")
- Extreme scenarios: unlucky early draws, all special guests disabled/unowned,
  weak blessings, and premature vigor burn
- Minimum carry reserve sweep for Boss acts (6 / 8 / 10)
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
import random
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SEASON_PATH = ROOT / "assets" / "seasons" / "2026-12.json"


@dataclass(frozen=True)
class SimUnit:
    unit_id: str
    element: str
    role: str  # "carry" | "sub" | "support" | "healer" | "breaker"
    power: float
    is_guest: bool = False
    is_healer: bool = False
    is_breaker: bool = False


@dataclass(frozen=True)
class BossSpec:
    act: int
    name: str
    threshold: float
    resist_elements: tuple[str, ...] = ()
    needs_breaker: bool = False
    needs_healer: bool = False
    prefer_elements: tuple[str, ...] = ()


@dataclass(frozen=True)
class StressProfile:
    name: str
    label_zh: str
    units: list[SimUnit]
    unlucky_draws: bool = False
    blessing_bonus_max: float = 0.28
    guest_count: int = 4
    note: str = ""


@dataclass
class RunResult:
    cleared_through: int
    failed_act: int | None
    carry_drought: bool
    boss_vigor_shortfall_acts: list[int] = field(default_factory=list)


def load_season_bosses(season_path: Path = DEFAULT_SEASON_PATH) -> tuple[dict[str, Any], list[BossSpec]]:
    data = json.loads(season_path.read_text(encoding="utf-8"))
    stage_by_act: dict[int, dict[str, Any]] = {}
    for st in data.get("stages") or []:
        if not st.get("is_boss"):
            continue
        for act in st.get("act_range") or []:
            stage_by_act[int(act)] = st

    # Thresholds calibrated to 4-unit team power (~260-440 raw) before efficiency/blessing.
    base_thresholds = {3: 245.0, 6: 325.0, 8: 350.0, 10: 385.0}
    bosses: list[BossSpec] = []
    for entry in data.get("boss_schedule") or []:
        act = int(entry["act"])
        st = stage_by_act.get(act, {})
        counters = set(st.get("counter_elements") or [])
        tip = str(entry.get("tip") or "")
        resist: tuple[str, ...] = ("Geo",) if "岩抗" in tip else ()
        needs_breaker = ("Geo" in (st.get("shield_elements") or [])) or ("Claymore" in counters) or ("破岩盾" in tip)
        needs_healer = ("Healer" in counters) or ("治疗" in tip) or ("满血" in tip)
        prefer: tuple[str, ...] = tuple(e for e in ("Pyro", "Hydro") if e in counters) if act == 10 else ()
        bosses.append(
            BossSpec(
                act=act,
                name=str(entry.get("name") or st.get("title_zh") or f"Act {act} Boss"),
                threshold=base_thresholds.get(act, 320.0),
                resist_elements=resist,
                needs_breaker=needs_breaker,
                needs_healer=needs_healer,
                prefer_elements=prefer,
            )
        )
    bosses.sort(key=lambda b: b.act)
    return data, bosses


def _build_units(
    *,
    carry_powers: list[tuple[str, float, bool, bool]],
    sub_powers: list[tuple[str, float, bool, bool]],
    support_powers: list[tuple[str, float, bool, bool]],
    guests: list[tuple[str, float, str]],
) -> list[SimUnit]:
    units: list[SimUnit] = []
    for idx, (el, pw, is_h, is_b) in enumerate(carry_powers, 1):
        units.append(SimUnit(f"carry_{idx}_{el}", el, "carry", pw, False, is_h, is_b))
    for idx, (el, pw, is_h, is_b) in enumerate(sub_powers, 1):
        units.append(SimUnit(f"sub_{idx}_{el}", el, "sub", pw, False, is_h, is_b))
    for idx, (el, pw, is_h, is_b) in enumerate(support_powers, 1):
        role = "healer" if is_h else ("breaker" if is_b else "support")
        units.append(SimUnit(f"sup_{idx}_{el}", el, role, pw, False, is_h, is_b))
    for idx, (el, pw, role) in enumerate(guests, 1):
        units.append(SimUnit(f"guest_{idx}_{el}", el, role, pw, True, False, role == "breaker"))
    return units


def build_stress_profiles(season_data: dict[str, Any]) -> dict[str, StressProfile]:
    """Create anonymized parameterized stress-test profiles aligned to season elements."""
    elems = list(season_data.get("elements") or ["Pyro", "Hydro", "Geo"])
    e0, e1, e2 = (elems + ["Pyro", "Hydro", "Geo"])[:3]

    # Balanced baseline: 24 in-element slots (6 carries, 8 subs, 10 supports) + 4 guests = 28
    balanced_units = _build_units(
        carry_powers=[
            (e0, 142.0, False, False),
            (e1, 140.0, False, False),
            (e0, 134.0, False, True),
            (e1, 132.0, False, False),
            (e2, 130.0, False, True),
            (e2, 126.0, False, True),
        ],
        sub_powers=[
            (e0, 104.0, False, False),
            (e1, 102.0, False, False),
            (e2, 100.0, False, True),
            (e0, 96.0, False, True),
            (e1, 95.0, False, False),
            (e2, 92.0, False, True),
            (e0, 90.0, False, False),
            (e1, 88.0, False, False),
        ],
        support_powers=[
            (e1, 86.0, True, False),
            (e2, 84.0, True, True),
            (e0, 82.0, True, False),
            (e1, 80.0, False, False),
            (e2, 78.0, False, True),
            (e0, 76.0, False, False),
            (e1, 74.0, True, False),
            (e2, 72.0, False, True),
            (e0, 70.0, False, False),
            (e1, 68.0, False, False),
        ],
        guests=[
            ("GuestA", 136.0, "carry"),
            ("GuestB", 132.0, "carry"),
            ("GuestC", 112.0, "sub"),
            ("GuestD", 128.0, "carry"),
        ],
    )

    # Low investment fallback: 24 in-element slots (4 carries, 8 subs, 12 supports) + 4 guests (weaker)
    low_units = _build_units(
        carry_powers=[
            (e0, 126.0, False, False),
            (e1, 124.0, False, False),
            (e2, 120.0, False, True),
            (e0, 118.0, False, True),
        ],
        sub_powers=[
            (e0, 94.0, False, False),
            (e1, 92.0, False, False),
            (e2, 90.0, False, True),
            (e0, 86.0, False, False),
            (e1, 85.0, False, False),
            (e2, 84.0, False, True),
            (e0, 80.0, False, False),
            (e1, 78.0, False, False),
        ],
        support_powers=[
            (e1, 76.0, True, False),
            (e2, 74.0, True, True),
            (e0, 72.0, True, False),
            (e1, 70.0, False, False),
            (e2, 68.0, False, True),
            (e0, 66.0, False, False),
            (e1, 64.0, False, False),
            (e2, 62.0, False, True),
            (e0, 60.0, False, False),
            (e1, 58.0, False, False),
            (e2, 56.0, False, False),
            (e0, 55.0, False, False),
        ],
        guests=[
            ("GuestA", 118.0, "carry"),
            ("GuestB", 114.0, "carry"),
            ("GuestC", 98.0, "sub"),
            ("GuestD", 112.0, "sub"),
        ],
    )

    no_guest_units = [u for u in balanced_units if not u.is_guest]

    return {
        "balanced": StressProfile(
            name="balanced",
            label_zh="均衡档 (24+4特邀)",
            units=balanced_units,
            blessing_bonus_max=0.28,
            guest_count=4,
            note="参数化压力档案（非用户真实账号）",
        ),
        "low_fallback": StressProfile(
            name="low_fallback",
            label_zh="低练度兜底档 (24+4)",
            units=low_units,
            blessing_bonus_max=0.24,
            guest_count=4,
            note="模拟练度偏低、主力较少账号",
        ),
        "no_guest": StressProfile(
            name="no_guest",
            label_zh="无特邀档 (全灰态)",
            units=no_guest_units,
            blessing_bonus_max=0.24,
            guest_count=0,
            note="4名特邀全部未拥有/灰态不可用",
        ),
        "unlucky_weak": StressProfile(
            name="unlucky_weak",
            label_zh="极端非酋+弱祝福",
            units=balanced_units,
            unlucky_draws=True,
            blessing_bonus_max=0.06,
            guest_count=4,
            note="前期抽卡偏向低练辅助 + 辉彩祝福偏弱",
        ),
    }


def _normal_threshold(act: int) -> float:
    return {1: 210.0, 2: 222.0, 4: 248.0, 5: 258.0, 7: 274.0, 9: 288.0}.get(act, 250.0)


def _draw_from_deck(
    deck: list[SimUnit],
    k: int,
    rng: random.Random,
    *,
    unlucky_bias: bool,
) -> list[SimUnit]:
    drawn: list[SimUnit] = []
    for _ in range(min(k, len(deck))):
        if unlucky_bias:
            # Weight draws inversely by power so early acts skew toward supports/low-tier units.
            weights = [max(0.15, (160.0 - u.power) / 100.0) for u in deck]
            idx = rng.choices(range(len(deck)), weights=weights, k=1)[0]
        else:
            idx = rng.randrange(len(deck))
        drawn.append(deck.pop(idx))
    return drawn


def _score_squad(
    squad: list[SimUnit],
    *,
    act: int,
    boss: BossSpec | None,
    blessing_mult: float,
    execution_efficiency: float,
    rng: random.Random,
) -> float:
    raw = 0.0
    for u in squad:
        p = u.power
        if boss is not None and u.element in boss.resist_elements:
            p *= 0.72
        if boss is not None and boss.prefer_elements and u.element in boss.prefer_elements:
            p *= 1.07
        raw += p

    # Role synergy / mechanic penalties on Boss acts
    mech_mult = 1.0
    if boss is not None:
        if boss.needs_breaker and not any(u.is_breaker for u in squad):
            mech_mult *= 0.76
        if boss.needs_healer and not any(u.is_healer for u in squad):
            mech_mult *= 0.78
    else:
        # Mild reaction bonus on normal acts if diverse elements are present
        if len({u.element for u in squad}) >= 2:
            mech_mult *= 1.04

    noise = max(0.84, min(1.14, rng.gauss(1.0, 0.055)))
    return raw * mech_mult * blessing_mult * execution_efficiency * noise


def _pick_squad(
    available: list[SimUnit],
    *,
    act: int,
    boss: BossSpec | None,
    strategy: str,
    vigor: dict[str, int],
    min_carry_reserve: int,
) -> list[SimUnit]:
    if len(available) < 4:
        return []

    if strategy == "naive":
        # Play strongest 4 every act (burns carries early on easy acts!)
        return sorted(available, key=lambda u: u.power, reverse=True)[:4]

    # strategy == "planned_reserve"
    carries = sorted([u for u in available if u.role == "carry"], key=lambda u: u.power, reverse=True)
    non_carries = sorted([u for u in available if u.role != "carry"], key=lambda u: u.power)

    if boss is None or boss.act == 3:
        # Save carries & required counters for Act 6/8/10 Bosses.
        # Reserve up to `min_carry_reserve` carries with remaining vigor > 0.
        safe_pool = list(non_carries)
        if boss is not None and boss.act == 3:
            # Prefer avoiding Geo resists on Act 3
            safe_pool.sort(key=lambda u: (u.element in boss.resist_elements, u.power))
        else:
            # Prefer spending units with vigor==2 gently? Actually burn lowest-power supports first.
            safe_pool.sort(key=lambda u: (u.is_healer and act < 8, u.power))
        chosen: list[SimUnit] = []
        # If safe_pool doesn't have enough power or count, pull lowest-power carries beyond reserve.
        reserve_ids = {u.unit_id for u in carries[:min_carry_reserve]}
        # Also protect 1 healer for Act 8 until Act 8 arrives.
        protected_healers = [u for u in safe_pool if u.is_healer] if act < 8 else []
        healer_guard = {protected_healers[-1].unit_id} if protected_healers else set()

        for u in safe_pool:
            if len(chosen) >= 4:
                break
            if u.unit_id in healer_guard:
                continue
            chosen.append(u)
        if len(chosen) < 4:
            for u in reversed(carries):
                if len(chosen) >= 4:
                    break
                if u.unit_id not in reserve_ids and u not in chosen:
                    chosen.append(u)
        if len(chosen) < 4:
            for u in sorted(available, key=lambda x: x.power):
                if len(chosen) >= 4:
                    break
                if u not in chosen:
                    chosen.append(u)
        return chosen[:4]

    # High-pressure Boss act (6 / 8 / 10): bring counters + strongest carries!
    chosen = []
    used_ids: set[str] = set()

    def _add(u: SimUnit) -> None:
        if u.unit_id not in used_ids and len(chosen) < 4:
            chosen.append(u)
            used_ids.add(u.unit_id)

    if boss.needs_healer:
        healers = sorted([u for u in available if u.is_healer], key=lambda u: u.power, reverse=True)
        if healers:
            _add(healers[0])
    if boss.needs_breaker:
        breakers = sorted(
            [u for u in available if u.is_breaker and u.unit_id not in used_ids],
            key=lambda u: u.power,
            reverse=True,
        )
        if breakers:
            _add(breakers[0])

    # Sort remaining by boss preference + power
    def _boss_score(u: SimUnit) -> float:
        s = u.power
        if u.element in boss.resist_elements:
            s *= 0.72
        if boss.prefer_elements and u.element in boss.prefer_elements:
            s *= 1.10
        if boss.act < 10 and vigor.get(u.unit_id, 0) == 1 and u.role == "carry":
            # Slight nudge to save 1-vigor carries if another 2-vigor carry is available
            s -= 6.0
        return s

    for u in sorted(available, key=_boss_score, reverse=True):
        _add(u)
        if len(chosen) >= 4:
            break
    return chosen[:4]


def simulate_single_run(
    profile: StressProfile,
    bosses: list[BossSpec],
    *,
    strategy: str,
    execution_efficiency: float,
    rng: random.Random,
    min_carry_reserve: int = 2,
) -> RunResult:
    boss_map = {b.act: b for b in bosses}
    deck = list(profile.units)
    rng.shuffle(deck)

    # Opening cast: 6 units available at Act 1
    hand = _draw_from_deck(deck, 6, rng, unlucky_bias=profile.unlucky_draws)
    vigor: dict[str, int] = {u.unit_id: 2 for u in profile.units}

    cleared_through = 0
    boss_shortfall: list[int] = []
    carry_drought = False

    for act in range(1, 11):
        # Companion draws between acts (2 units drawn before acts 2..9; ~24+ available by Act 10)
        if act > 1 and deck:
            draw_n = 3 if (not profile.unlucky_draws and act in (2, 4, 6)) else 2
            hand.extend(
                _draw_from_deck(
                    deck,
                    draw_n,
                    rng,
                    unlucky_bias=(profile.unlucky_draws and act <= 6),
                )
            )

        available = [u for u in hand if vigor.get(u.unit_id, 0) > 0]
        boss = boss_map.get(act)

        if boss is not None and boss.act in (6, 8, 10):
            if not any(u.role == "carry" for u in available):
                carry_drought = True
                boss_shortfall.append(act)

        squad = _pick_squad(
            available,
            act=act,
            boss=boss,
            strategy=strategy,
            vigor=vigor,
            min_carry_reserve=min_carry_reserve,
        )
        if len(squad) < 4:
            return RunResult(
                cleared_through=cleared_through,
                failed_act=act,
                carry_drought=True,
                boss_vigor_shortfall_acts=boss_shortfall,
            )

        # Blessing ramps gradually across acts; unlucky_weak caps low
        ramp = min(1.0, (act - 1) / 8.0)
        blessing_mult = 1.0 + profile.blessing_bonus_max * ramp
        if profile.unlucky_draws:
            blessing_mult *= rng.uniform(0.95, 1.02)

        power = _score_squad(
            squad,
            act=act,
            boss=boss,
            blessing_mult=blessing_mult,
            execution_efficiency=execution_efficiency,
            rng=rng,
        )
        threshold = boss.threshold if boss is not None else _normal_threshold(act)
        if power < threshold:
            return RunResult(
                cleared_through=cleared_through,
                failed_act=act,
                carry_drought=carry_drought,
                boss_vigor_shortfall_acts=boss_shortfall,
            )

        for u in squad:
            vigor[u.unit_id] = max(0, vigor[u.unit_id] - 1)
        cleared_through = act

    return RunResult(
        cleared_through=cleared_through,
        failed_act=None,
        carry_drought=carry_drought,
        boss_vigor_shortfall_acts=boss_shortfall,
    )


def run_batch(
    profile: StressProfile,
    bosses: list[BossSpec],
    *,
    strategy: str,
    execution_efficiency: float,
    runs: int = 500,
    seed: int = 202612,
    min_carry_reserve: int = 2,
) -> dict[str, Any]:
    rng = random.Random(seed)
    results = [
        simulate_single_run(
            profile,
            bosses,
            strategy=strategy,
            execution_efficiency=execution_efficiency,
            rng=rng,
            min_carry_reserve=min_carry_reserve,
        )
        for _ in range(runs)
    ]
    n = float(len(results))
    fail_counts = Counter(r.failed_act for r in results if r.failed_act is not None)
    most_common_wipe = fail_counts.most_common(1)[0][0] if fail_counts else None
    return {
        "profile": profile.name,
        "label_zh": profile.label_zh,
        "strategy": strategy,
        "efficiency": execution_efficiency,
        "runs": runs,
        "min_carry_reserve": min_carry_reserve,
        "act3_rate": sum(r.cleared_through >= 3 for r in results) / n * 100.0,
        "act6_rate": sum(r.cleared_through >= 6 for r in results) / n * 100.0,
        "act8_rate": sum(r.cleared_through >= 8 for r in results) / n * 100.0,
        "act10_rate": sum(r.cleared_through >= 10 for r in results) / n * 100.0,
        "carry_drought_rate": sum(r.carry_drought for r in results) / n * 100.0,
        "most_common_wipe_act": most_common_wipe,
        "wipe_counts": dict(sorted(fail_counts.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Imaginarium Theater Monte Carlo stress simulator")
    parser.add_argument("--runs", type=int, default=1000, help="Runs per scenario cell (>=500 recommended)")
    parser.add_argument("--seed", type=int, default=202612, help="Deterministic RNG seed")
    parser.add_argument("--season", type=Path, default=DEFAULT_SEASON_PATH, help="Path to season JSON")
    args = parser.parse_args(argv)

    season_data, bosses = load_season_bosses(args.season)
    profiles = build_stress_profiles(season_data)

    print(f"Season: {season_data.get('display_name')} | Runs/cell={args.runs} | Seed={args.seed}")
    print("Bosses:", " / ".join(f"Act{b.act}({b.name}, thr={b.threshold:.0f})" for b in bosses))
    print()
    print("| 档案 | 策略 | 手法冗余系数 | Act3% | Act6% | Act8% | Act10% | 主力断档% | 最常见翻车幕 |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|")

    for pname in ("balanced", "low_fallback", "no_guest", "unlucky_weak"):
        prof = profiles[pname]
        for eff in (0.70, 0.80, 0.90):
            for strat in ("naive", "planned_reserve"):
                st = run_batch(
                    prof,
                    bosses,
                    strategy=strat,
                    execution_efficiency=eff,
                    runs=args.runs,
                    seed=args.seed,
                    min_carry_reserve=2,
                )
                s_lbl = "提前留主力" if strat == "planned_reserve" else "无规划"
                wipe = f"Act {st['most_common_wipe_act']}" if st["most_common_wipe_act"] else "-"
                print(
                    f"| {prof.label_zh} | {s_lbl} | {eff:.2f} | "
                    f"{st['act3_rate']:.1f}% | {st['act6_rate']:.1f}% | "
                    f"{st['act8_rate']:.1f}% | {st['act10_rate']:.1f}% | "
                    f"{st['carry_drought_rate']:.1f}% | {wipe} |"
                )

    print()
    print("=== 最小主力预留量扫描 (planned_reserve, eff=0.70 / 0.80) ===")
    print("| 档案 | 系数 | 预留主力数 | Act10% | 主力断档% |")
    print("|---|---:|---:|---:|---:|")
    for pname in ("balanced", "low_fallback"):
        prof = profiles[pname]
        for eff in (0.70, 0.80):
            for rsv in (0, 1, 2, 3, 4):
                st = run_batch(
                    prof,
                    bosses,
                    strategy="planned_reserve",
                    execution_efficiency=eff,
                    runs=args.runs,
                    seed=args.seed,
                    min_carry_reserve=rsv,
                )
                print(
                    f"| {prof.label_zh} | {eff:.2f} | {rsv} | "
                    f"{st['act10_rate']:.1f}% | {st['carry_drought_rate']:.1f}% |"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
