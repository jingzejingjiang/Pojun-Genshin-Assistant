"""Pure, local team planning. Keep screened, trial and owned pools distinct."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from .avatar_catalog import AvatarCatalog


def suggest_event(events, progress, pool):
    """Prefer a recruit when short of independent casts. Never guess a price."""
    flowers = events.get("flowers")
    costs = events.get("costs") or []
    options = events["options"]
    ranks = []
    for idx, label in enumerate(options):
        price = costs[idx] if idx < len(costs) else None
        if isinstance(price, int) and price < 0 and flowers is not None and -price > flowers:
            continue
        if "伙伴" in label:
            ranks.append((idx, price))
    energy = progress.vigor_map if progress else {}
    available = [n for n in pool if energy.get(n, 2) > 0]
    need = (len(available) < 8 or sum(energy.get(n, 2) for n in available) < 12)
    if ranks and need:
        idx, price = max(ranks, key=lambda pair: pair[1] if pair[1] is not None else -10000)
        label = options[idx]
        after = f" · 余 {flowers+price} 花" if flowers is not None and price is not None else ""
        return idx, f"选第 {idx+1} 张 · {label}{after}", "每场需四人，先补充可出战伙伴"
    fights = [i for i, label in enumerate(options) if "战斗" in label and "普通" in label]
    if fights and len(fights) == len(options) and len(set(options)) == 1:
        return None, "均为普通战斗 · 查看敌人后再选", "敌人图标不同，单凭标题无法判断克制"
    return None


@lru_cache(maxsize=1)
def _catalog():
    return AvatarCatalog.load_default(Path(__file__).resolve().parents[3] / "assets/combat_avatar.json")


def plan_team(season, ctx, roster, vigor, normalize, *, setup, active, standby, disabled):
    catalog = _catalog()

    def name(k):
        text = normalize(str(k).strip())
        spec = catalog.resolve(text)
        return spec.name if spec else text

    def distinct(items):
        return list(dict.fromkeys(n for n in map(name, items) if n and n not in {"Unknown", "未知角色", "未知"}))

    blocked = set(distinct(disabled))
    own = {name(c.key): c for c in roster if "trial_opening" not in c.tags}
    energy = {}
    for key, value in vigor.items():
        n = name(key)
        energy[n] = min(energy.get(n, int(value)), int(value))
    trials = distinct(ctx.get("trial_opening_characters") or ctx.get("trial_characters")
                      or season.opening_characters)
    elements = set(season.elements or ctx.get("season_elements") or ())
    guests = set(distinct(season.special_guests)) | set(distinct(ctx.get("visible_special_guests", [])))
    minimum = int(season.mode_rules.get("min_level", 0))
    active = distinct(active)
    standby = distinct(standby)
    visible = distinct(ctx.get("visible_screen_ocr_characters", []))
    selected = set(distinct(ctx.get("selected_standby", [])))
    levels = {name(n): int(lv) for n, lv in (ctx.get("visible_levels") or {}).items()
              if str(lv).isdigit() and 1 <= int(lv) <= 100}
    waiting = setup and ctx.get("scene_gate_state") == "team_setup"
    fallback = setup and not active and ctx.get("scene_gate_state") != "run_confirm_modal"
    # A partial on-screen pool is an upper bound. Never pad it with unrelated
    # owned characters or a second, static list.
    source = trials if fallback else active
    excluded = set(standby) | selected

    def element(n):
        spec = catalog.resolve(n)
        return (spec.element if spec else "") or getattr(own.get(n), "element", "")

    def usable(n, opening=False):
        c = own.get(n)
        if n in blocked or energy.get(n, c.vigor if c else 2) <= 0:
            return False
        if opening and n in trials:
            return True  # A low-level owned copy may be replaced by the trial.
        if levels.get(n, c.level if c else minimum) < minimum:
            return False
        return not elements or element(n) in elements or n in guests or (n in active and not element(n))

    def strength(n):
        c = own.get(n)
        level = levels.get(n, c.level if c else 0)
        if level < minimum:
            return (0, 0, 0)
        return (c.power_score if c else 0, level, c.constellation if c else 0)

    def carry(n):
        return bool(getattr(own.get(n), "is_carry", False))

    candidates = [n for n in source if n not in excluded and usable(n, opening=True)]
    reserves = [n for n in distinct([*standby, *visible])
                if n not in source and n not in trials and n not in selected and usable(n)]
    reserves.sort(key=lambda n: (n in guests, strength(n)), reverse=True)
    note = "按本期试用名单预排，进入确认页后核对开幕角色" if fallback else "仅从当前已识别的可用角色中选择"
    details = [note]
    if not own:
        details.append("尚未导入账号练度，试用角色不计为自有角色")
    if reserves:
        details.append("待命候选（请核对可选状态）：" + "、".join(reserves[:6]))
    if selected:
        details.append(f"已识别 {len(selected)} 名已选待命角色，跳过重复推荐")
    standby_tip = ""
    if waiting and (visible or standby or selected):
        def label(n):
            return f"{n} Lv.{levels[n]}" if n in levels else n
        standby_tip = ("待命优先 · " + "、".join(map(label, reserves[:2])) if reserves
                       else "本页暂无已确认的新候选 · 向下滚动查看")
    if blocked:
        details.append("已排除灰态：" + "、".join(sorted(blocked)))
    if len(candidates) < 4:
        title = "开幕" if setup else "可出战"
        return [], [], standby_tip or f"{title}仅确认 {len(candidates)} 人 · 请显示完整角色栏", details

    # Prefer a single strong damage dealer, then useful roles, complementary
    # elements and available vigor. Keep surplus damage dealers for later.
    # Prefer unused slots to prevent a later act having energy but only
    # three distinct characters. Equal scores use the season order, not UI order.
    def remaining(n):
        return energy.get(n, getattr(own.get(n), "vigor", 2))

    def order(n):
        return -trials.index(n) if n in trials else -len(trials)

    first = max(candidates, key=lambda n: (remaining(n), carry(n), strength(n), order(n)))
    team = [first]
    pool = [n for n in candidates if n != first]
    while len(team) < 4:
        covered = {element(n) for n in team}
        def score(n):
            tags = set(getattr(own.get(n), "tags", ()))
            sustain = bool(tags & {"healer", "shield", "healer_team"})
            return (remaining(n), not carry(n), sustain, bool(element(n) and element(n) not in covered),
                    strength(n), order(n))
        pick = max(pool, key=score)
        pool.remove(pick)
        team.append(pick)
    keep = sorted(pool, key=strength, reverse=True)[:2]
    details.append("先上 " + "、".join(team) + "，兼顾元素覆盖和剩余耐力")
    left = {n: remaining(n) - int(n in team) for n in candidates}
    # Preview successive four-person casts without committing any game state.
    for offset in (1, 2):
        available = [n for n in left if left[n] > 0]
        if len(available) < 4:
            details.append(f"再打第 {offset+1} 场前需补 {4-len(available)} 人，优先招募伙伴")
            break
        future = sorted(available, key=lambda n: (left[n], not carry(n), strength(n), order(n)), reverse=True)[:4]
        details.append(f"预排第 {offset+1} 场 · " + "、".join(future))
        for n in future:
            left[n] -= 1
    if keep:
        details.append("暂留 " + "、".join(keep) + "，后续按关卡需求再用")
    title = "试用预案" if fallback else ("开幕建议" if setup else "出战建议")
    summary = standby_tip or title + " · " + "、".join(team)
    return team, keep, summary, details
