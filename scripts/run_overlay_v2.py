"""Launch V2 Imaginarium Theater Overlay (demo or live 1080p 3-thread runtime, v0.6.0).

3-Thread Architecture:
  1. Capture + Small-Brain thread (`AsyncOverlayRuntime`)
  2. OCR + Big-Brain daemon thread (`LiveTheaterSession`)
  3. Tkinter UI main thread (pure ~30 FPS mailbox poll + hotkeys; never blocks)

Hotkeys:
  - Hold Alt : temporarily disable click-through to expand/collapse reasoning
  - F7: fill the recommended party without starting, press again to stop
  - F8: toggle automatic combat, Esc suspends input until combat returns
  - F9 (0x78): force recognize current game frame immediately (handled in overlay_v2)
  - F10 (0x79): advance act +1
  - F11 (0x7A): step back act -1
"""

from __future__ import annotations

import argparse
import ctypes
import getpass
import os
import sys
import time
from pathlib import Path

# Validate a one-time hub reload at process start. OCR initialization can
# outlast the handoff window on a busy machine.
_PROCESS_STARTED = time.time()

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.core import Win32BitBltCapture
from pojun.core.hardware import select_execution_provider
from pojun.core.logging_setup import enable_crash_hooks, setup_app_logging
from pojun.games.genshin_theater import GenshinTheaterAdapter
from pojun.games.genshin_theater.account_store import (
    AccountStore,
    DEFAULT_CONFIG_PATH,
    save_local_api_key,
)
from pojun.games.genshin_theater.deepseek_analyst import DeepSeekTheaterAnalyst
from pojun.games.genshin_theater.live_session import (
    LiveSessionConfig,
    LiveTheaterSession,
)
from pojun.games.genshin_theater.runtime_engine import (
    AsyncOverlayRuntime,
    live_step_to_overlay_state,
)
from pojun.games.genshin_theater.zero_config import (
    ensure_runtime_config,
)
from pojun.overlay_layered import LayeredTheaterOverlay
from pojun.overlay_v2 import MinimalTheaterOverlay

VK_F10 = 0x79
VK_F11 = 0x7A


def _pressed(vk: int) -> bool:
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


class _KeyEdge:
    def __init__(self) -> None:
        self._last = False

    def hit(self, vk: int) -> bool:
        now = _pressed(vk)
        fired = now and not self._last
        self._last = now
        return fired


def _detect_screen_size() -> tuple[int, int]:
    """Detect real physical screen resolution after PerMonitorV2 DPI awareness."""
    if sys.platform != "win32":
        return 1920, 1080
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
    try:
        w = int(ctypes.windll.user32.GetSystemMetrics(0))
        h = int(ctypes.windll.user32.GetSystemMetrics(1))
        if w >= 640 and h >= 480:
            return w, h
    except Exception:
        pass
    return 1920, 1080


def main(argv: list[str] | None = None) -> int:
    app_log_path = ROOT / "data" / "pojun.log"
    crash_log_path = ROOT / "data" / "crash_fault.log"
    setup_app_logging(app_log_path)
    enable_crash_hooks(crash_log_path)
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Genshin Pojun V2 Overlay (3-thread live)")
    parser.add_argument("--mode", choices=("demo", "live"), default="live")
    parser.add_argument(
        "--theme",
        choices=("genshin_gold", "legacy_tk"),
        default="genshin_gold",
        help="Overlay renderer theme (default: genshin_gold layered HUD)",
    )
    parser.add_argument("--party", default="", help="Optional initial 4-char party; auto-synced by brain when omitted")
    parser.add_argument("--gpu", choices=("auto", "cpu", "nvidia", "amd", "intel"), default="auto")
    parser.add_argument("--fps", type=float, default=10.0)
    parser.add_argument("--auto-close", type=float, default=0.0)
    parser.add_argument("--uid", default="", help="Genshin UID; auto-detected from the frame when omitted")
    parser.add_argument("--good", default="", help="GOOD JSON export; auto-discovered when omitted")
    parser.add_argument("--friend", default="", help="Friend-support C6 character key")
    parser.add_argument("--act", type=int, default=1, help="Starting act for a fresh run (F9 recognize · F10/F11 adjust act · F12 abort)")
    parser.add_argument("--max-act", type=int, default=10)
    parser.add_argument("--flowers", type=int, default=160)
    parser.add_argument("--cards", type=int, choices=(2, 3, 4), default=3)
    parser.add_argument("--no-ocr", action="store_true", help="Skip card-title OCR (planning still runs)")
    parser.add_argument("--no-prompt", action="store_true", help="Do not show first-run API key dialog")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--base-url", default="", help="Override DEEPSEEK_BASE_URL")
    parser.add_argument("--model", default="", help="Override DEEPSEEK_MODEL")
    parser.add_argument("--set-key", action="store_true", help="Prompt once and store the API key in data/config.json")
    args = parser.parse_args(argv)

    plan = select_execution_provider(args.gpu)
    print(f"[v0.6] Provider={plan.provider} ({plan.vendor}) | {plan.reason}")

    if args.set_key:
        key = getpass.getpass("DEEPSEEK_API_KEY (input hidden): ").strip()
        if key:
            path = save_local_api_key(key, config_path=args.config)
            print(f"[v0.6] API key stored in {path} (gitignored)")

    screen_w, screen_h = _detect_screen_size()
    print(f"[v0.6] Screen={screen_w}x{screen_h} | Mode={args.mode}")

    if args.mode == "demo":
        if args.theme == "genshin_gold":
            try:
                overlay = LayeredTheaterOverlay(screen_w=screen_w, screen_h=screen_h, demo=True)
            except Exception as exc:
                print(f"[v0.6] WARN: LayeredTheaterOverlay 初始化失败，回退 MinimalTheaterOverlay: {exc}")
                overlay = MinimalTheaterOverlay(screen_w=screen_w, screen_h=screen_h, demo=True)
        else:
            overlay = MinimalTheaterOverlay(screen_w=screen_w, screen_h=screen_h, demo=True)
        overlay.run(auto_close_s=args.auto_close)
        return 0

    ensure_runtime_config(config_path=args.config, interactive=(not args.no_prompt and args.auto_close <= 0))

    good_path = args.good.strip()

    store = AccountStore()
    initial_uid = args.uid.strip()
    party = [x.strip() for x in args.party.split(",") if x.strip()]
    adapter = GenshinTheaterAdapter(
        party_names=party,
        combat_avatar_json=ROOT / "assets" / "combat_avatar.json",
    )
    analyst = DeepSeekTheaterAnalyst(
        base_url=args.base_url or None,
        model=args.model or None,
        config_path=args.config,
    )
    from pojun.games.genshin_theater.ai_presets import validate_online_gateway
    error = validate_online_gateway(analyst.base_url, analyst.model, analyst.provider)
    if error or not analyst.api_key:
        print(error or "未配置在线模型密钥")
        return 2
    from pojun.games.genshin_theater.request_time import route_model
    stages = (("选卡","choice"), ("配队","team"), ("手法","rotation"), ("赛季","guide"))
    print("[v0.6] 本地读图 · 在线规划 " + " · ".join(
        f"{label}={route_model(analyst, stage)}" for label, stage in stages))

    session = LiveTheaterSession(
        config=LiveSessionConfig(
            uid=args.uid,
            battle_config=str(args.config),
            simulate_rotations=True,
            good_path=good_path,
            auto_discover_good=not bool(good_path),
            current_act=args.act,
            max_act=args.max_act,
            fantasia_flowers=args.flowers,
            friend_support=args.friend,
            card_count=args.cards,
            ocr_enabled=not args.no_ocr,
        ),
        store=store,
        analyst=analyst,
        adapter=adapter,
    )
    cap = Win32BitBltCapture(plugin=adapter)
    from pojun.games.genshin_theater.combat_input import CombatInput
    session._coach.set_input(CombatInput(lambda: int(getattr(cap, "_hwnd", 0) or 0)))
    from pojun.games.genshin_theater.foreground_actions import ForegroundActions
    from pojun.games.genshin_theater.auto_battle import AutoBattle
    backend = ForegroundActions(lambda: int(getattr(cap, "_hwnd", 0) or 0))
    session.auto = AutoBattle(backend, session._coach, session.diagnostics)
    from pojun.games.genshin_theater.rotation_memory import RotationMemory
    session.rotation_memory = RotationMemory(ROOT / "data" / "online_rotations.json")
    from pojun.overlay_settings import read_settings, settings_path, read_theme
    from pojun.games.genshin_theater.hud_theme import GENSHIN_GOLD_THEME, POJUN_THEME

    def selected_theme():
        return GENSHIN_GOLD_THEME if read_theme(settings_path(args.config)) == "classic" else POJUN_THEME
    session.offline_enabled = lambda: read_settings(settings_path(args.config)).get("offline_rules",False)
    rotation_model = route_model(analyst, "rotation")
    session._resume_plan = session.rotation_memory.paused_plan(session.diagnostics.directory, rotation_model)
    session.diagnostics.async_writes()
    session.preload_vision()
    # A hub-initiated live reload may carry the switch over exactly once.
    # A normal launch always starts with input disabled.
    import json, time
    handoff = ROOT / "data" / "overlay_reload.json"
    try:
        record = json.loads(handoff.read_text("utf8"))
        if (record.get("parent") == os.getppid() and record.get("active") is True
                and 0 <= _PROCESS_STARTED-record["stamp"] < 12):
            handoff.write_text("{}", encoding="utf8")
            session.auto.requested = True
            session.auto.status = "自动已开 · 核对战斗"
            session.diagnostics.emit("auto_switch_restored", active=True)
            session.restore_event_roster(record.get("last_settlement"))
            session._resume_intent = record.get("team_intent")
            if not session._resume_plan:
                session._resume_plan = session.rotation_memory.reload_candidate(record, rotation_model)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    if session._resume_plan:
        context, names, actions = session._resume_plan
        session.diagnostics.emit("pause_recovery_candidate", act=context.get("act"),
                                 team=names, actions=len(actions))
    from pojun.games.genshin_theater.menu_input import MenuInput
    from pojun.games.genshin_theater.party_flow import PartyFlow
    flow = PartyFlow(session, MenuInput(lambda: int(getattr(cap, "_hwnd", 0) or 0)))
    from pojun.overlay_inventory import OverlayInventory
    from pojun.hub_api import _is_windows_admin
    inventory = OverlayInventory(session, flow, lambda: int(getattr(cap, "_hwnd", 0) or 0), _is_windows_admin)
    from pojun.battle_chat import BattleChat
    chat = BattleChat(session._director.orders.channel)

    def open_chat():
        if not overlay.state.in_combat or inventory.login or chat.opened.is_set():
            return
        session.auto.tick(visible=False)
        parent = getattr(overlay, "root", None)
        if parent is None:
            chat.open(overlay.x + 10, overlay.y + 10)
        else:
            chat.open(parent.winfo_rootx(), parent.winfo_rooty(), parent)

    auto_edge, select_edge = _KeyEdge(), _KeyEdge()
    next_party_setting = 0.
    def combat_tick(visible):
        nonlocal next_party_setting
        if time.monotonic() >= next_party_setting:
            next_party_setting = time.monotonic() + .5
            enabled = read_settings(settings_path(args.config))["auto_select_party"]
            if hasattr(overlay, "set_theme"):
                theme = selected_theme()
                if overlay._theme is not theme:
                    overlay.set_theme(theme)
            if enabled != flow.auto_select:
                flow.auto_select = enabled
                session.diagnostics.emit("auto_party_setting", enabled=enabled)
        toggle, cancel = auto_edge.hit(0x77), _pressed(0x1B)
        if chat.opened.is_set():
            session.auto.tick(visible=False)
            return
        if inventory.handle_input(toggle, select_edge.hit(0x76), visible, cancel, _pressed(0x7B), _pressed(0x02)):
            return
        if visible and not session.auto.enabled:
            session._coach.sample_input()
    def _report_error(exc):
        print(f"[runtime] {type(exc).__name__}: {exc}", flush=True)

    runtime = AsyncOverlayRuntime(grabber=cap, session=session, fps=args.fps, on_error=_report_error)
    runtime.party_flow = flow
    runtime.inventory = inventory
    from pojun.games.genshin_theater.field_recorder import FieldRecorder
    runtime.recorder = FieldRecorder.for_session()
    f10_edge, f11_edge = _KeyEdge(), _KeyEdge()

    def _manual_recognize():
        if inventory.login or chat.opened.is_set():
            return False
        hwnd = int(getattr(cap, "_hwnd", 0) or 0)
        if sys.platform != "win32" or not hwnd:
            return False
        if ctypes.windll.user32.GetForegroundWindow() not in (hwnd, getattr(overlay,"_hwnd",None)):
            return False
        if ctypes.windll.user32.GetAsyncKeyState(0x10) & 0x8000:
            return "rotation" if session.request_alternate() else False
        if session.retry_hand():
            return "rotation"
        return session.manual.request()

    if args.theme == "genshin_gold":
        from pojun.games.genshin_theater.manual_guide import SessionGuide
        guide = SessionGuide(ROOT / "data" / "session_guide.json")
        last_guide = ()
        last_menu = None
        last_note = ("","")
        def _is_target_active() -> bool:
            if sys.platform != "win32":
                return True
            user32 = ctypes.windll.user32
            user32.IsWindow.argtypes = [ctypes.c_void_p]
            user32.IsWindow.restype = ctypes.c_int
            user32.IsIconic.argtypes = [ctypes.c_void_p]
            user32.IsIconic.restype = ctypes.c_int
            user32.GetForegroundWindow.argtypes = []
            user32.GetForegroundWindow.restype = ctypes.c_void_p
            hwnd = int(getattr(cap, "_hwnd", 0) or 0)
            if not hwnd or not user32.IsWindow(hwnd):
                return False
            if user32.IsIconic(hwnd):
                return False
            fg = int(user32.GetForegroundWindow() or 0)
            return fg == hwnd

        def _layered_tick():
            nonlocal last_guide, last_menu, last_note
            combat_tick(overlay._is_visible and _is_target_active())
            if f10_edge.hit(VK_F10) and not chat.opened.is_set():
                print(f"[v0.6] 手动推进到第{session.advance_act(1)}幕")
            if f11_edge.hit(VK_F11) and not chat.opened.is_set():
                print(f"[v0.6] 手动回退到第{session.advance_act(-1)}幕")
            step = runtime.poll_step()
            # Repaint the same menu once when a background benchmark arrives.
            # Never invalidate the OCR or online cache to update a label.
            if step is not None:
                last_menu = (step if not step.in_combat and step.stage_label in ("配队","已选阵容")
                             and len(step.squad)==4 else None)
            note = session.simulation_labels(last_menu.squad) if last_menu else ("","")
            if step is None and note != last_note:
                step = last_menu
            last_note = note
            if step is not None:
                state = live_step_to_overlay_state(step, detail_expanded=False)
                if note[0]:
                    state.boss_counter_tip = " · ".join(filter(None,(note[0],state.boss_counter_tip)))
                    state.simulation_detail = note[1]
                state.manual_guide = guide.lines(step,session)
                if state.manual_guide != last_guide:
                    last_guide = state.manual_guide
                    session.diagnostics.emit("manual_guide", lines=last_guide,scene=step.stage_label)
                return state
            return None

        layered_ok = False
        try:
            from pojun.overlay_settings import settings_path
            overlay = LayeredTheaterOverlay(
                theme=selected_theme(),
                overlay_settings_path=settings_path(args.config),
                screen_w=screen_w,
                screen_h=screen_h,
                initial_uid=initial_uid,
                demo=False,
                on_tick=_layered_tick,
                is_target_active=_is_target_active,
            )
            overlay.on_recognize = _manual_recognize
            overlay.on_chat = open_chat
            overlay.on_combat_input = lambda: combat_tick(overlay._is_visible and _is_target_active())
            layered_ok = True
        except Exception as exc:
            print(f"[v0.6] WARN: LayeredTheaterOverlay 初始化失败，回退 MinimalTheaterOverlay: {exc}")

        if layered_ok:
            runtime.start()
            try:
                overlay.run(auto_close_s=args.auto_close)
            finally:
                session.auto.stop()
                runtime.stop()
                session.close_diagnostics()
            return 0

    overlay = MinimalTheaterOverlay(screen_w=screen_w, screen_h=screen_h, initial_uid=initial_uid, demo=False)
    overlay.on_recognize = _manual_recognize
    overlay.on_chat = open_chat

    def _ui_tick() -> None:
        combat_tick(overlay.root.winfo_viewable() and ctypes.windll.user32.GetForegroundWindow()==getattr(cap,"_hwnd",0))
        # F9 is reserved exclusively for force-recognize in MinimalTheaterOverlay.
        if f10_edge.hit(VK_F10) and not chat.opened.is_set():
            print(f"[v0.6] 手动推进到第{session.advance_act(1)}幕")
        if f11_edge.hit(VK_F11) and not chat.opened.is_set():
            print(f"[v0.6] 手动回退到第{session.advance_act(-1)}幕")

        step = runtime.poll_step()
        if step is not None:
            state = live_step_to_overlay_state(
                step, detail_expanded=overlay.state.detail_expanded
            )
            overlay.render(state)
        overlay.root.after(33, _ui_tick)

    runtime.start()
    overlay.root.after(50, _ui_tick)
    try:
        overlay.run(auto_close_s=args.auto_close)
    finally:
        session.auto.stop()
        runtime.stop()
        session.close_diagnostics()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
