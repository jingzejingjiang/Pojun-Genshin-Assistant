import pathlib
import sys
import unittest
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]
try:
    from pojun.core.avatar_matcher import (
        PRIMARY_OUTPUT_NAMES,
        AvatarMatcher,
        _bgr_to_rgb_chw,
        detect_badge,
        enhance_disabled_card,
        mask_corner_badges,
        match_avatar,
        release_default_matcher,
        to_gray_disabled,
        try_l2_normalize,
    )
except ImportError:  # pragma: no cover
    PRIMARY_OUTPUT_NAMES = ()  # type: ignore[assignment]
try:
    from pojun.core.scene_gate import compute_dhash64
except ImportError:  # pragma: no cover
    compute_dhash64 = None  # type: ignore[assignment]
from PIL import Image


def _make_slot(color_bgr=(120, 140, 180), size=(120, 120)):
    h, w = size
    return np.full((h, w, 3), color_bgr, dtype=np.uint8)


class TestAvatarMatcher(unittest.TestCase):
    def setUp(self) -> None:
        if np is None:
            self.skipTest("numpy not installed in this Python environment")

    def test_detect_badge_trial_pink(self):
        slot = _make_slot((120, 140, 180))
        # Pink/magenta upper-right badge (BGR)
        slot[0:32, 68:120] = (180, 90, 240)
        res = detect_badge(slot)
        assert res.badge == "trial"
        assert res.badge_zh == "试用"
        assert res.is_disabled is False
        assert res.is_gray is False


    def test_detect_badge_support_cyan(self):
        slot = _make_slot((120, 140, 180))
        # Cyan/blue upper-right badge (BGR)
        slot[0:32, 68:120] = (230, 185, 60)
        res = detect_badge(slot)
        assert res.badge == "support"
        assert res.badge_zh == "助演"
        assert res.is_disabled is False
        assert res.is_gray is False


    def test_detect_badge_disabled_gray(self):
        slot = _make_slot((55, 55, 55))
        res = detect_badge(slot)
        assert res.is_disabled is True
        assert res.is_gray is True


    def test_primary_outputs_exclude_rarity_logits(self):
        assert "embedding" in PRIMARY_OUTPUT_NAMES
        assert "element_logits" in PRIMARY_OUTPUT_NAMES
        assert "rarity_logits" not in PRIMARY_OUTPUT_NAMES


    def test_try_l2_normalize_rejects_bad_vectors(self):
        v, err = try_l2_normalize(np.array([3.0, 4.0], dtype=np.float32))
        assert err is None and v is not None
        assert np.isclose(np.linalg.norm(v), 1.0, atol=1e-6)

        v0, err0 = try_l2_normalize(np.zeros(16, dtype=np.float32))
        assert v0 is None and err0 is not None and "zero_or_degenerate_norm" in err0

        bad = np.ones(8, dtype=np.float32)
        bad[1] = np.nan
        vn, errn = try_l2_normalize(bad)
        assert vn is None and errn is not None and "non_finite_values" in errn


    def test_gray_disabled_clahe_and_badge_mask(self):
        rng = np.random.default_rng(42)
        card = rng.integers(30, 220, size=(120, 120, 3), dtype=np.uint8)
        gray = to_gray_disabled(card, dim_factor=0.58, apply_clahe=True)
        assert gray.shape == card.shape
        badge = detect_badge(gray)
        assert badge.is_disabled is True and badge.is_gray is True

        enh = enhance_disabled_card(gray)
        assert enh.shape == gray.shape

        masked = mask_corner_badges(card)
        assert masked.shape == card.shape
        np.testing.assert_array_equal(masked[36:84, 36:84], card[36:84, 36:84])


    def test_fallback_engine_inference_and_ordered_helpers(self):
        matcher = AvatarMatcher()
        status = matcher.status_summary()
        if not status["fallback_ready"] and not status["primary_ready"]:
            self.skipTest("No ONNX avatar model present locally")

        slots = [_make_slot((60 + i * 20, 100, 150)) for i in range(6)]
        opening = matcher.match_opening_row(slots)
        assert len(opening) == 6
        assert [s.index for s in opening] == [1, 2, 3, 4, 5, 6]
        assert all(s.row == 0 for s in opening)
        assert [s.col for s in opening] == [0, 1, 2, 3, 4, 5]
        assert all(s.is_gray == s.is_disabled for s in opening)

        grid = matcher.match_standby_grid([slots[:3], slots[3:]])
        assert len(grid) == 6
        assert [(s.row, s.col) for s in grid] == [
            (0, 0), (0, 1), (0, 2),
            (1, 0), (1, 1), (1, 2),
        ]

        single = match_avatar(slots[0])
        assert single.embedding is not None
        assert single.embedding_dim in (1024, 512, 256, 128) or single.embedding_dim > 0
        assert np.isclose(np.linalg.norm(single.embedding), 1.0, atol=1e-3)
        assert single.is_gray == single.is_disabled


    def test_gray_gallery_routing_and_release(self):
        matcher = AvatarMatcher()
        status = matcher.status_summary()
        if not status["primary_ready"]:
            self.skipTest("Primary avatar.onnx not present locally")

        # Verify gray gallery routing when gray gallery is present
        gray_card = to_gray_disabled(_make_slot((90, 130, 180)), dim_factor=0.58, apply_clahe=False)
        res_gray = matcher.match_avatar(gray_card)
        assert res_gray.is_disabled is True
        assert res_gray.is_gray is True
        if status["primary_gray_gallery_size"] > 0:
            assert res_gray.gallery_route == "gray_fallback"
        else:
            assert res_gray.gallery_route == "rgb_primary"

        # Idle release drops sessions and gallery arrays cleanly
        assert matcher.release() is True
        assert matcher.is_loaded() is False
        rel_status = matcher.status_summary()
        assert rel_status["primary_gray_gallery_size"] == 0
        assert rel_status["fallback_gray_gallery_size"] == 0


    def test_no_hardcoded_demo_chars_in_matcher(self):
        src = pathlib.Path(__file__).resolve().parents[1] / "pojun" / "core" / "avatar_matcher.py"
        txt = src.read_text(encoding="utf-8")
        for forbidden in ("玛薇卡", "娜维娅", "芙宁娜", "仆人", "阿蕾奇诺", "班尼特", "行秋", "希诺宁", "钟离"):
            assert forbidden not in txt


    def test_tiny_empty_and_2ch_inputs_safe(self):
        for bad in (
            np.zeros((0, 0, 3), dtype=np.uint8),
            np.zeros((4, 4, 3), dtype=np.uint8),
            np.zeros((20, 20, 2), dtype=np.uint8),
        ):
            b = detect_badge(bad)
            assert b.is_disabled is False
            assert np.isfinite(b.mean_sat) and np.isfinite(b.mean_val)
            m = mask_corner_badges(bad)
            assert m.shape == bad.shape


    def test_primary_lazy_loads_fallback_and_neg1_pos1_norm(self):
        slot = _make_slot((0, 128, 255), size=(115, 115))
        chw = _bgr_to_rgb_chw(slot, 115, neg1_pos1=True)
        assert chw.min() >= -1.001 and chw.max() <= 1.001
        assert np.isclose(chw[0, 0].mean(), 1.0, atol=0.02)
        assert np.isclose(chw[0, 2].mean(), -1.0, atol=0.02)

        matcher = AvatarMatcher()
        status = matcher.status_summary()
        if status["primary_ready"]:
            # Fallback mnv3s MUST stay lazy (not resident alongside primary avatar.onnx)
            assert status["fallback_ready"] is False
        matcher.release()
        release_default_matcher()


    def test_scene_gate_dhash64_vectorized(self):
        img_a = Image.fromarray(np.tile(np.linspace(0, 255, 64, dtype=np.uint8), (32, 1)))
        img_b = Image.fromarray(np.tile(np.linspace(255, 0, 64, dtype=np.uint8), (32, 1)))
        ha = compute_dhash64(img_a)
        hb = compute_dhash64(img_b)
        assert isinstance(ha, int)
        assert ha != hb
        assert ha == compute_dhash64(img_a)


if __name__ == "__main__":
    unittest.main()
