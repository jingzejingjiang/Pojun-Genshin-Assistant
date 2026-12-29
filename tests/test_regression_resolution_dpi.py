"""Regression suite 3: Multi-resolution viewport cropping, anchor round-trip & DPI scaling."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from conftest import (  # noqa: E402
    Rect,
    clamp_rect_to_work_area,
    client_to_ref_rect,
    compute_active_16_9_viewport,
    logical_to_physical,
    physical_to_logical,
    ref_to_client_rect,
)

# Exact 5 target scenarios requested in the regression matrix
RESOLUTION_DPI_MATRIX = [
    ("1080p_100dpi", 1920, 1080, 100, (0.0, 0.0, 1920.0, 1080.0)),
    ("1440p_125dpi", 2560, 1440, 125, (0.0, 0.0, 2560.0, 1440.0)),
    ("4k_150dpi", 3840, 2160, 150, (0.0, 0.0, 3840.0, 2160.0)),
    ("16x10_2560x1600", 2560, 1600, 125, (0.0, 80.0, 2560.0, 1440.0)),
    ("21x9_3440x1440", 3440, 1440, 125, (440.0, 0.0, 2560.0, 1440.0)),
]

# Canonical user-verified overlay dock rect at 2560x1440 -> 1920x1080 reference
OVERLAY_DOCK_REF = Rect(39.0, 152.25, 591.75, 105.0)


class TestMultiResolutionAndDPI(unittest.TestCase):
    def test_active_16_9_viewport_all_matrix_resolutions(self) -> None:
        for label, w, h, _dpi, expected in RESOLUTION_DPI_MATRIX:
            with self.subTest(scenario=label):
                vp = compute_active_16_9_viewport(w, h)
                self.assertAlmostEqual(vp.x, expected[0], places=4)
                self.assertAlmostEqual(vp.y, expected[1], places=4)
                self.assertAlmostEqual(vp.w, expected[2], places=4)
                self.assertAlmostEqual(vp.h, expected[3], places=4)

    def test_ref_client_round_trip_precision_and_aspect_preservation(self) -> None:
        sample_rois = [
            OVERLAY_DOCK_REF,
            Rect(120.0, 64.0, 420.0, 88.0),   # team_setup header ROI
            Rect(320.0, 340.0, 1280.0, 220.0),  # opening cast 1..6 row
            Rect(1450.0, 880.0, 390.0, 110.0),  # bottom-right action button
        ]
        for label, w, h, _dpi, _expected in RESOLUTION_DPI_MATRIX:
            for roi in sample_rois:
                with self.subTest(scenario=label, roi=roi):
                    client = ref_to_client_rect(roi, w, h)
                    back = client_to_ref_rect(client, w, h)
                    self.assertAlmostEqual(back.x, roi.x, places=6)
                    self.assertAlmostEqual(back.y, roi.y, places=6)
                    self.assertAlmostEqual(back.w, roi.w, places=6)
                    self.assertAlmostEqual(back.h, roi.h, places=6)
                    # Uniform scale guarantees zero aspect-ratio distortion
                    self.assertAlmostEqual(client.w / client.h, roi.w / roi.h, places=6)

    def test_canonical_2k_overlay_dock_rect_mapping(self) -> None:
        rect_2k = ref_to_client_rect(OVERLAY_DOCK_REF, 2560, 1440)
        self.assertAlmostEqual(rect_2k.x, 52.0, places=3)
        self.assertAlmostEqual(rect_2k.y, 203.0, places=3)
        self.assertAlmostEqual(rect_2k.w, 789.0, places=3)
        self.assertAlmostEqual(rect_2k.h, 140.0, places=3)

        # Verify 4K scales exactly 2x from 1080p reference
        rect_1080 = ref_to_client_rect(OVERLAY_DOCK_REF, 1920, 1080)
        rect_4k = ref_to_client_rect(OVERLAY_DOCK_REF, 3840, 2160)
        self.assertAlmostEqual(rect_4k.w, rect_1080.w * 2.0, places=4)
        self.assertAlmostEqual(rect_4k.h, rect_1080.h * 2.0, places=4)

    def test_dpi_bidirectional_conversion(self) -> None:
        for dpi in (100, 125, 150, 175, 200):
            with self.subTest(dpi=dpi):
                phys = logical_to_physical(520.0, dpi)
                back = physical_to_logical(phys, dpi)
                self.assertAlmostEqual(back, 520.0, places=6)
        with self.assertRaises(ValueError):
            logical_to_physical(100.0, 0)

    def test_overlay_clamping_respects_taskbar_and_negative_monitor_coords(self) -> None:
        # Bottom taskbar of 48px on 2560x1440
        work = Rect(0.0, 0.0, 2560.0, 1392.0)
        overflow = Rect(2400.0, 1350.0, 789.0, 140.0)
        clamped = clamp_rect_to_work_area(overflow, work, margin=4.0)
        self.assertLessEqual(clamped.x + clamped.w, 2556.0)
        self.assertLessEqual(clamped.y + clamped.h, 1388.0)

        # Left secondary monitor negative X
        left_work = Rect(-1920.0, 0.0, 1920.0, 1040.0)
        clamped_left = clamp_rect_to_work_area(Rect(-2100.0, -50.0, 600.0, 120.0), left_work, margin=4.0)
        self.assertGreaterEqual(clamped_left.x, -1916.0)
        self.assertGreaterEqual(clamped_left.y, 4.0)


if __name__ == "__main__":
    unittest.main()
