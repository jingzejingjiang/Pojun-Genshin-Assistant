"""V2 Unified Rounded Fluent Dark Overlay for Genshin Imaginarium Theater.

Single-window design merging Big Brain (planning / difficulty / team setup / cards)
and Small Brain (real-time combat keycap strip, cleanly collapsed outside combat).
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass, field

from .core.plugin import ActionCommand, HudSnapshot

BG_OBSIDIAN = "#0D1522"
BG_ELEVATED = "#152236"
BG_DETAIL = "#0A111C"
BORDER_GOLD = "#2E4A6B"
TEXT_PRIMARY = "#F1F5F9"
TEXT_MUTED = "#94A3B8"
KEYCAP_BG = "#F5F2EB"
KEYCAP_FG = "#181C26"
ACCENT_GOLD = "#D8B878"
ACCENT_CYAN = "#60CDFF"
ACCENT_GREEN = "#4CD495"
ACCENT_GRAY = "#7D8590"
DIVIDER_COLOR = "#1E334D"
CHROMA_KEY = "#010101"


@dataclass
class SlotAnchorBadge:
    slot: int
    label: str
    kind: str
    keycap: str = ""


@dataclass
class OverlayV2State:
    in_combat: bool = False
    keycap_steps: list[tuple[str, str]] = field(default_factory=list)
    summary_line: str = "等待识别当前界面…"
    llm_detail: str = ""
    detail_expanded: bool = False
    slot_badges: list[SlotAnchorBadge] = field(default_factory=list)
    brain_label: str = "大脑 · 待命"
    source_tag: str = "LIVE"
    squad_line: str = ""
    uid_status: str = "UID 识别中…"
    uid_locked: bool = False
    stage_label: str = ""
    combat_progress_text: str = ""
    automation_status: str = ""
    rotation_panel: tuple = ()
    manual_guide: tuple = ()
    request_timer: object = None

    def toggle_detail(self) -> bool:
        self.detail_expanded = not self.detail_expanded
        return self.detail_expanded

    def summary_with_triangle(self) -> str:
        if not self.llm_detail.strip():
            return self.summary_line
        tri = "▾" if self.detail_expanded else "▸"
        return f"{tri} {self.summary_line}"

    @classmethod
    def from_combat(
        cls,
        snapshot: HudSnapshot,
        commands: list[ActionCommand],
        macro_note: str = "",
        llm_detail: str = "",
        cooldown_secs: dict[int, float] | None = None,
        uid_status: str = "",
        uid_locked: bool = False,
    ) -> "OverlayV2State":
        cd_map = cooldown_secs or {}
        in_combat = snapshot.scene == "combat"
        steps: list[tuple[str, str]] = []
        target_slot: int | None = None
        target_action = ""

        for cmd in commands[:2]:
            if cmd.kind == "cast_burst" and snapshot.active_slot:
                steps.append((str(snapshot.active_slot), "Q"))
                if target_slot is None:
                    target_slot, target_action = snapshot.active_slot, "Q"
            elif cmd.kind == "cast_skill" and snapshot.active_slot:
                steps.append((str(snapshot.active_slot), "E"))
                if target_slot is None:
                    target_slot, target_action = snapshot.active_slot, "E"
            elif cmd.kind == "switch_slot" and cmd.target.isdigit():
                s = int(cmd.target)
                steps.append((str(s), "Q"))
                if target_slot is None:
                    target_slot, target_action = s, "Q"

        badges: list[SlotAnchorBadge] = []
        for s in (1, 2, 3, 4):
            if target_slot == s:
                badges.append(SlotAnchorBadge(slot=s, label=target_action, kind="target", keycap=f"{s} {target_action}"))
            elif s in snapshot.burst_ready_slots:
                badges.append(SlotAnchorBadge(slot=s, label="Q", kind="ready"))
            elif s in cd_map and cd_map[s] > 0.1:
                badges.append(SlotAnchorBadge(slot=s, label=f"{cd_map[s]:.1f}s", kind="cooldown"))
            elif snapshot.active_slot == s and snapshot.skill_ready:
                badges.append(SlotAnchorBadge(slot=s, label="E", kind="ready"))
            else:
                badges.append(SlotAnchorBadge(slot=s, label="", kind="idle"))

        summary = macro_note or (commands[0].reason if commands else "战斗实时监测中")
        return cls(
            in_combat=in_combat,
            keycap_steps=steps,
            summary_line=summary,
            llm_detail=llm_detail,
            detail_expanded=False,
            slot_badges=badges,
            brain_label="小脑 · 战斗操作" if in_combat else "大脑 · 总规划",
            source_tag="HUD",
            uid_status=uid_status,
            uid_locked=uid_locked,
            stage_label="战斗中" if in_combat else "",
        )


def compute_overlay_geometry(
    screen_w: int = 1920,
    screen_h: int = 1080,
    origin_x: int = 0,
    origin_y: int = 0,
) -> dict[str, tuple[int, int, int, int]]:
    sx = screen_w / 1920.0
    sy = screen_h / 1080.0
    # User red-box area (image_d2346b.jpg): x=0.02..0.33, y=0.14..0.24
    # 1080p baseline: (39, 152, 592, 105) -> 1440p: (52, 203, 789, 140)
    left_pill = (
        origin_x + int(round(39 * sx)),
        origin_y + int(round(152 * sy)),
        max(360, int(round(592 * sx))),
        max(84, int(round(105 * sy))),
    )
    # Retained in geometry dict for API compatibility (unified single window does not float right_strip separately)
    right_strip = (
        origin_x + int(round(1450 * sx)),
        origin_y + int(round(216 * sy)),
        max(96, int(round(130 * sx))),
        max(260, int(round(384 * sy))),
    )
    return {"left_pill": left_pill, "right_strip": right_strip}


def _enable_per_monitor_dpi() -> None:
    """Enable PerMonitorV2 DPI awareness on Windows to prevent 125%/150% double scaling."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def _top_hwnd(win: object) -> int:
    """Return the real top-level Win32 HWND for a Tk/Toplevel window."""
    if sys.platform != "win32":
        return 0
    try:
        wm_frame = getattr(win, "wm_frame", None)
        if callable(wm_frame):
            raw = wm_frame()
            if raw:
                val = int(raw, 16)
                if val:
                    return val
    except Exception:
        pass
    try:
        hwnd = int(getattr(win, "winfo_id")())
        user32 = ctypes.windll.user32
        parent = user32.GetParent(hwnd)
        if parent:
            return int(parent)
        GA_ROOT = 2
        root = user32.GetAncestor(hwnd, GA_ROOT)
        return int(root) if root else hwnd
    except Exception:
        return 0


def _hex_to_colorref(hex_color: str) -> int:
    s = hex_color.lstrip("#")
    r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    return r | (g << 8) | (b << 16)


def _apply_rounded_region(hwnd: int, w: int, h: int, radius: int = 16) -> None:
    """Clip a Win32 window to a smooth rounded rectangle so corners have zero black box."""
    if sys.platform != "win32" or not hwnd or w <= 0 or h <= 0:
        return
    try:
        gdi32 = ctypes.windll.gdi32
        user32 = ctypes.windll.user32
        diam = max(8, radius * 2)
        rgn = gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, diam, diam)
        if rgn:
            if not user32.SetWindowRgn(hwnd, rgn, True):
                gdi32.DeleteObject(rgn)
    except Exception:
        pass


def _set_win32_click_through(
    hwnd: int,
    click_through: bool,
    *,
    alpha: float | None = None,
    chroma_key: str | None = None,
) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        LWA_COLORKEY = 0x00000001
        LWA_ALPHA = 0x00000002
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if click_through:
            style |= WS_EX_LAYERED | WS_EX_TRANSPARENT
        else:
            style = (style | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        flags = 0
        cr_key = 0
        b_alpha = 255
        if chroma_key:
            flags |= LWA_COLORKEY
            cr_key = _hex_to_colorref(chroma_key)
        if alpha is not None:
            flags |= LWA_ALPHA
            b_alpha = max(0, min(255, int(round(alpha * 255))))
        if flags:
            user32.SetLayeredWindowAttributes(hwnd, cr_key, b_alpha, flags)
    except Exception:
        return


def _is_alt_pressed() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x12) & 0x8000)
    except Exception:
        return False


def _draw_round_rect(canvas: object, x1: int, y1: int, x2: int, y2: int, r: int, **kwargs: object) -> int:
    pts = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kwargs)  # type: ignore[attr-defined]


class MinimalTheaterOverlay:
    """Unified single-window Fluent Dark rounded overlay (Big Brain + Small Brain)."""

    def __init__(
        self,
        screen_w: int = 1920,
        screen_h: int = 1080,
        *,
        initial_state: OverlayV2State | None = None,
        initial_uid: str = "",
        demo: bool = False,
    ) -> None:
        import tkinter as tk

        self._tk = tk
        _enable_per_monitor_dpi()
        self.screen_w = screen_w
        self.screen_h = screen_h
        self._sx = max(0.85, screen_w / 1920.0)
        self._radius = max(12, int(round(14 * self._sx)))
        self.geom = compute_overlay_geometry(screen_w, screen_h)

        if initial_state is not None:
            self.state = initial_state
        elif demo:
            self.state = OverlayV2State(
                in_combat=True,
                keycap_steps=[("1", "Q"), ("2", "E")],
                summary_line="[DEMO] 示例轮转 · 请使用 --mode live",
                llm_detail="当前为 Demo 模式；实机请使用 --mode live 接入真实 OCR 与 DeepSeek 大脑。",
                slot_badges=[
                    SlotAnchorBadge(1, "Q", "target", "1 Q"),
                    SlotAnchorBadge(2, "E", "ready"),
                    SlotAnchorBadge(3, "4.2s", "cooldown"),
                    SlotAnchorBadge(4, "E", "ready"),
                ],
                brain_label="大脑 · Demo",
                source_tag="DEMO",
            )
        else:
            uid_clean = (initial_uid or "").strip()
            self.state = OverlayV2State(
                in_combat=False,
                keycap_steps=[],
                summary_line="等待识别当前界面…",
                llm_detail="正在实时抓取游戏画面并识别当前阶段（难度选择 / 队伍配置 / 选卡 / 战斗）。",
                slot_badges=[],
                brain_label="大脑 · 待命",
                source_tag="LIVE",
                uid_status=f"UID {uid_clean} ✓" if uid_clean else "UID 识别中…",
                uid_locked=bool(uid_clean),
            )

        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.90)
        self.root.configure(bg=BG_OBSIDIAN)
        self.right_win = None  # Unified single-window design

        lx, ly, lw, lh = self.geom["left_pill"]
        self._last_size = (lw, lh)
        self.root.geometry(f"{lw}x{lh}+{lx}+{ly}")

        self._bg_canvas = tk.Canvas(
            self.root, bg=BG_OBSIDIAN, highlightthickness=0, bd=0
        )
        self._bg_canvas.place(x=0, y=0, width=lw, height=lh)

        self._content = tk.Frame(self.root, bg=BG_OBSIDIAN)
        self._content.place(x=12, y=10, width=lw - 24)

        self._top_row = tk.Frame(self._content, bg=BG_OBSIDIAN)
        self._top_row.pack(fill="x", pady=(0, 4))

        self._divider = tk.Frame(self._content, bg=DIVIDER_COLOR, height=1)
        self._divider.pack(fill="x", pady=(0, 5))

        self._summary_lbl = tk.Label(
            self._content,
            text="",
            bg=BG_OBSIDIAN,
            fg=TEXT_PRIMARY,
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
            justify="left",
            wraplength=max(260, lw - 32),
            cursor="hand2",
        )
        self._summary_lbl.pack(fill="x", pady=(0, 2))
        self._summary_lbl.bind("<Button-1>", lambda _e: self._on_toggle_detail())

        self._squad_lbl = tk.Label(
            self._content,
            text="",
            bg=BG_OBSIDIAN,
            fg=ACCENT_CYAN,
            font=("Microsoft YaHei UI", 9, "bold"),
            anchor="w",
            justify="left",
            wraplength=max(280, lw - 32),
        )

        self._combat_row = tk.Frame(self._content, bg=BG_OBSIDIAN)

        self._detail_lbl = tk.Label(
            self._content,
            text="",
            bg=BG_DETAIL,
            fg=TEXT_PRIMARY,
            font=("Microsoft YaHei UI", 9),
            justify="left",
            anchor="w",
            wraplength=max(280, lw - 40),
            padx=10,
            pady=8,
        )

        self._hint_lbl = tk.Label(
            self._content,
            text="按住 Alt 可点击展开详情",
            bg=BG_OBSIDIAN,
            fg=ACCENT_GRAY,
            font=("Microsoft YaHei UI", 7),
            anchor="e",
        )

        self._click_through = True
        self._last_top_sig: tuple | None = None
        self._last_combat_sig: tuple | None = None
        self._last_render_size: tuple[int, int] | None = None
        self.root.update_idletasks()
        self._root_hwnd = _top_hwnd(self.root)
        _set_win32_click_through(self._root_hwnd, True, alpha=0.90)
        _apply_rounded_region(self._root_hwnd, lw, lh, self._radius)

        self.render(self.state)
        self._poll_alt_key()

    def _poll_alt_key(self) -> None:
        alt = _is_alt_pressed()
        want_click_through = not alt
        if want_click_through != self._click_through:
            self._click_through = want_click_through
            _set_win32_click_through(self._root_hwnd, want_click_through, alpha=0.90)
            self._redraw_frame(*self._last_size, border_color=BORDER_GOLD if alt else ACCENT_CYAN)
        self.root.after(80, self._poll_alt_key)

    def _on_toggle_detail(self) -> None:
        self.state.toggle_detail()
        self.render(self.state)

    def _redraw_frame(self, w: int, h: int, border_color: str | None = None) -> None:
        c = self._bg_canvas
        c.place(x=0, y=0, width=w, height=h)
        c.config(width=w, height=h)
        c.delete("all")
        bc = border_color or (BORDER_GOLD if self.state.in_combat else ACCENT_CYAN)
        _draw_round_rect(c, 1, 1, w - 2, h - 2, self._radius, fill=BG_OBSIDIAN, outline=bc, width=2)
        self._last_size = (w, h)
        _apply_rounded_region(self._root_hwnd, w, h, self._radius)

    def render(self, state: OverlayV2State) -> None:
        self.state = state
        tk = self._tk

        brain = state.brain_label or ("大脑 · 战斗" if state.in_combat else "大脑 · 当前幕")
        brain_fg = ACCENT_GOLD if state.in_combat else ACCENT_CYAN
        top_sig = (brain, brain_fg, state.uid_status, state.uid_locked, state.source_tag, "推理中" in state.summary_line)
        if top_sig != self._last_top_sig:
            self._last_top_sig = top_sig
            for child in self._top_row.winfo_children():
                child.destroy()

            tk.Label(
                self._top_row,
                text=f" {brain} ",
                bg=BG_ELEVATED,
                fg=brain_fg,
                font=("Microsoft YaHei UI", 8, "bold"),
            ).pack(side="left")

            if state.uid_status:
                uid_fg = ACCENT_GREEN if state.uid_locked else ACCENT_GOLD
                tk.Label(
                    self._top_row,
                    text=f" {state.uid_status} ",
                    bg=BG_ELEVATED,
                    fg=uid_fg,
                    font=("Segoe UI", 8, "bold"),
                ).pack(side="left", padx=(6, 0))

            close_btn = tk.Label(
                self._top_row,
                text=" × ",
                bg=BG_OBSIDIAN,
                fg=ACCENT_GRAY,
                font=("Segoe UI", 9, "bold"),
                cursor="hand2",
            )
            close_btn.pack(side="right", padx=(4, 0))
            close_btn.bind("<Button-1>", lambda _e: self.root.destroy())

            rec_btn = tk.Label(
                self._top_row,
                text=" 对话 " if state.in_combat and getattr(self,"on_chat",None) else " 立即识别 ",
                bg=BG_ELEVATED,
                fg=ACCENT_CYAN,
                font=("Segoe UI", 7, "bold"),
                cursor="hand2",
            )
            rec_btn.pack(side="right", padx=(6, 0))
            rec_btn.bind("<Button-1>", lambda _e: self.on_chat() if state.in_combat and getattr(self,"on_chat",None) else self._trigger_force_recognize())

            if state.source_tag:
                self._source_lbl = tk.Label(
                    self._top_row,
                    text=state.source_tag,
                    bg=BG_OBSIDIAN,
                    fg=ACCENT_CYAN if ("推理中" in state.summary_line or "识别" in state.source_tag or "loading" in state.source_tag.lower()) else TEXT_MUTED,
                    font=("Segoe UI", 7, "bold"),
                )
                self._source_lbl.pack(side="right", padx=(6, 0))
            if "推理中" in state.summary_line or "loading" in state.source_tag.lower():
                if not getattr(self, "_infer_started_at", None):
                    import time as _t
                    self._infer_started_at = _t.monotonic()
            else:
                self._infer_started_at = None

        self._summary_lbl.config(text=state.summary_with_triangle())

        # Structured compact lines always visible (never crushed to 1 cryptic line)
        if state.squad_line:
            self._squad_lbl.config(text=f"开幕6人：{state.squad_line}")
            self._squad_lbl.pack(fill="x", pady=(2, 2))
        else:
            self._squad_lbl.pack_forget()

        # Unified Small-Brain combat strip (collapsed gracefully outside combat)
        combat_sig = (
            bool(state.in_combat),
            tuple(state.keycap_steps),
            tuple((b.slot, b.label, b.kind) for b in state.slot_badges),
        )
        if combat_sig != self._last_combat_sig:
            self._last_combat_sig = combat_sig
            for child in self._combat_row.winfo_children():
                child.destroy()
            if state.in_combat and (state.keycap_steps or state.slot_badges):
                tk.Label(
                    self._combat_row,
                    text=" 小脑 ",
                    bg=BG_ELEVATED,
                    fg=ACCENT_GOLD,
                    font=("Microsoft YaHei UI", 8, "bold"),
                ).pack(side="left", padx=(0, 6))
                for i, (slot_k, skill_k) in enumerate(state.keycap_steps):
                    if i > 0:
                        tk.Label(
                            self._combat_row, text="→", bg=BG_OBSIDIAN, fg=ACCENT_GOLD, font=("Segoe UI", 9, "bold")
                        ).pack(side="left", padx=3)
                    for key in (slot_k, skill_k):
                        tk.Label(
                            self._combat_row, text=f" {key} ", bg=KEYCAP_BG, fg=KEYCAP_FG, font=("Segoe UI", 8, "bold")
                        ).pack(side="left", padx=1)
                for b in state.slot_badges:
                    if b.kind == "cooldown":
                        tk.Label(
                            self._combat_row,
                            text=f" {b.slot}:{b.label} ",
                            bg=BG_ELEVATED,
                            fg=TEXT_MUTED,
                            font=("Segoe UI", 7),
                        ).pack(side="right", padx=2)
                    elif b.kind == "ready":
                        tk.Label(
                            self._combat_row,
                            text=f" ●{b.slot}{b.label} ",
                            bg=BG_OBSIDIAN,
                            fg=ACCENT_CYAN,
                            font=("Segoe UI", 7, "bold"),
                        ).pack(side="right", padx=2)
                self._combat_row.pack(fill="x", pady=(4, 2))
            else:
                self._combat_row.pack_forget()

        if state.detail_expanded and (state.llm_detail.strip() or state.squad_line.strip()):
            detail_text = state.llm_detail
            if state.squad_line and state.squad_line not in detail_text:
                detail_text = f"开幕6人：{state.squad_line}\n{detail_text}"
            self._detail_lbl.config(text=detail_text)
            self._detail_lbl.pack(fill="x", pady=(6, 4))
            self._hint_lbl.pack_forget()
        else:
            self._detail_lbl.pack_forget()
            if state.llm_detail.strip():
                self._hint_lbl.pack(fill="x", pady=(2, 0))
            else:
                self._hint_lbl.pack_forget()

        lx, ly, lw, base_h = self.geom["left_pill"]
        self._content.place(x=12, y=10, width=lw - 24)
        self.root.update_idletasks()
        max_h = max(base_h + 120, self.screen_h - ly - 64)
        req_h = min(max_h, max(base_h, self._content.winfo_reqheight() + 22))
        self.root.geometry(f"{lw}x{req_h}+{lx}+{ly}")
        self._redraw_frame(lw, req_h)


    def _trigger_force_recognize(self) -> None:
        try:
            trigger = getattr(self, "on_recognize", None)
            if trigger:
                if trigger():
                    self._summary_lbl.config(text="本地读图 + 在线截图识别中…")
                return
            from pathlib import Path
            flag = Path(__file__).resolve().parents[1] / "data" / "force_recognize.flag"
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text("1", encoding="utf-8")
            self._summary_lbl.config(text="▶ 正在强制识别当前原神画面…")
        except Exception:
            pass

    def _start_f9_hotkey_listener(self) -> None:
        import sys, threading
        if sys.platform != "win32":
            return
        def _loop() -> None:
            try:
                import ctypes
                from ctypes import wintypes
                user32 = ctypes.windll.user32
                VK_F9 = 0x78
                WM_HOTKEY = 0x0312
                if not user32.RegisterHotKey(None, 9001, 0, VK_F9):
                    return
                msg = wintypes.MSG()
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                    if msg.message == WM_HOTKEY and msg.wParam == 9001:
                        try:
                            self.root.after(0, self._trigger_force_recognize)
                        except Exception:
                            break
                user32.UnregisterHotKey(None, 9001)
            except Exception:
                pass
        threading.Thread(target=_loop, name="overlay-f9-hotkey", daemon=True).start()


    def _tick_inference_timer(self) -> None:
        try:
            started = getattr(self, "_infer_started_at", None)
            lbl = getattr(self, "_source_lbl", None)
            if started is not None and lbl is not None and lbl.winfo_exists():
                import time as _t
                elapsed = _t.monotonic() - started
                lbl.config(text=f"AI 推理中 {elapsed:.1f}s…", fg=ACCENT_CYAN)
        except Exception:
            pass
        try:
            self.root.after(300, self._tick_inference_timer)
        except Exception:
            pass

    def run(self, auto_close_s: float = 0.0) -> None:
        self._start_f9_hotkey_listener()
        self._tick_inference_timer()
        if auto_close_s > 0:
            self.root.after(int(auto_close_s * 1000), self.root.destroy)
        self.root.mainloop()
