"""Immutable overlay state bridge with dirty-signature deduplication for ``Pojun-Genshin-Assistant``.

Decouples ``live_session.py`` from the anti-aliased ``overlay_v2.py`` renderer:
- Foreground ``OverlayFrameState.display`` carries ONLY the current screen / act
  actionable decision (strictly capped to readable lines; default 5 lines).
- Background ``global_plan`` is cached separately inside the bridge and NEVER
  leaked into the collapsed foreground payload or signature.
- Real-time inference progress formats consistently as ``AI 推理中 X.Xs…`` with
  configurable tick quantization (default ``0.1s``) to prevent 60fps repaint storms.
- Theme state toggles cleanly between ``Theme A (frosted_minimal)`` and
  ``Theme B (genshin_gold)`` with deterministic immutable snapshots.
- Zero fake fallback text: when inference fails, ``error_message`` surfaces verbatim.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Callable, Dict, Optional, Tuple

# ---------------------------------------------------------------------------
# Enums & Constants
# ---------------------------------------------------------------------------

DEFAULT_MAX_DISPLAY_LINES: int = 5
DEFAULT_PROGRESS_QUANTUM_S: float = 0.1


class OverlayTheme(str, Enum):
    """Supported anti-aliased overlay themes."""

    FROSTED_MINIMAL = "frosted_minimal"  # Theme A: Frosted minimal pill
    GENSHIN_GOLD = "genshin_gold"        # Theme B: Genshin native obsidian-gold card


class InferencePhase(str, Enum):
    """Real-time LLM / vision inference lifecycle."""

    IDLE = "idle"
    RUNNING = "running"
    READY = "ready"
    ERROR = "error"


# ---------------------------------------------------------------------------
# Immutable Data Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DisplayPayload:
    """Foreground-only decision payload shown in the collapsed 4-5 line overlay."""

    title: str
    lines: Tuple[str, ...] = ()
    scene_label: str = ""
    act_label: str = ""

    @classmethod
    def from_raw(
        cls,
        *,
        title: str = "",
        lines: Any = (),
        scene_label: str = "",
        act_label: str = "",
        max_lines: int = DEFAULT_MAX_DISPLAY_LINES,
    ) -> "DisplayPayload":
        clean_title = str(title).strip()
        if isinstance(lines, str):
            raw_lines = [ln.strip() for ln in lines.splitlines() if ln.strip()]
        else:
            raw_lines = [str(ln).strip() for ln in lines if str(ln).strip()]
        capped = tuple(raw_lines[: max(1, max_lines)])
        return cls(
            title=clean_title,
            lines=capped,
            scene_label=str(scene_label).strip(),
            act_label=str(act_label).strip(),
        )


@dataclass(frozen=True)
class InferenceProgress:
    """Immutable snapshot of current inference progress."""

    phase: InferencePhase = InferencePhase.IDLE
    elapsed_s: float = 0.0
    label: str = ""
    error_message: str = ""

    @classmethod
    def running(
        cls,
        elapsed_s: float,
        quantum_s: float = DEFAULT_PROGRESS_QUANTUM_S,
    ) -> "InferenceProgress":
        q = max(0.05, float(quantum_s))
        clamped = max(0.0, float(elapsed_s))
        quantized = round(int(clamped / q) * q, 3)
        return cls(
            phase=InferencePhase.RUNNING,
            elapsed_s=quantized,
            label=f"AI 推理中 {quantized:.1f}s…",
            error_message="",
        )

    @classmethod
    def error(cls, message: str, elapsed_s: float = 0.0) -> "InferenceProgress":
        # Surface the real error message verbatim — never replace with fake fallbacks
        return cls(
            phase=InferencePhase.ERROR,
            elapsed_s=max(0.0, round(float(elapsed_s), 3)),
            label="推理失败",
            error_message=str(message).strip(),
        )

    @classmethod
    def ready(cls, elapsed_s: float = 0.0) -> "InferenceProgress":
        return cls(
            phase=InferencePhase.READY,
            elapsed_s=max(0.0, round(float(elapsed_s), 3)),
            label="",
            error_message="",
        )


@dataclass(frozen=True)
class OverlayFrameState:
    """Immutable render frame snapshot consumed by ``overlay_v2.py``.

    ``dirty_signature`` hashes ONLY visually relevant fields so background
    ``global_plan`` cache updates do NOT trigger redundant repaints while
    ``expanded=False``.
    """

    theme: OverlayTheme
    display: DisplayPayload
    inference: InferenceProgress
    expanded: bool
    has_global_plan: bool
    global_plan_version: int
    nav_state: str
    nav_reason: str
    dry_run: bool
    dirty_signature: str
    revision: int
    generated_at_monotonic: float

    def to_render_dict(self) -> Dict[str, Any]:
        """Minimal JSON-safe view for diagnostics or renderer binding."""
        return {
            "theme": self.theme.value,
            "display": {
                "title": self.display.title,
                "lines": list(self.display.lines),
                "scene_label": self.display.scene_label,
                "act_label": self.display.act_label,
            },
            "inference": {
                "phase": self.inference.phase.value,
                "elapsed_s": self.inference.elapsed_s,
                "label": self.inference.label,
                "error_message": self.inference.error_message,
            },
            "expanded": self.expanded,
            "has_global_plan": self.has_global_plan,
            "global_plan_version": self.global_plan_version,
            "nav_state": self.nav_state,
            "nav_reason": self.nav_reason,
            "dry_run": self.dry_run,
            "dirty_signature": self.dirty_signature,
            "revision": self.revision,
        }


# ---------------------------------------------------------------------------
# Signature Helper
# ---------------------------------------------------------------------------

def compute_dirty_signature(
    *,
    theme: OverlayTheme,
    display: DisplayPayload,
    inference: InferenceProgress,
    expanded: bool,
    has_global_plan: bool,
    global_plan_version: int,
    nav_state: str,
    nav_reason: str,
    dry_run: bool,
) -> str:
    """Compute a deterministic SHA-256 prefix over visible render inputs."""
    canonical = {
        "theme": theme.value,
        "title": display.title,
        "lines": list(display.lines),
        "scene": display.scene_label,
        "act": display.act_label,
        "inf_phase": inference.phase.value,
        "inf_label": inference.label,
        "inf_err": inference.error_message,
        "expanded": expanded,
        "has_plan": has_global_plan,
        # Only invalidate foreground repaint on global_plan updates when expanded
        "plan_ver": global_plan_version if expanded else 0,
        "nav_state": nav_state,
        "nav_reason": nav_reason,
        "dry_run": dry_run,
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Thread-Safe Bridge
# ---------------------------------------------------------------------------

class OverlayStateBridge:
    """Produces deduplicated immutable ``OverlayFrameState`` snapshots for ``overlay_v2.py``."""

    def __init__(
        self,
        *,
        initial_theme: OverlayTheme = OverlayTheme.GENSHIN_GOLD,
        max_display_lines: int = DEFAULT_MAX_DISPLAY_LINES,
        progress_quantum_s: float = DEFAULT_PROGRESS_QUANTUM_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lock = threading.RLock()
        self._clock = clock
        self._max_display_lines = max(1, int(max_display_lines))
        self._progress_quantum_s = max(0.05, float(progress_quantum_s))

        self._theme: OverlayTheme = initial_theme
        self._display: DisplayPayload = DisplayPayload(title="")
        self._global_plan_cache: Optional[Any] = None
        self._global_plan_version: int = 0
        self._expanded: bool = False

        self._inference_start_ts: Optional[float] = None
        self._inference: InferenceProgress = InferenceProgress()

        self._nav_state: str = "IDLE"
        self._nav_reason: str = ""
        self._dry_run: bool = True

        self._last_signature: str = ""
        self._last_delivered_signature: str = ""
        self._revision: int = 0
        self._current_state: OverlayFrameState = self._rebuild_if_dirty_locked(force=True)

    # ---- State Mutators (called by live_session.py / UI events) ----

    def apply_session_output(
        self,
        *,
        display: Optional[Dict[str, Any]] = None,
        global_plan: Optional[Any] = None,
    ) -> OverlayFrameState:
        """Accept dual-layer output from ``live_session.py``.

        ``display`` updates the foreground pill/card immediately.
        ``global_plan`` is stored strictly in background cache and only triggers a
        foreground dirty state if ``expanded=True`` (or ``has_global_plan`` flips).
        """
        with self._lock:
            if display is not None:
                self._display = DisplayPayload.from_raw(
                    title=display.get("title", ""),
                    lines=display.get("lines", ()),
                    scene_label=display.get("scene_label", ""),
                    act_label=display.get("act_label", ""),
                    max_lines=self._max_display_lines,
                )
            if global_plan is not None:
                self._global_plan_cache = global_plan
                self._global_plan_version += 1
            return self._rebuild_if_dirty_locked()

    def get_global_plan(self) -> Optional[Any]:
        """Return cached background ``global_plan`` (for expanded view only)."""
        with self._lock:
            return self._global_plan_cache

    def start_inference(self) -> OverlayFrameState:
        """Mark the start of a live inference request."""
        with self._lock:
            self._inference_start_ts = self._clock()
            self._inference = InferenceProgress.running(
                0.0, quantum_s=self._progress_quantum_s
            )
            return self._rebuild_if_dirty_locked()

    def tick_inference(self) -> OverlayFrameState:
        """Advance ``AI 推理中 X.Xs…`` using quantized elapsed time."""
        with self._lock:
            if (
                self._inference.phase != InferencePhase.RUNNING
                or self._inference_start_ts is None
            ):
                return self._current_state
            elapsed = self._clock() - self._inference_start_ts
            self._inference = InferenceProgress.running(
                elapsed, quantum_s=self._progress_quantum_s
            )
            return self._rebuild_if_dirty_locked()

    def finish_inference(self) -> OverlayFrameState:
        """Mark inference completed successfully."""
        with self._lock:
            elapsed = (
                self._clock() - self._inference_start_ts
                if self._inference_start_ts is not None
                else 0.0
            )
            self._inference_start_ts = None
            self._inference = InferenceProgress.ready(elapsed_s=elapsed)
            return self._rebuild_if_dirty_locked()

    def fail_inference(self, error_message: str) -> OverlayFrameState:
        """Record a real inference error without substituting fake recommendations."""
        with self._lock:
            elapsed = (
                self._clock() - self._inference_start_ts
                if self._inference_start_ts is not None
                else 0.0
            )
            self._inference_start_ts = None
            self._inference = InferenceProgress.error(error_message, elapsed_s=elapsed)
            return self._rebuild_if_dirty_locked()

    def set_theme(self, theme: OverlayTheme | str) -> OverlayFrameState:
        """Switch between ``frosted_minimal`` (Theme A) and ``genshin_gold`` (Theme B)."""
        resolved = theme if isinstance(theme, OverlayTheme) else OverlayTheme(theme)
        with self._lock:
            self._theme = resolved
            return self._rebuild_if_dirty_locked()

    def toggle_theme(self) -> OverlayFrameState:
        """Cycle between Theme A (``frosted_minimal``) and Theme B (``genshin_gold``)."""
        with self._lock:
            next_theme = (
                OverlayTheme.GENSHIN_GOLD
                if self._theme == OverlayTheme.FROSTED_MINIMAL
                else OverlayTheme.FROSTED_MINIMAL
            )
            self._theme = next_theme
            return self._rebuild_if_dirty_locked()

    def set_expanded(self, expanded: bool) -> OverlayFrameState:
        """Toggle expanded view (exposes cached ``global_plan`` when True)."""
        with self._lock:
            self._expanded = bool(expanded)
            return self._rebuild_if_dirty_locked()

    def set_navigator_status(
        self,
        *,
        state: str,
        reason: str = "",
        dry_run: Optional[bool] = None,
    ) -> OverlayFrameState:
        """Update read-only ``auto_navigator`` status shown in the overlay."""
        with self._lock:
            self._nav_state = str(state).strip()
            self._nav_reason = str(reason).strip()
            if dry_run is not None:
                self._dry_run = bool(dry_run)
            return self._rebuild_if_dirty_locked()

    # ---- Snapshot Reads & Dirty Deduplication ----

    def snapshot(self) -> OverlayFrameState:
        """Return the current immutable ``OverlayFrameState`` (ticks inference if running)."""
        with self._lock:
            if (
                self._inference.phase == InferencePhase.RUNNING
                and self._inference_start_ts is not None
            ):
                elapsed = self._clock() - self._inference_start_ts
                self._inference = InferenceProgress.running(
                    elapsed, quantum_s=self._progress_quantum_s
                )
                self._rebuild_if_dirty_locked()
            return self._current_state

    def consume_if_dirty(self) -> Optional[OverlayFrameState]:
        """Return a new snapshot ONLY when the visual dirty signature changed.

        Intended for the ``overlay_v2.py`` render loop: returning ``None`` means
        skip repainting this frame.
        """
        with self._lock:
            snap = self.snapshot()
            if snap.dirty_signature == self._last_delivered_signature:
                return None
            self._last_delivered_signature = snap.dirty_signature
            return snap

    def _rebuild_if_dirty_locked(self, force: bool = False) -> OverlayFrameState:
        has_plan = self._global_plan_cache is not None
        sig = compute_dirty_signature(
            theme=self._theme,
            display=self._display,
            inference=self._inference,
            expanded=self._expanded,
            has_global_plan=has_plan,
            global_plan_version=self._global_plan_version,
            nav_state=self._nav_state,
            nav_reason=self._nav_reason,
            dry_run=self._dry_run,
        )
        if not force and sig == self._last_signature:
            return self._current_state

        self._last_signature = sig
        self._revision += 1
        self._current_state = OverlayFrameState(
            theme=self._theme,
            display=self._display,
            inference=self._inference,
            expanded=self._expanded,
            has_global_plan=has_plan,
            global_plan_version=self._global_plan_version,
            nav_state=self._nav_state,
            nav_reason=self._nav_reason,
            dry_run=self._dry_run,
            dirty_signature=sig,
            revision=self._revision,
            generated_at_monotonic=self._clock(),
        )
        return self._current_state
