"""Win32 calls, including SendInput, are replaced before creating the backend."""
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import foreground_actions as fg


@pytest.fixture
def win(monkeypatch):
    state = SimpleNamespace(
        hwnd=123, pid=777, title="原神", path=r"D:\Game\YuanShen.exe", point=(25, 40),
        elevated={10: False, 20: False}, physical=set(), events=[], sent=True)
    u, k, a = Mock(), Mock(), Mock()
    state.user, state.kernel = u, k

    def init(backend):
        backend._user32, backend._kernel32, backend._advapi32 = u, k, a
        backend._wintypes = wintypes
        backend._setup_structs()
        backend._query_token_elevated = state.elevated.get

    def pid(hwnd, ptr):
        ptr._obj.value = state.pid
        return 1

    def title(hwnd, buf, size):
        buf.value = state.title
        return len(state.title)

    def path(handle, flags, buf, size):
        buf.value = state.path
        return bool(state.path)

    def point(ptr):
        ptr._obj.x, ptr._obj.y = state.point
        return True

    def bounds(hwnd, ptr):
        ptr._obj.right, ptr._obj.bottom = 1024, 768
        return True

    def send(count, ptr, size):
        event = ptr._obj
        if event.type == 1:
            state.events.append(("key", event.ki.wVk, event.ki.dwFlags))
        else:
            state.events.append(("mouse", event.mi.dx, event.mi.dy, event.mi.dwFlags))
        return int(state.sent)

    monkeypatch.setattr(fg, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(fg.WindowsSendInputBackend, "__init__", init)
    u.IsWindow.return_value = u.IsWindowVisible.return_value = True
    u.IsIconic.return_value = False
    u.GetForegroundWindow.return_value = u.WindowFromPoint.return_value = state.hwnd
    u.GetWindowTextW.side_effect = title
    u.GetWindowThreadProcessId.side_effect = pid
    u.GetAsyncKeyState.side_effect = lambda vk: 0x8000 if vk in state.physical else 0
    u.GetCursorPos.side_effect = point
    u.ScreenToClient.return_value = True
    u.GetClientRect.side_effect = bounds
    u.SendInput.side_effect = send
    k.QueryFullProcessImageNameW.side_effect = path
    k.OpenProcess.return_value = 10
    k.GetCurrentProcess.return_value = 20
    state.actions = fg.ForegroundActions(lambda: state.hwnd)
    return state


@pytest.mark.parametrize("key", ["1", "2", "3", "4", "E", "Q", "LMB"])
def test_allowed_inputs_and_no_repeated_down(win, key):
    actions = win.actions
    assert actions.ready() and win.events == []
    actions.down(key)
    with pytest.raises(RuntimeError, match="已按下"):
        actions.down(key)
    actions.up(key)
    actions.up(key)
    actions.release_all()
    if key == "LMB":
        assert win.events == [("mouse", 0, 0, 2), ("mouse", 0, 0, 4)]
    else:
        assert win.events == [("key", ord(key), 0), ("key", ord(key), 2)]


@pytest.mark.parametrize("key", ["5", "F8", "e", "ESC", "RMB", "ALT+Q", ""])
def test_unknown_keys_fail_closed(win, key):
    with pytest.raises(ValueError):
        win.actions.down(key)
    with pytest.raises(ValueError):
        win.actions.up(key)
    assert win.events == []


def test_process_verified_for_each_check_even_if_title_matches(win):
    win.path = r"D:\Game\GENSHINIMPACT.EXE"
    win.title = "Genshin Impact"
    assert win.actions.ready()
    win.path = r"D:\Tools\fakeGenshinImpact.exe"
    assert not win.actions.ready()
    with pytest.raises(RuntimeError, match="不属于原神"):
        win.actions.down("Q")
    assert win.kernel.OpenProcess.call_count == win.kernel.CloseHandle.call_count == 3
    win.kernel.OpenProcess.assert_called_with(0x1000, False, win.pid)
    assert win.events == []


@pytest.mark.parametrize("case", ["missing", "invalid", "hidden", "minimized", "other", "title", "pid"])
def test_invalid_target_is_rejected(win, case):
    if case == "missing":
        win.hwnd = 0
    elif case == "invalid":
        win.user.IsWindow.return_value = False
    elif case == "hidden":
        win.user.IsWindowVisible.return_value = False
    elif case == "minimized":
        win.user.IsIconic.return_value = True
    elif case == "other":
        win.user.GetForegroundWindow.return_value = 999
    elif case == "title":
        win.title = "原神启动器"
    elif case == "pid":
        win.pid = 0
    assert not win.actions.ready()
    with pytest.raises(RuntimeError):
        win.actions.down("1")
    assert not win.events


@pytest.mark.parametrize("case", ["open", "image", "unknown", "elevated"])
def test_permission_failures_are_visible(win, case):
    if case == "open":
        win.kernel.OpenProcess.return_value = None
    elif case == "image":
        win.path = ""
    elif case == "unknown":
        win.elevated[10] = None
    elif case == "elevated":
        win.elevated[10] = True
    assert not win.actions.ready() and "权限" in win.actions.last_error
    with pytest.raises(RuntimeError, match="权限"):
        win.actions.down("Q")
    assert win.kernel.CloseHandle.call_count == (0 if case == "open" else 2)
    assert not win.events


@pytest.mark.parametrize("point", [(-1, 42), (64, -1), (1024, 450), (255, 768)])
def test_mouse_outside_game_or_on_title_bar(win, point):
    win.point = point
    with pytest.raises(RuntimeError, match="鼠标"):
        win.actions.down("LMB")
    assert not win.events


def test_overlay_and_focus_change_during_preflight(win):
    win.user.WindowFromPoint.return_value = 999
    with pytest.raises(RuntimeError, match="鼠标"):
        win.actions.down("LMB")
    win.user.WindowFromPoint.return_value = win.hwnd
    win.user.GetForegroundWindow.side_effect = [win.hwnd, 999]
    with pytest.raises(RuntimeError, match="失焦"):
        win.actions.down("Q")
    assert not win.events


def test_replaced_window_or_pid_stops_before_input(win):
    handles = iter([win.hwnd, 888])
    changed = fg.ForegroundActions(lambda: next(handles))
    assert not changed.ready() and "切换" in changed.last_error

    pids = iter([777, 888])

    def pid(hwnd, ptr):
        ptr._obj.value = next(pids)
        return 1

    win.user.GetWindowThreadProcessId.side_effect = pid
    with pytest.raises(RuntimeError, match="进程已变更"):
        win.actions.down("1")
    assert not win.events


def test_walk_and_turn_without_manual_takeover(win):
    win.physical = {ord("W"), ord("A"), 0x26}
    assert win.actions.ready()
    win.actions.down("Q")
    assert win.actions.ready() and win.actions.manual_action() == ""
    win.actions.release_all()
    win.physical.add(ord("E"))
    assert win.actions.ready() and win.actions.manual_action() == "E"


@pytest.mark.parametrize("vk,key", [(0x10, "SHIFT"), (0x02, "RMB")])
def test_dodge_is_observed_only_and_prevents_new_input(win, vk, key):
    win.physical.add(vk)
    assert win.actions.ready() and win.actions.manual_action() == key
    with pytest.raises(ValueError):
        win.actions.down(key)
    with pytest.raises(RuntimeError, match="玩家正在操作"):
        win.actions.down("Q")
    win.user.GetForegroundWindow.return_value = 999
    assert win.actions.manual_action() == ""
    assert not win.events


@pytest.mark.parametrize("vk,key", [(1, "LMB"), (ord("E"), "E"), (ord("2"), "2")])
def test_own_input_has_no_echo(win, monkeypatch, vk, key):
    clock = SimpleNamespace(now=0.)
    monkeypatch.setattr(fg, "time", SimpleNamespace(monotonic=lambda: clock.now))
    win.actions.down(key)
    win.physical.add(vk)
    assert not win.actions.manual_action()
    win.actions.release_all()
    assert not win.actions.manual_action()
    clock.now += .08
    assert win.actions.manual_action() == key
    win.physical.add(0x10)
    assert win.actions.manual_action() == "SHIFT"


def test_no_user_key_release_or_modifier_shortcut(win):
    win.physical.add(0x12)
    assert not win.actions.ready()
    win.physical = {ord("Q")}
    with pytest.raises(RuntimeError, match="已按下"):
        win.actions.down("Q")
    win.actions.up("Q")
    win.actions.release_all()
    assert not win.events


def test_release_even_after_window_closed(win):
    win.actions.down("E")
    win.actions.down("LMB")
    win.hwnd = 0
    assert not win.actions.ready()
    win.actions.release_all()
    assert win.events[-2:] == [("mouse", 0, 0, 4), ("key", ord("E"), 2)]


def test_failed_down_not_owned_and_failed_up_retried(win):
    win.sent = False
    with pytest.raises(RuntimeError, match="权限"):
        win.actions.down("2")
    win.actions.release_all()
    assert len(win.events) == 1
    win.sent = True
    win.actions.down("E")
    win.actions.down("Q")
    win.sent = False
    with pytest.raises(RuntimeError, match="松开"):
        win.actions.release_all()
    assert win.events[-2:] == [("key", ord("Q"), 2), ("key", ord("E"), 2)]
    win.sent = True
    win.actions.release_all()
    win.actions.release_all()
    assert len(win.events) == 7


def test_non_windows_never_creates_backend(monkeypatch):
    monkeypatch.setattr(fg, "sys", SimpleNamespace(platform="linux"))
    backend = Mock()
    monkeypatch.setattr(fg, "_GameInput", backend)
    actions = fg.ForegroundActions(lambda: 123)
    assert not actions.ready()
    with pytest.raises(RuntimeError, match="Windows"):
        actions.down("1")
    actions.release_all()
    backend.assert_not_called()
