"""Synthetic windows only. Never construct a Win32 input backend."""
from unittest.mock import Mock, call, patch

import pytest

from pojun.games.genshin_theater import menu_input as mi
from pojun.pipeline.auto_navigator import ClientGeometry


@pytest.fixture
def menu(monkeypatch):
    backend = Mock()
    backend.is_key_down.return_value = False
    backend.get_foreground_window.return_value = 11
    backend.get_client_geometry.return_value = ClientGeometry(
        -2560, 0, 2560, 1440, virtual_left=-2560, virtual_width=4480, virtual_height=1440)
    backend.get_cursor_pos.return_value = (-1280, 720)
    monkeypatch.setattr(mi, "_MenuBackend", lambda: backend)
    with patch.object(mi.sys, "platform", "win32"):
        controller = mi.MenuInput(lambda: 11)
    monkeypatch.setattr(mi, "time", Mock(monotonic=lambda: 100.0))
    return controller, backend


def test_click_once_and_reject_same_frame(menu):
    controller, api = menu
    assert controller.click(1280, 720, (2560, 1440), 99.8)
    api.unobstructed.assert_called_with(11, -1280, 720)
    api.send_mouse_move.assert_called_once()
    assert api.send_mouse_button.call_args_list == [call(True), call(False)]
    with pytest.raises(RuntimeError):
        controller.click(1280, 720, (2560, 1440), 99.8)
    assert api.send_mouse_button.call_count == 2
    api.send_key.assert_not_called()


def test_cursor_return_is_read_only_and_does_not_loosen_click_guard(menu):
    controller, api = menu
    api.cursor_inside.return_value = False
    assert controller.cursor_return(99.8) == "outside"
    api.cursor_inside.return_value = True
    api.is_key_down.side_effect = lambda vk: vk == 1
    assert controller.cursor_return(99.8) == "pressed"
    with pytest.raises(RuntimeError, match="手动点击"):
        controller.click(1280, 720, (2560,1440), 99.8)
    api.is_key_down.side_effect = lambda vk: False
    assert controller.cursor_return(99.8) == "ready"
    api.send_mouse_move.assert_not_called()
    api.send_mouse_button.assert_not_called()


@pytest.mark.parametrize("key", [2, 4, 0x11, 0x12, 0x1B, 0x7B])
def test_cursor_return_honors_stop_even_with_left_down(menu, key):
    controller, api = menu
    api.is_key_down.side_effect = lambda vk: vk in (1, key)
    with pytest.raises(RuntimeError):
        controller.cursor_return(99.8)
    api.send_mouse_move.assert_not_called()
    api.send_mouse_button.assert_not_called()


@pytest.mark.parametrize("args", [
    (1, 2, (2560, 1440), 99.4), (1, 2, (2560, 1440), 100.4),
    (2560, 0, (2560, 1440), 100), (0, -2, (2560, 1440), 100),
    (50, 45, (1920, 1080), 100), (float("nan"), 0, (2560, 1440), 100),
])
def test_invalid_frame_no_move(menu, args):
    controller, api = menu
    with pytest.raises(RuntimeError):
        controller.click(*args)
    api.send_mouse_move.assert_not_called()
    api.send_mouse_button.assert_not_called()


@pytest.mark.parametrize("cause", ["menu_visible", "unobstructed", "cursor_inside", "is_key_down", "verify_game"])
def test_reject_before_move(menu, cause):
    controller, api = menu
    if cause == "verify_game":
        api.verify_game.side_effect = RuntimeError("not game")
    else:
        getattr(api, cause).return_value = cause == "is_key_down"
    with pytest.raises(RuntimeError):
        controller.click(1280, 720, (2560, 1440), 100)
    api.send_mouse_move.assert_not_called()
    api.send_mouse_button.assert_not_called()


@pytest.mark.parametrize("cause", ["foreground", "cursor", "overlay", "combat"])
def test_recheck_after_positioning(menu, cause):
    controller, api = menu
    if cause == "foreground":
        api.get_foreground_window.side_effect = [11, 22]
    elif cause == "cursor":
        api.get_cursor_pos.return_value = (1280, 720)
    elif cause == "overlay":
        api.unobstructed.side_effect = [True, False]
    else:
        api.menu_visible.side_effect = [True, False]
    with pytest.raises(RuntimeError):
        controller.click(1280, 720, (2560, 1440), 100)
    api.send_mouse_button.assert_not_called()


def test_guaranteed_release(menu):
    controller, api = menu
    mi.time.sleep.side_effect = RuntimeError("stopped")
    with pytest.raises(RuntimeError):
        controller.click(1280, 720, (2560, 1440), 100)
    assert api.send_mouse_button.call_args_list == [call(True), call(False)]


def test_transparent_hud_rejected_even_when_point_hits_game():
    from ctypes import wintypes
    backend = object.__new__(mi._MenuBackend)
    backend._wintypes = wintypes
    backend._user32 = api = Mock()
    api.WindowFromPoint.return_value = 11
    api.FindWindowExW.side_effect = [22, None]
    def fill_rect(hwnd, ptr):
        r = ptr._obj
        r.left, r.top, r.right, r.bottom = 100, 200, 500, 440
        return True
    api.GetWindowRect.side_effect = fill_rect
    assert not backend.unobstructed(11, 103, 300)
