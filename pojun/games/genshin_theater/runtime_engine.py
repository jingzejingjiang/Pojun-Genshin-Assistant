"""Decoupled 3-thread runtime coordinator for the live V2 overlay (v0.6.0).

Thread separation guarantees the Tkinter overlay never freezes:
1. Capture + Small-Brain thread (`AsyncOverlayRuntime`):
   Grabs 1080p frames at target FPS, feeds `LiveTheaterSession.step(img)` (which
   keeps combat HUD latency in the low-millisecond range), and publishes the latest
   `OverlayV2State` into a lock-protected single-slot mailbox.
2. OCR + Big-Brain daemon thread (owned by `LiveTheaterSession`):
   Runs UID watermark OCR, card-title OCR, and DeepSeek gateway calls off-thread.
3. Tkinter main thread (`run_overlay_v2.py`):
   Polls `runtime.poll_state()` at ~30 FPS and renders UI + hotkeys only.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import replace
from typing import Callable, Protocol

from PIL import Image

from ...overlay_layered import OverlayState
from ...overlay_v2 import OverlayV2State
from .live_session import LiveStep, LiveTheaterSession
from .manual_guide import rotation_display
from .manual_vision import ScreenshotStatus


class FrameGrabber(Protocol):
    def grab(self) -> tuple[Image.Image | None, object]: ...
    def close(self) -> None: ...


def live_step_to_overlay_state(
    step: LiveStep,
    *,
    detail_expanded: bool = False,
) -> OverlayState:
    uid_locked = bool(step.uid_locked and step.uid)
    uid_status = f"UID {step.uid} ✓" if uid_locked else "UID 识别中…"
    rotation_steps = list(getattr(step, "rotation_steps", None) or [])
    boss_counter_tip = str(getattr(step, "boss_counter_tip", "") or "")
    raw_active_idx = getattr(step, "active_step_idx", -1)
    if isinstance(raw_active_idx, bool):
        active_step_idx = -1
    elif isinstance(raw_active_idx, int):
        active_step_idx = raw_active_idx
    elif isinstance(raw_active_idx, float) and math.isfinite(raw_active_idx):
        active_step_idx = int(raw_active_idx)
    else:
        active_step_idx = -1
    if step.in_combat and step.snapshot is not None:
        base = OverlayV2State.from_combat(
            snapshot=step.snapshot,
            commands=step.commands,
            macro_note=step.summary,
            uid_status=uid_status,
            uid_locked=uid_locked,
        )
        state = OverlayState(
            in_combat=base.in_combat,
            keycap_steps=base.keycap_steps,
            summary_line=base.summary_line,
            llm_detail=base.llm_detail,
            detail_expanded=detail_expanded,
            slot_badges=base.slot_badges,
            brain_label=base.brain_label,
            source_tag=base.source_tag,
            squad_line="、".join(step.squad[:6]) if step.squad else base.squad_line,
            uid_status=base.uid_status,
            uid_locked=base.uid_locked,
            stage_label=step.stage_label or base.stage_label,
            rotation_steps=rotation_steps,
            active_step_idx=active_step_idx,
            boss_counter_tip=boss_counter_tip,
        )
    else:
        source_tag = {
            "deepseek": "DeepSeek",
            "hud": "OCR",
            "gate": "待命",
            "account": "账号",
            "error": "异常",
        }.get(step.source, step.source)
        if step.stage_label:
            brain_label = f"大脑 · {step.stage_label}"
        elif "队伍配置" in step.detail and "下一步" not in step.detail:
            brain_label = "大脑 · 队伍配置"
        elif "难度选择" in step.detail or "月谕模式" in step.summary or "卓越模式" in step.summary:
            brain_label = "大脑 · 难度选择"
        else:
            brain_label = "大脑 · 总规划"
        state = OverlayState(
            in_combat=False,
            summary_line=step.summary,
            llm_detail=step.detail,
            brain_label=brain_label,
            source_tag=source_tag,
            squad_line="、".join(step.squad[:6]),
            keycap_steps=[],
            slot_badges=[],
            uid_status=uid_status,
            uid_locked=uid_locked,
            stage_label=step.stage_label,
            rotation_steps=rotation_steps,
            active_step_idx=active_step_idx,
            boss_counter_tip=boss_counter_tip,
        )
    state.detail_expanded = detail_expanded
    state.request_timer = getattr(step,"request_timer",None)
    state.screenshot_status = getattr(step, "screenshot_status", None)
    state.combat_progress_text = step.combat_progress_text
    state.automation_status = step.automation_status
    state.rotation_panel = step.rotation_panel if step.in_combat else ()
    data = step.partner or {}
    if data.get("cards"):
        state.portraits = tuple((c["name"], (c["name"] or "?") + (f' Lv.{c["level"]}' if c.get("level") else ""),
                                 i == step.card_index) for i,c in enumerate(data["cards"]))
    elif data.get("standby"):
        state.portraits = tuple((name,name or "?",False) for name in data["standby"])
    elif data.get("events"):
        state.portraits = tuple((name, name or label, i==step.card_index) for i,(name,label) in
                                enumerate(zip(data["enemies"],data["events"])))
    elif data.get("battle"):
        state.opponent = "、".join(filter(None,data["battle"].get("enemies",[])))
        if not step.squad:
            state.portraits = tuple((r["name"], r["name"] or "?", False) for r in data["roster"])
    return state


class AsyncOverlayRuntime:
    """Background capture + session loop publishing UI states via a single-slot mailbox."""

    def __init__(
        self,
        *,
        grabber: FrameGrabber,
        session: LiveTheaterSession,
        fps: float = 10.0,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        self.grabber = grabber
        self.session = session
        self.interval_s = max(0.04, 1.0 / max(1.0, fps))
        self._combat_until = 0.
        self.on_error = on_error

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._latest_step: LiveStep | None = None
        self._latest_seq: int = 0
        self._consumed_seq: int = 0
        self._displayed_rotation = None
        self._displayed_screenshot = None
        self.frames_processed: int = 0
        self.capture_status = ""
        self._cue = None
        self.recorder = None
        self.party_flow = None
        self.inventory = None
        self._last_cue_log = 0.0
        self._last_capture = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop, name="theater-capture-loop", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        if self.inventory:
            self.inventory.close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        try:
            self.grabber.close()
        except Exception:
            pass

    def poll_step(self) -> LiveStep | None:
        """Non-blocking UI-thread poll; returns the newest LiveStep only when updated."""
        with self._lock:
            if self._latest_step is None:
                return None
            fresh = self._latest_seq != self._consumed_seq
            self._consumed_seq = self._latest_seq
            step = self._latest_step
            published = self._published_at
        progress = rotation_display(step, self.session, self._displayed_rotation)
        screenshot = getattr(getattr(self.session, "manual", None), "status", None)
        if step.in_combat or not isinstance(screenshot, ScreenshotStatus):
            screenshot = None
        if not fresh and progress == self._displayed_rotation and screenshot == self._displayed_screenshot:
            return None
        self._displayed_rotation = progress
        self._displayed_screenshot = screenshot
        timer = getattr(step, "request_timer", None)
        diag = getattr(self.session, "diagnostics", None)
        if fresh and diag is not None and isinstance(getattr(timer, "trace", None), int):
            now = time.monotonic()
            diag.emit("ui_pickup", scene=step.stage_label, trace=timer.trace,
                      mailbox_ms=round((now-published)*1000),
                      since_request_ms=round((now-timer.created)*1000))
        if progress or screenshot:
            # Keep the planner's mailbox and cached response untouched. An
            # error or draft may arrive with no change to the game image.
            step = replace(step, request_timer=progress or timer)
            step.screenshot_status = screenshot
        return step

    def _publish(self, step: LiveStep) -> None:
        diag = getattr(self.session, "diagnostics", None)
        if diag is not None:
            diag.emit("publish", scene=step.stage_label, source=step.source,
                      message=step.summary, squad=step.squad, steps=step.rotation_steps,
                      progress=step.combat_progress_text, automation=step.automation_status)
        if step.in_combat and step.snapshot is not None:
            cue = (step.snapshot.active_slot, tuple(
                (s["name"].split(" ")[0], s["action"]) for s in step.rotation_steps if isinstance(s, dict)
            ))
            if cue != self._cue and time.monotonic() - self._last_cue_log >= 1:
                print(f"[combat] slot={cue[0]} steps={cue[1]}", flush=True)
                self._cue = cue
                self._last_cue_log = time.monotonic()
        elif self._cue is not None:
            self._cue = None
            print("[combat] paused", flush=True)
        with self._lock:
            self._latest_step = step
            self._published_at = time.monotonic()
            self._latest_seq += 1

    def _next_interval(self, now):
        # Never queue extra frames while the previous one is still processing.
        auto = getattr(self.session, "auto", None)
        if now < self._combat_until and auto and auto.requested:
            return min(self.interval_s, .050)
        return self.interval_s

    def _accept_frame(self, stamp, now):
        # A WGC callback may queue a frame while a prior one is in analysis.
        # It cannot confirm an action sent after the callback.
        reason = None
        auto = getattr(self.session, "auto", None)
        action = getattr(auto, "last_action", None)
        if not math.isfinite(stamp) or stamp > now:
            reason = "invalid_time"
        elif self._last_capture is not None and stamp <= self._last_capture:
            reason = "out_of_order"
        elif isinstance(action, tuple) and stamp * 1000 <= action[2]:
            reason = "before_action"
        elif getattr(auto, "enabled", False) and now - stamp >= .32:
            reason = "expired"
        if reason:
            log = getattr(self.session, "diagnostics", None)
            if log is not None:
                log.emit("capture_discard", reason=reason,
                         age_ms=round((now-stamp)*1000) if math.isfinite(stamp) else None)
            return False
        self._last_capture = stamp
        return True

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            t0 = time.monotonic()
            try:
                img, _metrics = self.grabber.grab()
                status = getattr(self.grabber, "last_status", "")
                if status != "waiting_frame" and status != self.capture_status:
                    self.capture_status = status
                    diag = getattr(self.session, "diagnostics", None)
                    if diag is not None:
                        diag.emit("capture", status=status, backend=getattr(_metrics, "backend", ""),
                                  reason=getattr(self.grabber, "capture_error", ""))
                    messages = {
                        "access_denied": "读图被拒绝 · 请检查 Windows 窗口捕获权限和 windows-capture",
                        "capture_failed": "未取得游戏画面 · 正在重连",
                        "black_frame": "游戏画面全黑 · 正在重连",
                        "minimized": "原神已最小化 · 提示暂停",
                        "not_found": "等待原神窗口",
                        "ok": "已连接游戏窗口 · 正在识别",
                    }
                    if status in messages:
                        print(f"[capture] {status} {getattr(_metrics, 'backend', '')} "
                              f"{getattr(self.grabber, 'capture_error', '')}", flush=True)
                        self._publish(LiveStep(False, "planning", messages[status], source="gate"))
                stamp = getattr(_metrics, "captured_at", None)
                timed = isinstance(stamp, (int, float))
                if img is not None and timed and not self._accept_frame(stamp, time.monotonic()):
                    img = None
                if img is not None:
                    self.frames_processed += 1
                    handoff = self.inventory.observe(img, stamp if timed else t0) if self.inventory else None
                    step = handoff
                    if handoff is None:
                        step = self.session.step(img, now_ms=stamp*1000) if timed else self.session.step(img)
                        if self.party_flow is not None:
                            step = self.party_flow.observe(img, stamp if timed else t0, step)
                        if self.inventory:
                            step = self.inventory.result_notice(step, t0)
                    if step is not None:
                        self._combat_until = t0 + .5 if step.in_combat else 0.
                        self._publish(step)
                    if self.recorder is not None and handoff is None:
                        self.recorder.observe(img, step, self.session)
                else:
                    if self.inventory and status not in ("ok","waiting_frame"):
                        self.inventory.cancel()
                    if status == "not_found" and self.frames_processed:
                        self.recorder = None
                    gap = getattr(self.session, "world_capture_gap", None)
                    if gap:
                        gap(time.monotonic(), lost=status not in ("ok", "waiting_frame"))
                # Ensure 75s idle RAM release fires even when the game is minimized/closed
                maybe_release = getattr(self.session, "maybe_release_idle", None)
                if callable(maybe_release):
                    maybe_release()
            except Exception as exc:
                if self.inventory:
                    self.inventory.cancel()
                gap = getattr(self.session, "world_capture_gap", None)
                if gap:
                    gap(time.monotonic(), lost=True)
                diag = getattr(self.session, "diagnostics", None)
                if diag is not None:
                    import traceback
                    trace = traceback.extract_tb(exc.__traceback__, limit=-8)
                    diag.emit("runtime_error", reason=type(exc).__name__, message=str(exc)[:120],
                              frames=[f"{row.name}@{row.lineno}" for row in trace])
                if self.on_error is not None:
                    self.on_error(exc)
            elapsed = time.monotonic() - t0
            sleep_s = max(0.005, self._next_interval(t0) - elapsed)
            self._stop_event.wait(sleep_s)
