"""Local, best-effort live diagnostics. Raw frames and credentials are excluded."""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

from ...core.logging_setup import redact_text
from ...diagnostic_settings import read_log_level


_SECRET = re.compile(r"uid|token|api[_-]?key|authorization|credential|cookie|password|secret|session[_-]?id", re.I)
_MEDIA = re.compile(r"^(?:raw_)?(?:image|frame|screenshot|pix(?:el)?s|bitmap|base64|bgra|rgb)(?:_?(?:data|bytes|b64|base64|buffer|url|path|jpeg|png))?$", re.I)
_ASSIGNMENT = re.compile(
    r"""(?i)((?:uid|token|api[_-]?key|authorization|cookie|password|secret)["']?\s*[:=：]\s*["']?)(?:bearer\s+)?[^"'\s,;&]+"""
)
_UID = re.compile(r"(?<!\d)\d{6,12}(?!\d)")
_LOCK = threading.Lock()


def _text(value: str) -> str:
    value = value[:4096]
    if "data:image/" in value.lower() or re.search(r"[A-Za-z0-9+/=_-]{256,}", value):
        return "[omitted]"
    return _UID.sub("***", _ASSIGNMENT.sub(r"\1***", redact_text(value)))[:1024]


def _clean(value: Any, depth: int = 0, budget=None) -> Any:
    if budget is None:
        budget = [768]
    budget[0] -= 1
    if depth > 6 or budget[0] < 0:
        return "[omitted]"
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if not isinstance(key, (str, int)):
                continue
            name = _text(str(key))
            if _SECRET.search(name.lower().replace("guide", "")):
                result[name] = "***"
            elif name in ("active_hp", "active_hp_max") and type(item) is int and 0 <= item < 1_000_000:
                result[name] = item
            elif not _MEDIA.fullmatch(name):
                result[name] = _clean(item, depth + 1, budget)
            if len(result) >= 100 or budget[0] <= 0:
                break
        return result
    if isinstance(value, (list, tuple)):
        return [_clean(item, depth + 1, budget) for item in value[:64] if budget[0] > 0]
    if isinstance(value, str):
        return _text(value)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and math.isfinite(value):
        return "***" if 100_000 <= abs(value) < 1_000_000_000_000 else value
    # Never use str/repr on images, binary buffers, or arbitrary app objects.
    return "[omitted]"


_DAY_BYTES = 32 * 1024 * 1024
_FULL_DAY_BYTES = 256 * 1024 * 1024
_FULL_RESERVE = 16 * 1024 * 1024
_LINE_BYTES = 32 * 1024
_DETAIL_ONLY = {"capture_discard", "combat_telemetry", "combat_checks", "combat_micro", "enemy_tracker",
                "battle_meter", "party_check", "condition_block", "battle_transition"}
_ESSENTIAL = {"decision", "rotation", "rotation_adjust", "rotation_restored", "combat_round",
              "combat_review_applied", "skill_confirmed", "challenge_miss", "capture",
              "pause", "manual_start", "manual_result", "manual_reject", "manual_keep",
              "manual_discard", "manual_guide", "team_slots", "combat_bind", "battle_ocr",
              "account_sync", "combat_review", "combat_review_ready", "rotation_simulation"}
_INTERVALS = {"capture_discard": .5, "combat_telemetry": .5, "enemy_tracker": .5, "combat_checks": .5,
              "combat_micro": .25, "condition_block": .5, "battle_meter": .5,
              "party_check": .5, "scene": .25}


def _essential(event, fields):
    if event == "publish":
        return fields.get("scene") != "战斗中"
    return (event in _ESSENTIAL or event.startswith(("auto_", "party_flow_"))
            or "error" in event or "fail" in event)


def _select_fields(level, event, fields):
    if level in ("detailed", "full"):
        return fields
    if event == "battle_ocr":
        # RotationMemory.paused_plan replays the last battle and published party.
        facts = fields.get("facts")
        if isinstance(facts, dict):
            keep = ("act", "title", "advantage", "enemies", "enemy_level", "enemy_state", "star_seconds", "objective", "stage_effect",
                    "star_challenge","blessing_level","blessing_levels","blessing_effect")
            fields["facts"] = {k: facts[k] for k in keep if k in facts}
    if event == "publish":
        fields.pop("steps", None)
    if event in ("recognized", "event_ocr", "partner", "partial", "incomplete"):
        fields.pop("facts", None)
        fields.pop("readings", None)
    return fields


class LiveDiagnostics:
    """Bounded daily JSONL; synchronous for offline callers, queued in the live HUD."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._settings = self.directory / "settings.json"
        self.level = read_log_level(self._settings)
        self._next_refresh = 0.
        self._refresh_pending = False
        self._recent: OrderedDict[bytes, float] = OrderedDict()
        self._last_state = {}
        self._next_event = {}
        self._next_sample = 0.
        self._gate = threading.Lock()
        self._writer = None
        self._closed = False
        self._dropped = 0
        self._quota_reached = {}
        self._published_team = None
        self._normal = threading.BoundedSemaphore(192)
        self._reserved = threading.BoundedSemaphore(64)

    def async_writes(self):
        from concurrent.futures import ThreadPoolExecutor
        with self._gate:
            if not self._closed and self._writer is None:
                self._writer = ThreadPoolExecutor(1, thread_name_prefix="hud-diagnostics")

    def close(self):
        """Drain accepted events at shutdown, outside the capture loop."""
        with self._gate:
            self._closed = True
            writer = self._writer
        if writer is not None:
            writer.shutdown(wait=True)

    def _refresh(self):
        try:
            self.level = read_log_level(self._settings)
        finally:
            self._refresh_pending = False

    def _check_settings(self, now):
        if now >= self._next_refresh and not self._refresh_pending:
            self._next_refresh = now + 1.
            if self._writer is None:
                self._refresh()
            else:
                try:
                    self._refresh_pending = True
                    self._writer.submit(self._refresh)
                except RuntimeError:
                    self._refresh_pending = False

    def _at_quota(self, level):
        # Separate cutoffs let the user switch to full after a regular day fills up.
        full_day = self._quota_reached.get(level == "full")
        return full_day is not None and full_day == datetime.now().date()

    def is_full(self) -> bool:
        """Check before building per-frame HUD fields; no frame pixels are required."""
        with self._gate:
            if self._closed:
                return False
            self._check_settings(time.monotonic())
            return self.level == "full" and not self._at_quota("full")

    def should_sample(self, event="combat_telemetry") -> bool:
        """Reserve a sample before building a potentially expensive HUD snapshot."""
        now = time.monotonic()
        with self._gate:
            if self._closed or event != "combat_telemetry":
                return False
            self._check_settings(now)
            level = self.level
            if level not in ("detailed", "full") or now < self._next_sample or self._at_quota(level):
                return False
            self._next_sample = now + (.25 if level == "full" else _INTERVALS[event])
            return True

    def emit(self, event: str, **fields: Any) -> None:
        if not isinstance(event, str):
            return
        now = time.monotonic()
        important = _essential(event, fields)
        with self._gate:
            if self._closed:
                return
            self._check_settings(now)
            level = self.level
            if (level != "full" and event == "combat_frame"
                    or level not in ("detailed", "full") and event in _DETAIL_ONLY
                    or level == "compact" and not important and event != "publish"):
                return
            combat_publish = event == "publish" and not important
            if combat_publish:
                squad = fields.get("squad")
                team = tuple(squad[:4]) if isinstance(squad, (list, tuple)) else ()
                important = team != self._published_team
                self._published_team = team
            elif event == "publish":
                self._published_team = None
            if not important and self._at_quota(level):
                return
            rate_key = "combat_publish" if combat_publish else event
            interval = 0.
            if level != "full":
                interval = ({"compact": 2., "standard": 1., "detailed": .5}[level]
                            if rate_key == "combat_publish" else _INTERVALS.get(event, 0.))
            if interval:
                if not important and now < self._next_event.get(rate_key, -math.inf):
                    return
                self._next_event[rate_key] = now + interval
            if self._writer is not None:
                slot = self._normal
                if not slot.acquire(blocking=False):
                    slot = self._reserved
                    if not important or not slot.acquire(blocking=False):
                        self._dropped += 1
                        return
                if self._dropped:
                    fields["queue_dropped"] = self._dropped
                    self._dropped = 0
                try:
                    future = self._writer.submit(self._write, event, fields, level, important, now,
                                                 datetime.now().astimezone())
                    future.add_done_callback(lambda _: slot.release())
                except RuntimeError:
                    slot.release()
                return
        self._write(event, fields, level, important, now, datetime.now().astimezone())

    def _write(self, event, fields, level, important, now, stamp):
        try:
            record = _clean(_select_fields(level, event, fields))
            record.update(event=_text(event), pid=os.getpid(), log_level=level)
            signature = None
            state_event = level != "full" and event in ("battle_ocr", "publish")
            if level != "full" and (state_event or (not important and event != "combat_telemetry")):
                encoded = json.dumps({k: v for k, v in record.items() if k != "elapsed_ms"},
                                     sort_keys=True, ensure_ascii=False)
                signature = hashlib.blake2s(encoded.encode("utf-8"), digest_size=16).digest()
            record.update(timestamp=stamp.isoformat(timespec="milliseconds"),
                          ts_ms=int(stamp.timestamp() * 1000))
            line = (json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
            if len(line) > _LINE_BYTES:
                record["truncated"] = True
                for key in sorted(record, key=lambda k: len(json.dumps(record[k])), reverse=True):
                    if key in {"timestamp", "ts_ms", "pid", "event", "log_level", "truncated"}:
                        continue
                    record[key] = "[omitted]"
                    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
                    if len(line) <= _LINE_BYTES:
                        break
            with _LOCK:
                if state_event:
                    previous, last = self._last_state.get(event, (None, -math.inf))
                    if previous == signature and now - last < 5.:
                        return
                elif signature is not None and now - self._recent.get(signature, -math.inf) < 5.:
                    return
                folder = self.directory
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f"{stamp.date()}.jsonl"
                if level == "full":
                    limit = _FULL_DAY_BYTES if important else _FULL_DAY_BYTES - _FULL_RESERVE
                else:
                    limit = _DAY_BYTES if important else _DAY_BYTES * 3 // 4
                with path.open("ab") as log:
                    if log.tell() + len(line) > limit:
                        if not important:
                            self._quota_reached[level == "full"] = stamp.date()
                        return
                    log.write(line)
                if state_event:
                    self._last_state[event] = signature, now
                elif signature is not None:
                    self._recent[signature] = now
                    self._recent.move_to_end(signature)
                    if len(self._recent) > 256:
                        self._recent.popitem(last=False)
                if event == "combat_frame":
                    return
                tmp = folder / f".latest-{os.getpid()}.tmp"
                tmp.write_bytes(line)
                tmp.replace(folder / "latest.json")
        except Exception:
            # Bad payloads or a full disk must not interrupt combat.
            return
