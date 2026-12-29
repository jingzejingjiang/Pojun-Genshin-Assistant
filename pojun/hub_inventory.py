"""Control-center lifecycle for foreground inventory OCR, isolated from combat."""
from __future__ import annotations

import ctypes
import threading
import time
from . import hub_account_sync as windows
from .games.genshin_theater.account_sync import read_uid, save_sync_result
from .importers.ocr_inventory import ScanReadError, import_scan, inventory_roles, run_scan, scanner_available

_SETTING = "inventory.scan_on_login"


def _in_foreground(hwnd):
    get_window = ctypes.WinDLL("user32").GetForegroundWindow
    get_window.restype = ctypes.c_void_p
    return bool(hwnd and get_window() == hwnd)


def _role_lookup():
    from .games.genshin_theater.build_context import _aliases, _normal, CATALOG
    try:
        aliases = _aliases(CATALOG, CATALOG.stat().st_mtime_ns)
    except (OSError, ValueError, TypeError, KeyError):
        aliases = {}

    def resolve(label):
        key = _normal(label)
        return aliases.get(key, key)
    return resolve


def equipped_coverage(store, uid):
    """Count complete equipment by actual owner, not by the number of loose items."""
    try:
        inventory = store.export_account_good(uid)
    except KeyError:
        return None
    _, eligible, equipped = inventory_roles(inventory, _role_lookup())
    return dict(eligible=len(eligible), equipped=len(equipped))


class _WorldNotVisible(ValueError):
    pass


def _check_scene(image):
    from .games.genshin_theater.enemy_health import read_enemy_bars
    from .games.genshin_theater.hud_geometry import detect_active_slot, scan_boss_hp_ratio
    from .games.genshin_theater.combat_progress import read_combat_progress
    if abs(image.width/image.height - 16/9) > .01:
        raise ValueError("请切换到 16:9 游戏画面后扫描")
    if (scan_boss_hp_ratio(image) is not None or read_enemy_bars(image)
            or any(v is not None for v in read_combat_progress(image).values())):
        raise ValueError("请退出挑战和菜单，在大世界安全位置重新扫描")
    if detect_active_slot(image) is None:
        raise _WorldNotVisible("尚未看到大世界队伍栏，请退出菜单后重新核对")


class HubInventory:
    def __init__(self, store, blocked, admin, *, overlay=False):
        self.store, self.blocked, self.admin = store, blocked, admin
        self.overlay = overlay
        mode = store.get_state(_SETTING)
        self.enabled = mode in ("1", "each_login")
        self.each_login = mode == "each_login"
        self._coverage = None
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._reader = None
        self._thread = None
        self._attempt = None
        self.retryable = False
        self._status, self._message = "idle", ""

    @property
    def running(self):
        with self._lock:
            return self._thread is not None

    def _set(self, status, message):
        with self._lock:
            self._status, self._message = status, message

    def status(self):
        available = scanner_available()
        with self._lock:
            return dict(enabled=self.enabled, each_login=self.each_login, coverage=self._coverage,
                        available=available, running=self.running,
                        status=self._status, message=self._message if available else "未找到通过校验的 OCR 扫描组件")

    def configure(self, enabled, each_login=False):
        if type(enabled) is not bool or type(each_login) is not bool or (each_login and not enabled):
            return dict(ok=False, error="开关值应为布尔值")
        with self._lock:
            self.store.set_state(_SETTING,"each_login" if each_login else "1" if enabled else "0")
            self.enabled = enabled
            self.each_login = each_login
        return dict(ok=True, inventory_scan=self.status())

    def after_login(self, uid, hwnd, pid, result):
        if self.needs_scan(uid, result):
            self.start((uid,hwnd,pid))

    def needs_scan(self, uid, result):
        if self._closed.is_set():
            return
        coverage = equipped_coverage(self.store, uid)
        with self._lock:
            self._coverage = coverage
            if self.running or not self.enabled:
                return
        if not self.each_login and result.get("status") in ("invalid","unbound","uid_mismatch"):
            self._set("blocked", "本地文件需要核对，暂缓操作游戏。可手动启动 OCR 扫描。")
            return
        counts = result.get("counts") or {}
        complete = all(counts.get(k) for k in ("characters","weapons","artifacts"))
        if coverage:
            # A complete owner round-trip also proves the three tables exist,
            # even if a previous launcher has no persisted sync summary.
            complete = bool(complete or coverage["eligible"]) and coverage["eligible"] == coverage["equipped"]
        if not self.each_login and complete:
            return
        return True

    def start(self, login=None):
        with self._lock:
            if self._closed.is_set() or self.running:
                return dict(ok=False,error="扫描已启动或正在关闭")
            if login and (not self.enabled or self._attempt == login):
                return dict(ok=False,error="本次登录已核对")
            error = self.blocked()
            if not error and not self.admin():
                error = "请以管理员身份启动控制中心"
            if not error and not scanner_available():
                error = "扫描组件缺失或版本校验失败"
            if error:
                self._set("blocked",error)
                return dict(ok=False,error=error,inventory_scan=self.status())
            self._set("checking","正在核对游戏窗口、账号和挑战状态")
            self.retryable = False
            self._thread = threading.Thread(target=self._run,args=(login,),daemon=True,name="inventory-ocr")
            self._thread.start()
            return dict(ok=True,inventory_scan=self.status())

    def _identity(self, hwnd, pid, before):
        with self._lock:
            if self._closed.is_set():
                raise ValueError("扫描已取消")
            self._reader = reader = windows._LoginCapture()
        # A visible UID can precede the world HUD on loading screens. Only
        # tolerate a missing HUD, never a combat indicator or another UID.
        deadline = time.monotonic() + 20
        def checked(image):
            uid = read_uid(image)
            if uid and before:
                if self.overlay:
                    from .games.genshin_theater.live_session import _world_shortcuts
                    if not _world_shortcuts(image) or self.blocked():
                        raise ValueError("大世界画面或前台状态已变化，取消扫描")
                try:
                    _check_scene(image)
                except _WorldNotVisible:
                    if time.monotonic() >= deadline:
                        raise
                    self._set("checking", "等待大世界队伍栏，请退出菜单并保持 UID 可见")
                    return ""
            return uid
        try:
            return reader.read(hwnd,pid,checked)
        finally:
            with self._lock:
                self._reader = None

    def _run(self, login):
        try:
            previous_uid = self.store.get_active_uid()
            hwnd,pid = windows._game_window()
            if not pid or (login and login[1:] != (hwnd,pid)):
                raise ValueError("请保持原神窗口可见，登录后重试")
            uid = self._identity(hwnd,pid,True)
            if not uid or (login and login[0]!=uid) or windows._trusted_pid(hwnd)!=pid:
                raise ValueError("游戏账号或窗口已变化，未开始扫描")
            if (self.blocked() or self._closed.is_set() or (login and not self.enabled)
                    or self.store.get_active_uid() != previous_uid):
                raise ValueError("扫描已取消，请核对账号和前台状态")
            with self._lock:
                self._attempt = (uid,hwnd,pid)
            self._set("scanning","正在扫描角色、武器和圣遗物，请勿操作。右键中断")
            if login:
                def still_active():
                    return (self.enabled and _in_foreground(hwnd) and windows._trusted_pid(hwnd)==pid
                            and (not self.overlay or not self.blocked()))
                path = run_scan(self.store.db_path.parent, self._closed, still_active=still_active,
                                progress=lambda text: self._set("scanning", text))
            else:
                path = run_scan(self.store.db_path.parent, self._closed)
            self._set("checking","已导出，正在复核游戏账号，请保持 UID 可见")
            if (self._closed.is_set() or windows._game_window() != (hwnd,pid)
                    or self._identity(hwnd,pid,False) != uid or self._closed.is_set()
                    or self.store.get_active_uid() != previous_uid or windows._trusted_pid(hwnd) != pid
                    or (self.overlay and self.blocked())):
                raise ValueError("扫描后无法确认同一账号，已隔离本次结果，未导入")
            result = import_scan(self.store,uid,path,automatic=login is not None,resolve_role=_role_lookup())
            save_sync_result(self.store,uid,result)
            with self._lock:
                self._coverage = equipped_coverage(self.store, uid)
            # A first scan can finish before login sync. Respect a separate
            # account selection made in the control center during the job.
            if previous_uid != uid and self.store.get_active_uid() == previous_uid:
                self.store.set_active_uid(uid)
            c = result["scan_counts"]
            self._set("complete",f"已导入本次扫描的 {c['characters']} 名角色、{c['weapons']} 件武器、"
                      f"{c['artifacts']} 件圣遗物。武器三星起，圣遗物四星起。")
        except TimeoutError:
            self._set("error","核对账号超时，未导入。请保持游戏 UID 可见")
        except ScanReadError as exc:
            self.retryable = True
            self._set("error", str(exc)[:100])
        except ValueError as exc:
            self._set("error",str(exc)[:100])
        except Exception as exc:
            self._set("error",f"扫描未完成，请检查游戏和本地组件（{type(exc).__name__}）")
        finally:
            with self._lock:
                self._thread = None

    def cancel(self):
        with self._lock:
            self._closed.set()
            if self._reader:
                self._reader.cancel()

    def close(self):
        self.cancel()
        with self._lock:
            worker = self._thread
        if worker:
            worker.join(5)
