"""Declarative 8-state mutual-exclusion SceneGate with debounce & dhash64 skip.

States (priority descending):
  run_confirm_modal (1000) -> forbid_card_ocr = True
  arcana_challenge   (850) -> forbid_card_ocr = True
  summary            (800) -> forbid_card_ocr = True
  stage_card_select  (700) -> forbid_card_ocr = False
  team_setup         (600) -> forbid_card_ocr = True
  difficulty_select  (500) -> forbid_card_ocr = True
  combat             (400) -> forbid_card_ocr = True
  unknown              (0) -> forbid_card_ocr = True
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from PIL import Image

DEFAULT_SCENE_CONFIG_RELPATH = "assets/recognition/theater_recognition.json"
DEFAULT_UNKNOWN_LABEL_ZH = "未知画面"


def default_config_path(relpath: str | Path | None = None) -> Path:
    target = Path(relpath) if relpath is not None else Path(DEFAULT_SCENE_CONFIG_RELPATH)
    if target.is_absolute():
        return target
    return Path(__file__).resolve().parents[2] / target


@dataclass(frozen=True)
class SceneGateConfig:
    """Explicit SceneGate configuration injected by a game plugin or caller."""

    config_path: str | Path | None = None
    default_config_relpath: str = DEFAULT_SCENE_CONFIG_RELPATH
    unknown_label_zh: str = DEFAULT_UNKNOWN_LABEL_ZH
    debounce_frames: int | None = None
    static_threshold: int | None = None
    rules: tuple["SceneRule", ...] | None = None


def compute_dhash64(image: Image.Image) -> int:
    """Compute a 64-bit MSB-first difference hash for fast static-frame detection."""
    small = image.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.int16)
    diff = (arr[:, :-1] > arr[:, 1:]).reshape(-1)
    bits = 0
    for idx in np.flatnonzero(diff):
        bits |= 1 << (63 - int(idx))
    return bits


def hamming_distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


@dataclass(frozen=True)
class SceneRule:
    id: str
    priority: int
    label_zh: str
    forbid_card_ocr: bool
    header_keywords: tuple[str, ...] = ()
    banner_keywords: tuple[str, ...] = ()
    mode_keywords: tuple[str, ...] = ()
    weak_header_hints: tuple[str, ...] = ()


@dataclass
class GateDecision:
    state: str
    label_zh: str
    priority: int
    forbid_card_ocr: bool
    changed: bool
    skipped_static: bool
    debounced: bool
    raw_header: str
    residual_cleared: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


class SceneGate:
    """Mutual-exclusion scene state machine loaded from declarative JSON."""

    def __init__(
        self,
        config_path: str | Path | None = None,
        *,
        config: SceneGateConfig | None = None,
        rules: Sequence[SceneRule] | None = None,
        debounce_frames: int | None = None,
        static_threshold: int | None = None,
        unknown_label_zh: str | None = None,
    ) -> None:
        cfg_rel = config.default_config_relpath if config is not None else DEFAULT_SCENE_CONFIG_RELPATH
        resolved_unknown_label = (
            unknown_label_zh
            if unknown_label_zh is not None
            else (config.unknown_label_zh if config is not None else DEFAULT_UNKNOWN_LABEL_ZH)
        )
        explicit_rules = rules if rules is not None else (config.rules if config is not None else None)
        explicit_path = config_path if config_path is not None else (config.config_path if config is not None else None)

        raw: dict[str, Any] = {}
        if explicit_rules is not None:
            self.config_path: Path | None = Path(explicit_path) if explicit_path else None
            loaded_rules = list(explicit_rules)
        else:
            self.config_path = Path(explicit_path) if explicit_path else default_config_path(cfg_rel)
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            loaded_rules = []
            for entry in raw.get("states", []):
                loaded_rules.append(
                    SceneRule(
                        id=str(entry["id"]),
                        priority=int(entry.get("priority", 0)),
                        label_zh=str(entry.get("label_zh", entry["id"])),
                        forbid_card_ocr=bool(entry.get("forbid_card_ocr", True)),
                        header_keywords=tuple(entry.get("header_keywords", ())),
                        banner_keywords=tuple(entry.get("banner_keywords", ())),
                        mode_keywords=tuple(entry.get("mode_keywords", ())),
                        weak_header_hints=tuple(entry.get("weak_header_hints", ())),
                    )
                )

        if debounce_frames is not None:
            resolved_debounce = debounce_frames
        elif config is not None and config.debounce_frames is not None:
            resolved_debounce = config.debounce_frames
        else:
            resolved_debounce = raw.get("debounce_frames", 2)

        if static_threshold is not None:
            resolved_static = static_threshold
        elif config is not None and config.static_threshold is not None:
            resolved_static = config.static_threshold
        else:
            resolved_static = raw.get("dhash64_static_threshold", 2)

        self.debounce_frames = max(1, int(resolved_debounce))
        self.static_threshold = max(0, int(resolved_static))
        self.unknown_label_zh = resolved_unknown_label

        loaded_rules.sort(key=lambda r: r.priority, reverse=True)
        self._by_id = {r.id: r for r in loaded_rules}
        if "unknown" not in self._by_id:
            fallback = SceneRule(
                id="unknown",
                priority=0,
                label_zh=self.unknown_label_zh,
                forbid_card_ocr=True,
            )
            loaded_rules.append(fallback)
            self._by_id["unknown"] = fallback
        self.rules: tuple[SceneRule, ...] = tuple(loaded_rules)

        self.current_state: str = "unknown"
        self._pending_state: str = "unknown"
        self._pending_count: int = 0
        self._last_hash: int | None = None
        self.residual_context: dict[str, Any] = {}

    def classify_raw(
        self,
        header_text: str,
        modal_text: str = "",
        *,
        in_combat: bool = False,
    ) -> SceneRule:
        combined = f"{header_text} {modal_text}"
        # Hard priority check: evaluate rules from highest priority to lowest
        for rule in self.rules:
            sid = rule.id
            if sid == "run_confirm_modal":
                if any(k in combined for k in rule.banner_keywords):
                    return rule
                if any(k in modal_text for k in rule.mode_keywords) and any(
                    k in header_text for k in rule.weak_header_hints
                ):
                    return rule
            elif sid == "team_setup":
                if any(k in header_text for k in rule.header_keywords):
                    return rule
                if any(k in header_text for k in rule.weak_header_hints):
                    return rule
            elif sid == "difficulty_select":
                if any(k in header_text for k in rule.header_keywords):
                    return rule
                if any(k in modal_text for k in rule.mode_keywords):
                    return rule
            elif sid == "combat":
                if in_combat:
                    return rule
            elif sid in ("arcana_challenge", "summary", "stage_card_select"):
                if any(k in header_text for k in rule.header_keywords):
                    return rule
            elif sid != "unknown":
                if rule.banner_keywords and any(k in combined for k in rule.banner_keywords):
                    return rule
                if rule.header_keywords and any(k in header_text for k in rule.header_keywords):
                    return rule
                if rule.mode_keywords and any(k in modal_text for k in rule.mode_keywords):
                    return rule
        return self._by_id.get("unknown", self.rules[-1])

    def is_static_frame(self, frame: Image.Image) -> tuple[bool, int]:
        h = compute_dhash64(frame)
        if self._last_hash is None:
            self._last_hash = h
            return False, h
        dist = hamming_distance(self._last_hash, h)
        if dist <= self.static_threshold:
            return True, h
        self._last_hash = h
        return False, h

    def evaluate(
        self,
        header_text: str,
        modal_text: str = "",
        *,
        in_combat: bool = False,
        force: bool = False,
    ) -> GateDecision:
        rule = self.classify_raw(header_text, modal_text, in_combat=in_combat)
        candidate = rule.id

        if force:
            changed = candidate != self.current_state
            cleared = False
            if changed:
                self.residual_context.clear()
                cleared = True
            self.current_state = candidate
            self._pending_state = candidate
            self._pending_count = 0
            return GateDecision(
                state=rule.id,
                label_zh=rule.label_zh,
                priority=rule.priority,
                forbid_card_ocr=rule.forbid_card_ocr,
                changed=changed,
                skipped_static=False,
                debounced=False,
                raw_header=header_text,
                residual_cleared=cleared,
            )

        if candidate == self.current_state:
            self._pending_state = candidate
            self._pending_count = 0
            return GateDecision(
                state=rule.id,
                label_zh=rule.label_zh,
                priority=rule.priority,
                forbid_card_ocr=rule.forbid_card_ocr,
                changed=False,
                skipped_static=False,
                debounced=False,
                raw_header=header_text,
            )

        if candidate == self._pending_state:
            self._pending_count += 1
        else:
            self._pending_state = candidate
            self._pending_count = 1

        if self._pending_count < self.debounce_frames:
            cur = self._by_id.get(self.current_state, self._by_id.get("unknown", self.rules[-1]))
            return GateDecision(
                state=cur.id,
                label_zh=cur.label_zh,
                priority=cur.priority,
                forbid_card_ocr=cur.forbid_card_ocr,
                changed=False,
                skipped_static=False,
                debounced=True,
                raw_header=header_text,
            )

        # Confirmed transition -> clear residual context!
        self.residual_context.clear()
        self.current_state = candidate
        self._pending_count = 0
        return GateDecision(
            state=rule.id,
            label_zh=rule.label_zh,
            priority=rule.priority,
            forbid_card_ocr=rule.forbid_card_ocr,
            changed=True,
            skipped_static=False,
            debounced=False,
            raw_header=header_text,
            residual_cleared=True,
        )
