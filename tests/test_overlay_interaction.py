"""Offline drag, resize, hit testing, and saved geometry. No real window or input."""
from __future__ import annotations

import ctypes
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from pojun import overlay_layered as ol
from pojun.core.overlay_geometry import Drag, clamp_bounds, load_bounds, save_bounds


def _lp(x, y):
    return ((y & 0xffff) << 16) | (x & 0xffff)


class PlacementTests(unittest.TestCase):
    def test_move_on_secondary_and_restore_after_unplug(self):
        secondary = (-1920, -100, 1920, 1080)
        drag = Drag("move", (52, 203, 548, 196), (76, 227))
        self.assertEqual(drag.bounds((-1300, 20), secondary), (-1324, -4, 548, 196))
        edge = drag.bounds((-1919, -99), secondary)
        self.assertEqual(edge, (-1920, -100, 548, 196))
        self.assertEqual(clamp_bounds(edge, (0, 0, 2560, 1440)), (0, 0, 548, 196))

    def test_resize_limits_and_anchor(self):
        mon = (0, 0, 1920, 1080)
        drag = Drag("resize", (20, 10, 400, 210), (405, 205))
        self.assertEqual(drag.bounds((0, 0), mon), (20, 10, 360, 150))
        self.assertEqual(drag.bounds((1919, 1079), mon), (20, 10, 920, 400))
        edge = Drag("resize", (1500, 900, 360, 150), (1840, 1030))
        self.assertEqual(edge.bounds((2200, 1200), mon), (1500, 900, 420, 180))

    def test_invalid_or_missing_placement_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "placement.json"
            self.assertIsNone(load_bounds(path))
            for invalid in ("{", "[]", '{"x":true,"y":0,"width":360,"height":150}'):
                path.write_text(invalid, encoding="utf-8")
                self.assertIsNone(load_bounds(path))
            save_bounds(path, (-1100, 90, 600, 224))
            self.assertEqual(load_bounds(path), (-1100, 90, 600, 224))

    def test_click_through_and_drag_without_foreground(self):
        overlay = ol.LayeredTheaterOverlay.__new__(ol.LayeredTheaterOverlay)
        overlay.x, overlay.y, overlay.w, overlay.h = (-760, 100, 548, 196)
        overlay._hwnd, overlay._drag = 88, None
        overlay._is_visible, overlay._custom_bounds = True, False
        overlay._closed = False
        overlay._render_and_present = Mock()
        overlay._trigger_force_recognize = Mock()
        overlay.renderer = ol.LayeredHudRenderer(548, 196)
        user = Mock()
        user.GetCapture.return_value = 88

        def pointer(ptr):
            ptr._obj.x, ptr._obj.y = -844, 160
            return True

        user.GetCursorPos.side_effect = pointer
        with tempfile.TemporaryDirectory() as d, patch.object(ctypes, "windll", Mock(user32=user), create=True), \
                patch.object(ol, "_monitor_at", return_value=(-1920, 0, 1920, 1080)):
            overlay._placement_path = Path(d) / "placement.json"
            wnd = overlay._wnd_proc
            self.assertEqual(wnd(88, ol.WM_MOUSEACTIVATE, 0, 0), ol.MA_NOACTIVATE)
            self.assertEqual(wnd(88, ol.WM_NCHITTEST, 0, _lp(-736, 125)), ol.HTCLIENT)
            self.assertEqual(wnd(88, ol.WM_NCHITTEST, 0, _lp(-736, 210)), ol.HTTRANSPARENT)
            self.assertEqual(overlay._hit_target(530, 177), "resize")
            self.assertEqual(overlay._hit_target(519, 22), "close")
            self.assertEqual(overlay._hit_target(481, 156), "recognize")
            wnd(88, ol.WM_LBUTTONDOWN, 0, _lp(481, 156))
            overlay._trigger_force_recognize.assert_called_once()
            wnd(88, ol.WM_LBUTTONDOWN, 0, _lp(24, 25))
            user.SetCapture.assert_called_once_with(88)
            wnd(88, ol.WM_LBUTTONUP, 0, 0)
            self.assertEqual(overlay._bounds(), (-868, 135, 548, 196))
            self.assertEqual(load_bounds(overlay._placement_path), overlay._bounds())
            self.assertIsNone(overlay._drag)
            user.ReleaseCapture.assert_called_once()
            self.assertTrue(user.SetWindowPos.call_args.args[-1] & ol.SWP_NOACTIVATE)
            user.SetForegroundWindow.assert_not_called()
            overlay._render_and_present.assert_not_called()
            wnd(88, ol.WM_LBUTTONDOWN, 0, _lp(530, 177))
            wnd(88, ol.WM_LBUTTONUP, 0, 0)
            self.assertEqual(overlay._bounds(), (-868, 135, 360, 150))
            self.assertEqual((overlay.renderer.width, overlay.renderer.height), (360, 150))
            self.assertEqual(overlay._render_and_present.call_count, 2)
            overlay._render_and_present.assert_called_with(force=True)
            self.assertEqual(load_bounds(overlay._placement_path), overlay._bounds())


if __name__ == "__main__":
    unittest.main()
