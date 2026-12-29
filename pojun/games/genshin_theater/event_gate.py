"""Event-driven settle gate for non-combat 1080p OCR/VLM triggers."""

from __future__ import annotations

from PIL import Image

from ...core.scene_gate import compute_dhash64


def hamming64(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


class NonCombatEventGate:
    def __init__(self, settle_ms: float = 200.0, change_threshold: int = 6) -> None:
        self.settle_ms = settle_ms
        self.change_threshold = change_threshold
        self._candidate_hash: int | None = None
        self._candidate_since_ms: float = 0.0
        self._last_fired_hash: int | None = None

    def should_trigger(self, img: Image.Image, now_ms: float, in_combat: bool) -> bool:
        if in_combat:
            self._candidate_hash = None
            return False

        h = compute_dhash64(img)
        if self._candidate_hash is None or hamming64(h, self._candidate_hash) > 2:
            self._candidate_hash = h
            self._candidate_since_ms = now_ms
            return False

        if (now_ms - self._candidate_since_ms) < self.settle_ms:
            return False

        if self._last_fired_hash is not None and hamming64(h, self._last_fired_hash) < self.change_threshold:
            return False

        self._last_fired_hash = h
        return True
