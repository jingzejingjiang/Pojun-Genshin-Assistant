import tempfile
from pathlib import Path
import time
import unittest

from PIL import Image, ImageDraw

from pojun.fast_vision import (
    FastHudAnalyzer,
    FrameGate,
    SceneCentroidModel,
    SlidingStateVoter,
    compute_dhash,
    extract_roi_signature,
    hamming_distance,
)
from pojun.rotation import (
    BUILTIN_ROTATIONS,
    RotationPlan,
    RotationStep,
    RotationTracker,
    decode_share_code,
    encode_share_code,
)


def _synth_combat_frame(active_slot: int = 1) -> Image.Image:
    img = Image.new("RGB", (640, 360), (30, 45, 70))
    draw = ImageDraw.Draw(img)
    draw.rectangle([100, 70, 520, 290], fill=(50, 75, 110))
    for idx in range(4):
        y1 = 88 + idx * 36
        fill = (240, 244, 250) if (idx + 1) == active_slot else (80, 86, 100)
        draw.rectangle([548, y1, 628, y1 + 28], fill=fill)
        if idx == 1:
            draw.ellipse([548, y1 + 4, 566, y1 + 22], fill=(255, 215, 50))
    draw.ellipse([532, 292, 570, 330], fill=(220, 230, 245))
    draw.ellipse([578, 282, 622, 332], fill=(255, 220, 70))
    return img


def _synth_node_frame() -> Image.Image:
    img = Image.new("RGB", (640, 360), (22, 24, 34))
    draw = ImageDraw.Draw(img)
    draw.rectangle([120, 80, 520, 260], fill=(210, 175, 105))
    draw.rectangle([120, 308, 520, 355], fill=(12, 14, 20))
    return img


class FastVisionAndDecisionTests(unittest.TestCase):
    def test_fast_hud_speed_over_100x_faster_than_vlm(self) -> None:
        analyzer = FastHudAnalyzer()
        frame = _synth_combat_frame(active_slot=2)
        # Warm up + measure 20 frames
        t0 = time.perf_counter()
        obs = None
        for i in range(20):
            obs = analyzer.analyze_image(frame, timestamp_ms=1000 + i * 50)
        avg_ms = ((time.perf_counter() - t0) * 1000.0) / 20.0
        self.assertIsNotNone(obs)
        assert obs is not None
        self.assertEqual(obs.stable_scene, "combat")
        self.assertEqual(obs.active_slot, 2)
        self.assertIn(2, obs.burst_ready_slots)
        # Remote VLM is typically 1500-5000ms; local fast path must stay well under 25ms
        self.assertLess(avg_ms, 25.0)

    def test_sliding_voter_suppresses_single_frame_glitch(self) -> None:
        voter = SlidingStateVoter(window_size=5, min_votes=3)
        for _ in range(3):
            self.assertEqual(voter.push("combat"), "combat")
        # Single glitch frame must not flip stable state
        self.assertEqual(voter.push("unknown"), "combat")
        self.assertEqual(voter.push("combat"), "combat")

    def test_frame_gate_triggers_vlm_only_after_settle(self) -> None:
        gate = FrameGate(hash_threshold=6, settle_ms=300, vlm_cooldown_ms=1000)
        h1 = compute_dhash(_synth_node_frame())
        h2 = compute_dhash(_synth_combat_frame())
        self.assertGreater(hamming_distance(h1, h2), 6)

        changed, trig = gate.evaluate(h1, 1000, "node_selection")
        self.assertTrue(changed)
        self.assertFalse(trig)
        # Before settle_ms -> no VLM trigger
        changed, trig = gate.evaluate(h1, 1150, "node_selection")
        self.assertFalse(changed)
        self.assertFalse(trig)
        # After settle_ms -> trigger once, then stay quiet
        changed, trig = gate.evaluate(h1, 1400, "node_selection")
        self.assertFalse(changed)
        self.assertTrue(trig)
        changed, trig = gate.evaluate(h1, 1600, "node_selection")
        self.assertFalse(trig)

    def test_centroid_model_roundtrip(self) -> None:
        combat_f = extract_roi_signature(_synth_combat_frame())
        node_f = extract_roi_signature(_synth_node_frame())
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "scene_model.json"
            p.write_text(
                '{"version":"test-v1","centroids":{"combat":'
                + str(combat_f)
                + ',"node_selection":'
                + str(node_f)
                + "}}",
                encoding="utf-8",
            )
            model = SceneCentroidModel.from_file(p)
            scene, conf = model.predict(combat_f)
            self.assertEqual(scene, "combat")
            self.assertGreater(conf, 0.7)

    def test_rotation_share_code_and_pause_and_stall_recovery(self) -> None:
        plan = BUILTIN_ROTATIONS["neuvillette_furina"]
        code = encode_share_code(plan)
        self.assertTrue(code.startswith("GTV1:"))
        decoded = decode_share_code(code)
        self.assertEqual(decoded.plan_id, plan.plan_id)
        self.assertEqual(len(decoded.steps), len(plan.steps))

        mini = RotationPlan(
            plan_id="mini",
            name="Mini",
            team=("A", "B"),
            steps=(
                RotationStep(1, "A", "Q", 1.0, require_burst=True, stall_timeout_s=1.0),
                RotationStep(2, "B", "E", 1.0),
            ),
        )
        tracker = RotationTracker(mini)
        analyzer = FastHudAnalyzer()
        combat_obs = analyzer.analyze_image(_synth_combat_frame(active_slot=1), timestamp_ms=1000)
        # Non-combat frame freezes timer
        node_obs = analyzer.analyze_image(_synth_node_frame(), timestamp_ms=1500)
        node_obs.should_pause_rotation = True
        snap = tracker.update(combat_obs)
        self.assertEqual(snap.step_index, 0)
        snap_paused = tracker.update(node_obs)
        self.assertTrue(snap_paused.paused)
        self.assertEqual(snap_paused.step_elapsed_s, 0.0)

        # Resume in combat: step 0 requires burst on slot 1, but only slot 2 has burst -> holds until stall timeout
        for t in (2000, 2600, 3200, 3700):
            c_obs = analyzer.analyze_image(_synth_combat_frame(active_slot=1), timestamp_ms=t)
            c_obs.should_pause_rotation = False
            snap = tracker.update(c_obs)
        self.assertEqual(snap.step_index, 1)


if __name__ == "__main__":
    unittest.main()
