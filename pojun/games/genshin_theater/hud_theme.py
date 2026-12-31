"""Genshin Impact Imaginarium Theater Theme B (genshin_gold) & HudViewModel builder.

Owns all Genshin-specific overlay palette tokens, element badge colors, icon
paths, and copy ("先上 4", "留 2", "开幕推荐", "选卡推荐", "剧诗待命", "立即识别")
so the generic layered renderer and core.hud_model remain game-agnostic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ...core.hud_model import (
    BadgeStyle,
    HudSlotGroup,
    HudSlotItem,
    HudStepItem,
    HudViewModel,
    ThemeProfile,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
GENSHIN_ICONS_DIR = REPO_ROOT / "models" / "avatar" / "icons"
GENSHIN_ICON_TO_ZH_PATH = REPO_ROOT / "models" / "avatar" / "icon_to_zh.json"
GENSHIN_GOLD_THEME_ID = "genshin_gold"

ELEMENT_BADGE_COLORS: dict[str, BadgeStyle] = {
    # element_key -> (fill_rgba, text_rgba)
    "pyro": ((196, 76, 48, 245), (255, 248, 238, 255)),
    "火": ((196, 76, 48, 245), (255, 248, 238, 255)),
    "hydro": ((48, 128, 206, 245), (242, 250, 255, 255)),
    "水": ((48, 128, 206, 245), (242, 250, 255, 255)),
    "electro": ((132, 82, 198, 245), (248, 242, 255, 255)),
    "雷": ((132, 82, 198, 245), (248, 242, 255, 255)),
    "cryo": ((74, 166, 192, 245), (242, 252, 255, 255)),
    "冰": ((74, 166, 192, 245), (242, 252, 255, 255)),
    "anemo": ((62, 170, 146, 245), (240, 255, 250, 255)),
    "风": ((62, 170, 146, 245), (240, 255, 250, 255)),
    "geo": ((188, 146, 62, 245), (255, 250, 234, 255)),
    "岩": ((188, 146, 62, 245), (255, 250, 234, 255)),
    "dendro": ((96, 166, 64, 245), (244, 255, 236, 255)),
    "草": ((96, 166, 64, 245), (244, 255, 236, 255)),
}

DEFAULT_BADGE_STYLE: BadgeStyle = (
    (36, 30, 24, 245),
    (246, 218, 148, 255),
)

GENSHIN_GOLD_THEME = ThemeProfile(
    theme_id=GENSHIN_GOLD_THEME_ID,
    bg=(14, 18, 32, 235),            # #0E1220 @ ~92% opacity
    bg_inner=(20, 26, 44, 210),
    accent=(216, 184, 120, 245),      # #D8B878 champagne gold
    accent_dim=(216, 184, 120, 120),
    accent_bright=(255, 224, 140, 255),
    accent_glow=(255, 214, 112, 175),
    btn_top=(226, 198, 138, 255),
    btn_bot=(194, 158, 92, 255),
    btn_text=(20, 22, 32, 255),
    btn_outline=(255, 236, 190, 220),
    secondary=(148, 160, 180, 170),
    secondary_bg=(28, 34, 52, 215),
    text=(242, 239, 232, 255),
    text_muted=(168, 178, 198, 240),
    info_dot=(96, 205, 255, 255),
    ok_dot=(98, 214, 152, 255),
    ribbon_bg=(42, 36, 28, 235),
    pill_bg=(46, 30, 22, 240),
    pill_border=(224, 178, 96, 235),
    pill_text=(255, 228, 170, 255),
    header_divider=(216, 184, 120, 75),
    group_divider=(216, 184, 120, 60),
    badge_border_default=(216, 184, 120, 170),
    default_badge_style=DEFAULT_BADGE_STYLE,
    badge_colors=dict(ELEMENT_BADGE_COLORS),
    corner_radius=16,
    padding=10,
    button_radius=8,
    show_corner_ornaments=True,
    double_border=True,
    font_scale=1.0,
    action_button_labels={"立即识别": "立即识别 · 发图"},
)


POJUN_THEME = ThemeProfile(
    theme_id="pojun_graphite",
    bg=(28, 32, 31, 244),
    bg_inner=(47, 54, 52, 235),
    accent=(150, 223, 195, 244),
    accent_dim=(144, 165, 157, 110),
    accent_bright=(150, 223, 195, 255),
    accent_glow=(150, 223, 195, 100),
    btn_top=(150, 223, 195, 255),
    btn_bot=(150, 223, 195, 255),
    btn_text=(19, 34, 28, 255),
    btn_outline=(150, 223, 195, 220),
    secondary=(180, 192, 186, 190),
    secondary_bg=(45, 51, 50, 235),
    text=(242, 245, 243, 255),
    text_muted=(179, 191, 186, 250),
    info_dot=(186, 202, 194, 255),
    ok_dot=(150, 223, 195, 255),
    ribbon_bg=(42, 52, 48, 245),
    pill_bg=(44, 51, 49, 236),
    pill_border=(97, 122, 113, 220),
    pill_text=(223, 235, 229, 255),
    header_divider=(164, 192, 180, 65),
    group_divider=(164, 192, 180, 50),
    badge_border_default=(150, 223, 195, 170),
    default_badge_style=DEFAULT_BADGE_STYLE,
    badge_colors=dict(ELEMENT_BADGE_COLORS),
    corner_radius=16,
    padding=10,
    button_radius=8,
    show_corner_ornaments=False,
    double_border=False,
    font_scale=1.0,
    action_button_labels={"立即识别": "立即识别 · 发图"},
)


def load_genshin_icon_map(
    icons_dir: Path | None = None,
    icon_to_zh_path: Path | None = None,
) -> dict[str, Path]:
    """Load character icon mapping from local Genshin avatar assets."""
    d = icons_dir or GENSHIN_ICONS_DIR
    zh_path = icon_to_zh_path or GENSHIN_ICON_TO_ZH_PATH
    mapping: dict[str, Path] = {}
    for p in d.glob("UI_AvatarIcon_*.png"):
        if p.stem.startswith("UI_AvatarIcon_Side_"):
            continue
        en_key = p.stem.replace("UI_AvatarIcon_", "")
        mapping[en_key.lower()] = p
    if zh_path.exists():
        try:
            raw = json.loads(zh_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for fname, zh in raw.items():
                    fp = d / fname
                    if not fp.exists():
                        fp = d / f"{fname}.png"
                    if fp.exists() and zh and not fp.stem.startswith("UI_AvatarIcon_Side_"):
                        mapping[str(zh).strip()] = fp
        except Exception:
            pass
    if d == GENSHIN_ICONS_DIR:
        # Recognition needs side icons. Display must never fall back to them.
        # Keep supplementary front portraits outside the recognition gallery.
        try:
            catalog = json.loads((REPO_ROOT / "assets" / "combat_avatar.json").read_text("utf8"))
            for row in catalog:
                key = row["nameEn"]
                path = mapping.get(key.lower()) or d.parent / "hud_faces" / f"UI_AvatarIcon_{key}.png"
                if path.is_file():
                    mapping[row["name"]] = path
                    mapping[key.lower()] = path
                    for alias in row.get("alias", ()):
                        mapping.setdefault(alias, path)
        except (OSError, KeyError, ValueError, TypeError):
            pass
        folder = d.parents[1] / "monsters"
        try:
            for key, names in json.loads((folder / "index.json").read_text("utf8")).items():
                path = folder / (key + ".png")
                for name in names if isinstance(names, list) else [names]:
                    if path.is_file():
                        mapping.setdefault(name, path)
        except (OSError, ValueError):
            pass
    return mapping


def split_theater_slots(squad_line: str) -> tuple[list[str], list[str]]:
    """Extract (start_4, hold_2) strictly from dynamic squad_line text."""
    raw = [
        x.strip()
        for x in (squad_line or "").replace("，", "、").replace(",", "、").split("、")
        if x.strip()
    ]
    return raw[:4], raw[4:6]


def uses_online_planning(state: Any) -> bool:
    return getattr(state, "source_tag", "") in ("在线规划", "在线视觉")


def resolve_theater_ribbon_title(state: Any) -> str:
    """Derive Genshin Imaginarium Theater ribbon title from an overlay state."""
    if getattr(state, "in_combat", False):
        return "战斗中"
    lbl = (getattr(state, "stage_label", "") or getattr(state, "brain_label", "") or "").strip()
    if uses_online_planning(state):
        if lbl == "在线识图" and "截图" in str(getattr(state, "summary_line", "")):
            return "截图识别"
        return "在线规划" if lbl in ("", "在线识图") else lbl
    if " 选 " in lbl or lbl in ("伙伴招募", "伙伴详情", "剧诗主页", "难度选择", "结算", "圣牌挑战", "试用预案"):
        return lbl
    if "选卡" in lbl:
        return "选卡推荐"
    if "队伍" in lbl or "开幕" in lbl or "确认" in lbl:
        return "开幕推荐"
    if "难度" in lbl:
        return "难度选择"
    if "幕" in lbl:
        return lbl
    return "开幕推荐" if getattr(state, "squad_line", "") else "剧诗待命"


def normalize_theater_rotation_steps(raw_steps: Any) -> list[dict[str, Any]]:
    """Normalize rotation_steps entries from tuple/list or dict into canonical dicts."""
    if not raw_steps:
        return []
    out: list[dict[str, Any]] = []
    for item in raw_steps:
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("char_name") or "").strip()
            action = str(item.get("action") or item.get("action_label") or "").strip()
            element = str(item.get("element") or "").strip().lower()
            burst_ready = bool(item.get("burst_ready", False))
            if name or action:
                out.append({
                    "name": name,
                    "action": action,
                    "element": element,
                    "burst_ready": burst_ready,
                })
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            name = str(item[0] or "").strip()
            action = str(item[1] or "").strip()
            if name or action:
                out.append({
                    "name": name,
                    "action": action,
                    "element": "",
                    "burst_ready": False,
                })
    return out


def _normalize_combat_keycap_steps(raw_steps: Any) -> list[dict[str, Any]]:
    """Convert legacy ``(slot, action)`` combat keycaps to HUD step records."""
    if not raw_steps:
        return []
    out: list[dict[str, Any]] = []
    for item in raw_steps:
        if isinstance(item, dict):
            slot = str(item.get("slot") or item.get("name") or "").strip()
            action = str(item.get("action") or item.get("keycap") or "").strip()
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            slot = str(item[0] or "").strip()
            action = str(item[1] or "").strip()
        else:
            continue
        if slot or action:
            out.append({"name": slot, "action": action, "element": "", "burst_ready": False})
    return out


def build_genshin_hud_view_model(
    state: Any,
    *,
    status_text: str = "",
    inferring: bool = False,
) -> HudViewModel:
    """Convert a Genshin OverlayState/OverlayV2State into a generic HudViewModel."""
    start_4, hold_2 = split_theater_slots(getattr(state, "squad_line", "") or "")

    online = uses_online_planning(state)
    in_combat = bool(getattr(state, "in_combat", False))
    if in_combat:
        combat_team = [n for n in start_4 if n]
        groups = (
            HudSlotGroup(
                label="当前队伍",
                capacity=len(combat_team),
                ring_style="accent",
                items=tuple(HudSlotItem(label=n, icon_key=n) for n in combat_team),
            ),
        )
    else:
        groups = (
            HudSlotGroup(
                label="先上 4",
                capacity=4,
                ring_style="accent",
                items=tuple(HudSlotItem(label=n, icon_key=n, disabled=False) for n in start_4),
                empty_prefix="",
            ),
            HudSlotGroup(
                label="留 2",
                capacity=2,
                ring_style="muted",
                items=tuple(HudSlotItem(label=n, icon_key=n, disabled=True) for n in hold_2),
                empty_prefix="留",
            ),
        )

    norm_steps = normalize_theater_rotation_steps(getattr(state, "rotation_steps", None))
    if in_combat and not norm_steps:
        norm_steps = _normalize_combat_keycap_steps(getattr(state, "keycap_steps", None))
    hud_steps = tuple(
        HudStepItem(
            name=s["name"],
            action=s["action"],
            tag=s["element"],
            glow=bool(s.get("burst_ready", False) and s["action"].upper().startswith("Q")),
        )
        for s in norm_steps
    )
    raw_active = getattr(state, "active_step_idx", -1)
    active_idx = int(raw_active) if raw_active is not None else -1
    if in_combat and norm_steps and active_idx < 0:
        active_idx = 0

    uid_locked = bool(getattr(state, "uid_locked", False))
    if (online or not in_combat) and not start_4 and not hold_2:
        groups = ()
    elif online and not in_combat and len(hold_2) < 2:
        groups = (HudSlotGroup(
            label="出战", capacity=len(start_4), ring_style="accent",
            items=tuple(HudSlotItem(label=n, icon_key=n) for n in start_4),
        ),)
    uid_status = str(getattr(state, "uid_status", "") or "")
    summary = str(getattr(state, "summary_line", "") or getattr(state, "summary", "") or "").replace("\n", " ").strip()
    rot_tip = str(getattr(state, "rotation_tip", "") or "").replace("\n", " ").strip()
    if rot_tip:
        summary = f"{summary} · {rot_tip}" if summary else rot_tip
    if in_combat and not online:
        detail = str(getattr(state, "llm_detail", "") or "").replace("\n", " ").strip()
        if detail and detail != summary:
            summary = f"{summary} · {detail}" if summary else detail

    status_tone = "busy" if inferring else ("ok" if uid_locked else "idle")
    ribbon = resolve_theater_ribbon_title(state)
    headline = {"剧诗主页": "幻想真境剧诗", "难度选择": "请选择本次演出难度",
                "选卡推荐": "下一步", "结算": "演出结算"}.get(ribbon, ribbon)
    detail_lines = tuple(line.strip("• ") for line in str(getattr(state, "llm_detail", "")).splitlines()
                         if any(k in line for k in ("预排第", "场前需补", "待命候选", "已识别", "开幕角色", "可出战 ")) and "UID" not in line)
    if online:
        inferring = inferring or getattr(state, "stage_label", "") == "在线识图"
        status_tone = "warn" if ribbon == "在线错误" else ("busy" if inferring else "ok")
        if ribbon == "截图识别" or (ribbon == "在线错误" and "截图" in summary):
            status_text = "手动发图 · 等待结果" if inferring else "手动发图 · 请核对"
        elif ribbon == "在线规划" and inferring:
            status_text = "已读图" + (status_text[4:] if status_text.startswith("在线规划 · ") else " · 等待建议")
        elif not status_text.startswith(("在线规划", "本地读图 · 在线规划")):
            status_text = "本地读图 · 在线规划"
        headline = summary or ("正在识别当前画面…" if inferring else "等待画面")
        lines = []
        for line in str(getattr(state, "llm_detail", "") or "").splitlines():
            line = " ".join(line.strip("• ·-").split())
            if summary and line.startswith(summary):
                line = line[len(summary):].lstrip(" ·，。；:-")
            if line and line not in headline and line not in lines and "UID" not in line:
                lines.append(line)
        manual_note = next((s for s in lines if "截图参考" in s or "截图识别失败" in s), "")
        if manual_note:
            lines.remove(manual_note)
            lines.insert(0, manual_note)
            status_text = "在线规划 · 截图失败" if "失败" in manual_note else "在线规划 · 截图参考"
        detail_lines = tuple(lines)
    elif " 选 " in ribbon or ribbon in ("伙伴招募", "伙伴详情"):
        headline = summary
        summary = str(getattr(state, "llm_detail", "")).split("\n")[0]
    pill = str(getattr(state, "boss_counter_tip", "") or "").strip()
    if pill == "截图参考 · 请核对" or pill == getattr(state, "opponent", ""):
        pill = ""
    if not in_combat and getattr(state, "automation_status", ""):
        status_text = state.automation_status
    if in_combat:
        # Keep automatic input state visible, even while waiting for the next step.
        automation = str(getattr(state, "automation_status", "") or "").strip()
        status_text = automation or "实时按键提示"
        status_tone = "ok" if automation.startswith("自动中") else "warn" if "停" in automation else "idle"
        headline = str(getattr(state, "combat_progress_text", "") or "").strip()
        inferring = False
        pill = ""
    guide = getattr(state,"manual_guide",())
    if guide and in_combat:
        if "在线手法未返回" in summary:
            status_text = ("自动已开 · " if "自动已开" in status_text else "") + "规划超时或失败 · 请手打"
            status_tone = "warn"
        elif "等待在线规划手法" in summary:
            status_text = ("自动已开 · " if "自动已开" in status_text else "") + "规划中 · 可先手打"
        elif "自动中" in status_text:
            # Keep the live instruction and the most useful conditional reminder.
            guide = (summary, guide[-1]) if summary else guide
    if guide and not in_combat and getattr(state,"stage_label","") in ("待命","在线识图","在线错误"):
        ribbon = "手动打法"
        status_text = {"在线识图":"本幕参考 · 在线规划中","在线错误":"本幕参考 · 在线请求失败"}.get(
            state.stage_label, getattr(state,"automation_status","") or "上次关卡 · 参考")
    timer = getattr(state,"request_timer",None)
    if timer and (elapsed := timer.text()):
        inferring = timer.state[1] is not None
        if getattr(timer, "error", ""):
            status_tone = "warn"
            inferring = False
        extra = getattr(state,"automation_status","")
        if in_combat and "请手打" in status_text:
            extra = "请手打 · "+extra
        status_text = " · ".join(filter(None,[elapsed,extra]))
    screenshot = getattr(state, "screenshot_status", None)
    if screenshot and not in_combat:
        # F9 runs alongside regular planning. The main request may have
        # completed minutes ago and must not replace the screenshot clock.
        phase = getattr(timer, "phase", "")
        automation = getattr(state, "automation_status", "")
        if automation and phase == "手法可用":
            phase = ""  # Leave room for the F8 stop hint on the compact overlay.
        status_text = " · ".join(filter(None, (screenshot.text(), phase, automation)))
        inferring = screenshot.pending
        status_tone = "busy" if inferring else "warn" if screenshot.warning or getattr(timer, "error", "") else "ok"
    return HudViewModel(
        manual_guide=guide,
        simulation_detail="" if in_combat else getattr(state,"simulation_detail",""),
        ribbon_title=ribbon, headline=headline, action_mode=in_combat,
        portraits=() if in_combat else tuple(HudSlotItem(label=label, icon_key=key, highlight=highlight)
                        for key, label, highlight in getattr(state, "portraits", ())),
        opponent=getattr(state, "opponent", ""),
        status_text=status_text or (uid_status if uid_status else "LIVE"),
        status_tone=status_tone,
        pill_tip=pill,
        groups=groups,
        summary_line=summary,
        detail_lines=detail_lines,
        steps=hud_steps,
        active_step_idx=active_idx,
        action_button_label=("重试手法" if getattr(state,"stage_label","") == "已选阵容" and "F9 重试" in summary
                             else "核对手法" if getattr(state,"stage_label","") == "已选阵容" and
                             ("规划手法" in summary or "按键校验中" in summary) else "立即识别"),
        empty_summary_text="等待识别当前画面…",
        inferring=bool(inferring),
        theme_id=GENSHIN_GOLD_THEME_ID,
    )
