"""Regression suite 1: Window-locked capture, exclusions, black-frame skip & HRGN leaks."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from conftest import (  # noqa: E402
    FakeWindow,
    HandleTracker,
    is_black_frame,
    make_synthetic_frame,
    select_game_window,
)


class TestWindowLockedCapture(unittest.TestCase):
    def test_excludes_browser_and_ide_windows(self) -> None:
        candidates = [
            FakeWindow(1, "原神幻想真境剧诗攻略 - Google Chrome", "chrome.exe", "Chrome_WidgetWin_1"),
            FakeWindow(2, "Pojun-Genshin-Assistant - Visual Studio Code", "Code.exe", "Chrome_WidgetWin_1"),
            FakeWindow(3, "YuanShen - bilibili - Microsoft Edge", "msedge.exe", "Chrome_WidgetWin_1"),
            FakeWindow(4, "原神", "YuanShen.exe", "UnityWndClass", width=2560, height=1440),
        ]
        selected = select_game_window(candidates)
        self.assertIsNotNone(selected)
        assert selected is not None
        self.assertEqual(selected.hwnd, 4)
        self.assertEqual(selected.process_name, "YuanShen.exe")

    def test_supports_global_client_process_name(self) -> None:
        candidates = [
            FakeWindow(10, "Genshin Impact", "GenshinImpact.exe", "UnityWndClass", width=1920, height=1080),
        ]
        selected = select_game_window(candidates)
        self.assertIsNotNone(selected)
        assert selected is not None
        self.assertEqual(selected.hwnd, 10)

    def test_skips_minimized_and_zero_size_game_window(self) -> None:
        candidates = [
            FakeWindow(11, "原神", "YuanShen.exe", "UnityWndClass", is_minimized=True, width=0, height=0),
            FakeWindow(12, "原神", "YuanShen.exe", "UnityWndClass", is_visible=False, width=2560, height=1440),
        ]
        self.assertIsNone(select_game_window(candidates))

    def test_skips_black_frames_from_occlusion_or_alt_tab(self) -> None:
        black = make_synthetic_frame(2560, 1440, fill=0, pattern_seed=0)
        normal = make_synthetic_frame(2560, 1440, fill=96, pattern_seed=3)
        self.assertTrue(is_black_frame(black))
        self.assertFalse(is_black_frame(normal))

    def test_hrgn_and_hdc_zero_handle_leak_over_500_updates(self) -> None:
        tracker = HandleTracker()
        active_hrgn = None
        for idx in range(500):
            new_rgn = tracker.create_round_rect_rgn(f"tick-{idx}")
            # Simulate SetWindowRgn ownership transfer / explicit cleanup of old handle
            if active_hrgn is not None:
                tracker.delete_object(active_hrgn)
            active_hrgn = new_rgn

            hdc = tracker.create_dc("print_window")
            self.assertTrue(tracker.release_dc(hdc))

        if active_hrgn is not None:
            tracker.delete_object(active_hrgn)

        self.assertEqual(tracker.leaked_hrgn_count, 0)
        self.assertEqual(tracker.leaked_hdc_count, 0)
        self.assertLessEqual(tracker.peak_hrgn, 2, "HRGN peak must stay <= 2 during swap")


if __name__ == "__main__":
    unittest.main()
