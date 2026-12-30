"""Unit tests & 1080p/720p performance benchmarks for Demo v0.1 core + Genshin plugin."""

from __future__ import annotations

import time
import unittest

from PIL import Image, ImageDraw

from pojun.core import (
    FrameQuality,
    MockCaptureSource,
    OverlayOnlyBackend,
    SerializedInferenceGuard,
    bucket_ocr_width,
    unblend_alpha_rgb,
)
from pojun.games.genshin_theater import (
    GENSHIN_1080P_HUD,
    AvatarCatalog,
    GenshinTheaterAdapter,
    detect_active_slot,
    detect_verdant_dew_shift_px,
)


def _make_synthetic_combat_frame(
    width: int = 1920,
    height: int = 1080,
    active_slot: int = 2,
    offfield_q_ready: tuple[int, ...] = (1, 4),
    e_on_cd: bool = False,
    q_on_cd: bool = False,
    boss_hp: float | None = 0.65,
    verdant_dew_shift: bool = False,
) -> Image.Image:
    img = Image.new("RGB", (width, height), (28, 32, 42))
    draw = ImageDraw.Draw(img)
    shift_px = -14 if verdant_dew_shift else 0
    hud = GENSHIN_1080P_HUD.shifted_y(shift_px)

    if verdant_dew_shift:
        sx = width / 1920.0
        sy = height / 1080.0
        for badge in GENSHIN_1080P_HUD.avatar_index_badges:
            left, top, _, _ = badge.to_pixels(width, height)
            qx = int(round(left + 2 * sx))
            qy = int(round(top - 5 * sy))
            draw.rectangle((qx - 1, qy - 1, qx + 1, qy + 1), fill=(255, 255, 255))

    for idx, rect in enumerate(hud.avatar_index_badges, start=1):
        box = rect.to_pixels(width, height)
        draw.rectangle(box, fill=(254, 254, 254) if idx != active_slot else (35, 38, 46))

    for idx in offfield_q_ready:
        box = hud.avatar_offfield_q[idx - 1].to_pixels(width, height)
        cx, cy = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
        r = max(6, (box[2] - box[0]) // 3)
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(40, 210, 255))

    if e_on_cd:
        l, t, r, b = hud.e_ready_probe_rect.to_pixels(width, height)
        for k in range(3):
            x0 = l + 2 + k * 6
            draw.rectangle((x0, t + 2, min(r - 1, x0 + 3), max(t + 4, b - 2)), fill=(255, 255, 255))
    if q_on_cd:
        l, t, r, b = hud.q_ready_probe_rect.to_pixels(width, height)
        for k in range(3):
            x0 = l + 2 + k * 7
            draw.rectangle((x0, t + 2, min(r - 1, x0 + 3), max(t + 4, b - 2)), fill=(255, 255, 255))
    else:
        ql, qt, qr, qb = hud.q_icon_rect.to_pixels(width, height)
        draw.ellipse((ql, qt, qr, qb), fill=(40, 210, 255))

    if boss_hp is not None:
        l, t, r, b = hud.boss_hp_bar_rect.to_pixels(width, height)
        draw.rectangle((l, t, l + int((r - l) * boss_hp), b), fill=(215, 45, 45))
    return img


class TestCoreAndGenshinV01(unittest.TestCase):
    def test_frame_quality_1080p_primary_and_720p_fallback(self) -> None:
        self.assertEqual(FrameQuality.evaluate(1920, 1080).tier, "1080p_primary")
        self.assertEqual(FrameQuality.evaluate(1280, 720).tier, "720p_fallback")
        self.assertEqual(FrameQuality.evaluate(640, 360).tier, "below_min")

    def test_ocr_width_bucketing_and_alpha_unblend(self) -> None:
        self.assertEqual(bucket_ocr_width(90), 128)
        self.assertEqual(bucket_ocr_width(300), 384)
        self.assertEqual(unblend_alpha_rgb((155, 155, 155), (55, 55, 55), alpha=0.5), (255, 255, 255))

    def test_serialized_inference_guard_downgrades_on_slow_gpu(self) -> None:
        guard = SerializedInferenceGuard(initial_provider="directml", slow_threshold_ms=5.0, max_slow_streak=2)
        def slow_gpu() -> str:
            time.sleep(0.01)
            return "gpu"
        self.assertEqual(guard.run(slow_gpu, lambda: "cpu"), "gpu")
        self.assertEqual(guard.run(slow_gpu, lambda: "cpu"), "gpu")
        self.assertTrue(guard.stats.downgraded_to_cpu)
        self.assertEqual(guard.run(slow_gpu, lambda: "cpu"), "cpu")

    def test_1080p_hud_detection_full_pipeline(self) -> None:
        frame = _make_synthetic_combat_frame(1920, 1080, active_slot=2, offfield_q_ready=(1, 4), e_on_cd=False, q_on_cd=True, boss_hp=0.65)
        adapter = GenshinTheaterAdapter(party_names=["芙宁娜", "那维莱特", "枫原万叶", "希诺宁"])
        snap = adapter.analyze_hud(frame)
        self.assertEqual(snap.frame_tier, "1080p_primary")
        self.assertEqual(snap.active_slot, 2)
        self.assertEqual(snap.burst_ready_slots, [1, 4])
        self.assertTrue(snap.skill_ready)
        self.assertFalse(snap.burst_ready)
        cmds = adapter.recommend(snap)
        OverlayOnlyBackend().dispatch(cmds)
        self.assertEqual(cmds[0].kind, "cast_skill")

    def test_720p_fallback_scaling_accuracy(self) -> None:
        frame = _make_synthetic_combat_frame(1280, 720, active_slot=3, offfield_q_ready=(2,), e_on_cd=True, q_on_cd=False, boss_hp=0.40)
        adapter = GenshinTheaterAdapter(party_names=["芙宁娜", "那维莱特", "枫原万叶", "希诺宁"])
        snap = adapter.analyze_hud(frame)
        self.assertEqual(snap.frame_tier, "720p_fallback")
        self.assertEqual(snap.active_slot, 3)
        self.assertEqual(snap.burst_ready_slots, [2])
        self.assertFalse(snap.skill_ready)
        self.assertTrue(snap.burst_ready)

    def test_verdant_dew_v6_offset_detection(self) -> None:
        frame = _make_synthetic_combat_frame(1920, 1080, active_slot=4, verdant_dew_shift=True)
        self.assertEqual(detect_verdant_dew_shift_px(frame), -14)
        self.assertEqual(detect_active_slot(frame), 4)

    def test_avatar_catalog_aliases(self) -> None:
        cat = AvatarCatalog.load_default()
        neuv = cat.resolve("水龙")
        self.assertIsNotNone(neuv)
        self.assertEqual(neuv.name_en, "Neuvillette")

    def test_1080p_cpu_latency_budget(self) -> None:
        frame = _make_synthetic_combat_frame(1920, 1080, active_slot=1, offfield_q_ready=(2, 3))
        adapter = GenshinTheaterAdapter(party_names=["芙宁娜", "那维莱特", "枫原万叶", "希诺宁"])
        img, _ = MockCaptureSource(lambda: frame).grab()
        adapter.analyze_hud(img)
        t0 = time.perf_counter()
        for _ in range(30):
            adapter.recommend(adapter.analyze_hud(img))
        avg_ms = ((time.perf_counter() - t0) * 1000.0) / 30.0
        self.assertLess(avg_ms, 45.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
