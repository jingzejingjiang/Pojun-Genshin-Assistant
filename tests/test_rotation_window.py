"""Exercise the combat popup without creating a window or inspecting the desktop."""
import ctypes
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from pojun import overlay_layered as ol
from pojun import rotation_window as rw


class RotationWindowTests(unittest.TestCase):
    def test_placement_reserves_party_and_skills(self):
        for w, h in ((800, 450), (1280, 720), (2560, 1440), (3440, 1440)):
            x, y, pw, ph = rw._panel_bounds((-w, 20, w, h), (350, 300), (-w, 50, 360, 150))
            self.assertGreaterEqual(x, -w * .50)
            self.assertLessEqual(x + pw, -w * .17)
            self.assertGreaterEqual(y, 20 + .19 * h)
            self.assertLessEqual(y + ph, 20 + .72 * h)
        _, top, _, _ = rw._panel_bounds((0, 0, 1920, 1080), (350, 300), (1200, 200, 500, 210))
        self.assertGreater(top, 410)

    def test_popup_moves_without_repainting_static_frames_and_hides(self):
        user = Mock()
        user.GetForegroundWindow.return_value = 5
        user.CreateWindowExW.return_value = 9
        owner = Mock(_hwnd=7, _closed=False, _is_visible=True)
        owner._bounds.return_value = (50, 100, 400, 220)
        win = rw.RotationWindow(owner)
        image = Image.new("RGBA", (350, 300))
        with patch.object(ctypes, "windll", SimpleNamespace(user32=user), create=True), \
             patch.object(rw, "sys", SimpleNamespace(platform="win32")), \
             patch.object(rw, "_client_bounds", return_value=(0, 0, 1920, 1080)) as client:
            win.present(image)
            win.present(image)
            owner._present_layered.assert_called_once()
            flags = user.CreateWindowExW.call_args.args[0]
            for option in (rw.WS_EX_TRANSPARENT, rw.WS_EX_NOACTIVATE, rw.WS_EX_LAYERED,
                           rw.WS_EX_TOPMOST, rw.WS_EX_TOOLWINDOW):
                self.assertTrue(flags & option)
            user.ShowWindow.assert_called_once_with(9, rw.SW_SHOWNOACTIVATE)
            client.return_value = (-900, 200, 800, 450)
            win.present(image)
            self.assertEqual(owner._present_layered.call_count, 2)
            self.assertLess(owner._present_layered.call_args.args[1].height, 300)
            owner._is_target_active.return_value = False
            win.present(image)
            user.ShowWindow.assert_called_with(9, rw.SW_HIDE)
            win.present(None)
            win.close()
            win.close()
            user.DestroyWindow.assert_called_once_with(9)
            user.SetForegroundWindow.assert_not_called()

    def test_panel_changes_independently_of_main_hud(self):
        owner = ol.LayeredTheaterOverlay.__new__(ol.LayeredTheaterOverlay)
        owner._closed, owner._is_visible = False, True
        owner._rotation_window, owner._rotation_data = Mock(), None
        owner._show_rotation_panel, owner._settings_next_read = True, float("inf")
        owner.state = SimpleNamespace(in_combat=True, rotation_panel=({"index": 1},))
        render = Mock(return_value=Image.new("RGBA", (350, 300)))
        module = SimpleNamespace(render_rotation_panel=render)
        with patch.dict(sys.modules, {"pojun.rotation_panel": module}):
            owner._sync_rotation_window()
            owner._sync_rotation_window()
            render.assert_called_once()
            owner.state.rotation_panel[0]["index"] += 1
            owner._sync_rotation_window()
            self.assertEqual(render.call_count, 2)
            owner.state.in_combat = False
            owner._sync_rotation_window()
            owner._rotation_window.present.assert_called_with(None)
            owner.state.in_combat, owner._is_visible = True, False
            owner._sync_rotation_window()
            owner._rotation_window.present.assert_called_with(None)
