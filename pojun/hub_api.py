"""Localhost HTTP JSON API & static UI host for the Pojun Control Hub (v0.6.0).

Zero external dependencies (pure stdlib `http.server` + `threading` + `subprocess`).
All secrets (such as `DEEPSEEK_API_KEY`) are masked and never returned in API responses.
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import __version__
from .hub_account_sync import HubAccountSync
from .diagnostic_settings import LOG_LEVELS, diagnostic_settings_path, read_log_level, write_log_level
from .overlay_settings import read_settings, settings_path, write_settings
from . import planning_routes
from .core.logging_setup import RedactingFilter, redact_text, setup_app_logging
from .games.genshin_theater.account_store import (
    DEFAULT_CONFIG_PATH,
    REPO_ROOT,
    AccountStore,
    load_local_config,
    save_local_api_key,
)
from .games.genshin_theater.ai_presets import (
    DEFAULT_PROVIDER_ID,
    get_provider_preset,
    list_provider_presets,
    resolve_provider_id,
    validate_online_gateway,
)
from .games.genshin_theater.deepseek_analyst import (
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
)
from .games.genshin_theater.season_db import SeasonDatabase
from .games.genshin_theater.theater_decision import RosterCharacter
from .importers import (
    IrminsulBridge,
    NameResolver,
    RosterService,
    parse_good_payload,
    query_account_roster_snapshot,
)

UI_HTML_PATH = Path(__file__).resolve().parent / "ui" / "bettergi_hub.html"
FAVICON_PATH = REPO_ROOT / "assets" / "app.ico"
APP_ICON_PNG_PATH = REPO_ROOT / "assets" / "app_icon.png"
MAX_JSON_BODY_BYTES = 32 * 1024 * 1024
_UID_RE = re.compile(r"^\d{6,12}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CSP_HTML = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self' data:; "
    "frame-ancestors 'none'; "
    "base-uri 'none'"
)
_CSP_API = "default-src 'none'; frame-ancestors 'none'"

logger = logging.getLogger(__name__)
if not any(isinstance(f, RedactingFilter) for f in logger.filters):
    logger.addFilter(RedactingFilter())


def _annotate_irminsul_status(irm_status: dict[str, Any]) -> dict[str, Any]:
    """Attach normalized binary_variant and headless capability labels."""
    if not isinstance(irm_status, dict):
        return irm_status
    headless_info = irm_status.get("headless_binary") or {}
    bin_info = irm_status.get("binary") or {}
    if headless_info.get("exists"):
        irm_status["headless_supported"] = True
        irm_status["requires_external_gui"] = False
        if headless_info.get("sha256_ok"):
            irm_status["binary_variant"] = "headless_core_verified"
            irm_status["binary_variant_label"] = "无头核心 (tv_capture_core)"
        else:
            irm_status["binary_variant"] = "headless_core_custom"
            irm_status["binary_variant_label"] = "无头核心 (自定义版本)"
    else:
        irm_status["headless_supported"] = False
        irm_status["requires_external_gui"] = False
        if not bin_info.get("exists"):
            irm_status["binary_variant"] = "headless_missing"
            irm_status["binary_variant_label"] = "未部署无头核心"
        elif bin_info.get("sha256_ok"):
            irm_status["binary_variant"] = "headless_missing_gui_present"
            irm_status["binary_variant_label"] = "未部署无头核心（已禁用弹窗回退）"
        else:
            irm_status["binary_variant"] = "headless_missing_custom_gui"
            irm_status["binary_variant_label"] = "未部署无头核心（已禁用弹窗回退）"
    return irm_status


def _parse_host_header(raw_host: str) -> tuple[str, int | None] | None:
    """Parse an HTTP Host header into (lowercase_hostname, optional_port)."""
    host = (raw_host or "").strip()
    if not host or any(ch.isspace() for ch in host):
        return None
    try:
        parsed = urlparse(f"http://{host}")
    except ValueError:
        return None
    hostname = (parsed.hostname or "").lower()
    if not hostname or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    return hostname, port


def _validate_gateway_base_url(base_url: str) -> tuple[bool, str]:
    error = validate_online_gateway(base_url, "text")
    if error:
        return False, error
    return True, ""


def _is_windows_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _probe_genshin_window() -> dict[str, Any]:
    """Read-only Win32 check for an active Genshin Impact window."""
    if os.name != "nt":
        return {"found": False, "title": "", "width": 0, "height": 0, "dpi": 96, "scale_pct": 100}
    try:
        user32 = ctypes.windll.user32
        hwnd = 0
        for candidate in ("原神", "Genshin Impact"):
            h = user32.FindWindowW(None, candidate)
            if h:
                hwnd = h
                title = candidate
                break
        if not hwnd:
            return {"found": False, "title": "", "width": 0, "height": 0, "dpi": 96, "scale_pct": 100}

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        rc = RECT()
        user32.GetClientRect(hwnd, ctypes.byref(rc))
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        dpi = 96
        try:
            dpi = int(user32.GetDpiForWindow(hwnd)) or 96
        except Exception:
            pass
        return {
            "found": True,
            "title": title,
            "width": int(rc.right - rc.left),
            "height": int(rc.bottom - rc.top),
            "dpi": dpi,
            "scale_pct": int(round(dpi * 100.0 / 96.0)),
            "is_minimized": bool(user32.IsIconic(hwnd)),
            "pid": int(pid.value),
        }
    except Exception:
        return {"found": False, "title": "", "width": 0, "height": 0, "dpi": 96, "scale_pct": 100}


def _check_ocr_deps() -> dict[str, bool]:
    return {
        name: importlib.util.find_spec(name) is not None
        for name in ("rapidocr_onnxruntime", "onnxruntime", "numpy", "cv2", "PIL")
    }


class HubBackend:
    """Thread-safe controller backing the Pojun Control Hub."""

    def __init__(
        self,
        *,
        config_path: str | Path = DEFAULT_CONFIG_PATH,
        db_path: str | Path | None = None,
    ) -> None:
        self.config_path = Path(config_path)
        from .games.genshin_theater.battle_orders import OrderChannel
        self.battle = OrderChannel(self.config_path)
        from .voice_pack import VoicePack
        self.voice = VoicePack(self.config_path)
        self.overlay_settings_path = settings_path(self.config_path)
        self.planning_routes_path = planning_routes.settings_path(self.config_path)
        self.diagnostic_settings_path = diagnostic_settings_path(self.config_path)
        self.store = AccountStore(db_path=db_path) if db_path is not None else AccountStore()
        self.account_sync = HubAccountSync(self.store)
        from .importers.local_good import ExportChanges
        self._good_changes = ExportChanges(self.store.db_path.parent)
        self.season_db = SeasonDatabase()
        name_map_path = REPO_ROOT / "data" / "name_map_zh_en.json"
        if name_map_path.is_file():
            try:
                self.name_resolver = NameResolver.from_json_file(name_map_path)
            except Exception:
                self.name_resolver = NameResolver.empty()
        else:
            self.name_resolver = NameResolver.empty()
        self.irminsul = IrminsulBridge(
            db_path=self.store.db_path,
            game_id=self.store.game_id,
            store=self.store,
        )
        self.roster_service = RosterService(db_path=self.store.db_path, resolver=self.name_resolver)
        self._lock = threading.Lock()
        self._overlay_lifecycle_lock = threading.Lock()
        self._overlay_proc: subprocess.Popen[str] | None = None
        self._overlay_mode: str = "stopped"
        from .hub_inventory import HubInventory
        self.inventory = HubInventory(self.store, self._scan_blocked, _is_windows_admin)
        self.account_sync.on_login = self._after_login
        self._logs: deque[str] = deque(maxlen=400)
        self._log_seq: int = 0
        self._ocr_deps_cache: dict[str, bool] = _check_ocr_deps()
        self._season_mtime: float = self._compute_season_mtime()
        try:
            setup_app_logging(REPO_ROOT / "data" / "pojun.log")
        except Exception:
            pass
        self._append_log(f"[Hub] Pojun Control Hub v{__version__} initialized.")

    # ------------------------------------------------------------------ logs
    def _append_log(self, line: str) -> None:
        safe_line = redact_text(str(line))
        ts = time.strftime("%H:%M:%S")
        with self._lock:
            self._log_seq += 1
            self._logs.append(f"[{ts}] {safe_line}")
        try:
            logger.info("%s", safe_line)
        except Exception:
            pass

    def get_logs(self, *, since: int = 0) -> dict[str, Any]:
        with self._lock:
            items = list(self._logs)
            seq = self._log_seq
        if since <= 0 or since > seq:
            return {"seq": seq, "lines": items}
        delta = seq - since
        if delta <= 0:
            return {"seq": seq, "lines": []}
        return {"seq": seq, "lines": items[-min(delta, len(items)) :]}

    def clear_logs(self) -> dict[str, Any]:
        with self._lock:
            self._logs.clear()
            seq = self._log_seq
        return {"ok": True, "seq": seq}

    # ------------------------------------------------------------------ overlay subprocess
    def _pid_file(self) -> Path:
        return REPO_ROOT / "data" / "overlay.pid"

    def _kill_orphan_overlays(self) -> None:
        # An isolated account server must never touch the desktop hub's HUD.
        if self.store.db_path.resolve().parent != (REPO_ROOT / "data").resolve():
            return
        pid_file = self._pid_file()
        if pid_file.exists():
            try:
                old_pid = int(pid_file.read_text(encoding="utf-8").strip())
                if old_pid > 0 and os.name == "nt":
                    # Verify the PID actually belongs to our run_overlay_v2.py python process before killing
                    ps_cmd = (
                        f"$p = Get-CimInstance Win32_Process -Filter \"ProcessId = {old_pid}\" -ErrorAction SilentlyContinue; "
                        "if ($p -and ($p.Name -eq 'pythonw.exe' -or $p.Name -eq 'python.exe') -and $p.CommandLine -like '*run_overlay_v2.py*') { "
                        f"Stop-Process -Id {old_pid} -Force -ErrorAction SilentlyContinue }}"
                    )
                    subprocess.run(
                        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        timeout=4.0,
                    )
            except Exception as exc:
                self._append_log(f"[WARN] 清理旧 overlay PID 失败: {exc}")
            try:
                pid_file.unlink(missing_ok=True)
            except Exception as exc:
                self._append_log(f"[WARN] 删除 overlay.pid 失败: {exc}")
        if os.name == "nt":
            try:
                subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*run_overlay_v2.py*' -and ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    timeout=5.0,
                )
            except Exception:
                pass

    def _overlay_status_snapshot(self) -> tuple[bool, str]:
        with self._lock:
            proc = self._overlay_proc
            if proc is None:
                return False, "stopped"
            if proc.poll() is not None:
                self._overlay_proc = None
                self._overlay_mode = "stopped"
                return False, "stopped"
            return True, self._overlay_mode

    def is_overlay_running(self) -> bool:
        running, _ = self._overlay_status_snapshot()
        return running

    def _scan_blocked(self):
        if self.is_overlay_running():
            return "请先关闭浮窗，避免与战斗按键冲突"
        if self.irminsul.get_job_status().get("running"):
            return "其他扫描任务正在运行"
        return ""

    def _after_login(self, uid, hwnd, pid, result):
        # Overlay startup cancels and joins the account worker while holding this lock.
        if self._overlay_lifecycle_lock.acquire(blocking=False):
            try:
                self.inventory.after_login(uid, hwnd, pid, result)
            finally:
                self._overlay_lifecycle_lock.release()

    def start_inventory(self):
        with self._overlay_lifecycle_lock:
            return self.inventory.start()

    def start_overlay(self, *, demo: bool = False) -> dict[str, Any]:
        with self._overlay_lifecycle_lock:
            if self.inventory.running:
                return {"ok":False, "error":"扫描背包期间无法启动浮窗。右键可中断扫描。"}
            running, mode = self._overlay_status_snapshot()
            if running:
                return {"ok": True, "already_running": True, "mode": mode}
            if not demo:
                gateway = self.get_gateway_info()
                if gateway["error"]:
                    return {"ok": False, "error": gateway["error"]}
                if not gateway["has_api_key"]:
                    return {"ok": False, "error": "请在大脑与网关中配置在线文字模型的 API Key"}
            self._kill_orphan_overlays()
            script = REPO_ROOT / "scripts" / "run_overlay_v2.py"
            if not script.exists():
                return {"ok": False, "error": f"未找到 {script.name}"}

            cmd = [sys.executable or "python", str(script), "--mode", "demo" if demo else "live"]
            if self.config_path != DEFAULT_CONFIG_PATH:
                cmd.extend(["--config", str(self.config_path.resolve())])
            if not demo:
                self.account_sync.cancel()

            env = os.environ.copy()
            if getattr(self, "battle_port", None):
                env["POJUN_BATTLE_PORT"] = str(self.battle_port)
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            env["OPENBLAS_NUM_THREADS"] = "1"
            env["OMP_NUM_THREADS"] = "1"

            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(REPO_ROOT),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
            except Exception as exc:
                self._append_log(f"[ERROR] 启动浮窗失败: {exc}")
                return {"ok": False, "error": str(exc)}

            mode = "demo" if demo else "live"
            with self._lock:
                self._overlay_proc = proc
                self._overlay_mode = mode
            try:
                pid_file = self._pid_file()
                pid_file.parent.mkdir(parents=True, exist_ok=True)
                pid_file.write_text(str(proc.pid), encoding="utf-8")
            except Exception:
                pass
            self._append_log(f"[Overlay] 已启动双脑浮窗 (mode={mode}, pid={proc.pid})")

            threading.Thread(target=self._pump_stdout, args=(proc,), daemon=True).start()
            return {"ok": True, "pid": proc.pid, "mode": mode}

    def _pump_stdout(self, proc: subprocess.Popen[str]) -> None:
        stream = proc.stdout
        if stream is not None:
            for raw in iter(stream.readline, ""):
                line = raw.rstrip("\r\n")
                if line:
                    self._append_log(line)
        code = proc.wait()
        with self._lock:
            if self._overlay_proc is proc:
                self._overlay_proc = None
                self._overlay_mode = "stopped"
        self._append_log(f"[Overlay] 浮窗进程已退出 (code={code})")

    def trigger_recognize_now(self) -> dict[str, Any]:
        flag = REPO_ROOT / "data" / "force_recognize.flag"
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text("1", encoding="utf-8")
        self._append_log("[Overlay] 已触发强制立即识别")
        return {"ok": True, "message": "已触发强制识别当前原神画面"}

    def stop_overlay(self) -> dict[str, Any]:
        with self._overlay_lifecycle_lock:
            with self._lock:
                proc = self._overlay_proc
            had_proc = proc is not None
            if proc is not None:
                try:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                except Exception as exc:
                    self._append_log(f"[WARN] 停止浮窗异常: {exc}")
            self._kill_orphan_overlays()
            with self._lock:
                self._overlay_proc = None
                self._overlay_mode = "stopped"
            self._append_log("[Overlay] 已停止双脑浮窗并清理孤儿进程")
            return {"ok": True, "was_running": had_proc}

    def shutdown(self) -> None:
        self._good_changes.close()
        self.inventory.close()
        self.account_sync.cancel(shutdown=True)
        self.stop_overlay()

    # ------------------------------------------------------------------ state / data
    def get_gateway_info(self) -> dict[str, Any]:
        cfg = load_local_config(self.config_path)
        has_key = bool(cfg.get("DEEPSEEK_API_KEY") or os.environ.get("DEEPSEEK_API_KEY"))
        raw_base_url = (cfg.get("DEEPSEEK_BASE_URL") or "").strip()
        raw_model = (cfg.get("DEEPSEEK_MODEL") or "").strip()
        provider = resolve_provider_id(
            provider=cfg.get("AI_PROVIDER"),
            base_url=raw_base_url,
            has_api_key=has_key,
        )
        preset = get_provider_preset(provider) or get_provider_preset(DEFAULT_PROVIDER_ID) or {}
        base_url = raw_base_url or str(preset.get("base_url") or "")
        model = raw_model or str(preset.get("model") or "")
        error = validate_online_gateway(base_url, model, cfg.get("AI_PROVIDER", ""))
        if error:
            base_url = str(preset.get("base_url") or "")
            model = str(preset.get("model") or "")
            has_key = False
        return {
            "error": error,
            "provider": provider,
            "provider_label": str(preset.get("label") or provider),
            "tier": str(preset.get("tier") or "custom"),
            "badge": str(preset.get("badge") or "自定义"),
            "requires_key": bool(preset.get("requires_key", True)),
            "base_url": base_url,
            "model": model,
            "has_api_key": has_key,
            "config_path": str(self.config_path),
            "presets": list_provider_presets(),
        }

    def save_gateway(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = load_local_config(self.config_path)
        old_base_url = (cfg.get("DEEPSEEK_BASE_URL") or "").strip().rstrip("/")
        provided_api_key = str(payload.get("api_key", "")).strip()
        raw_provider = str(payload.get("provider", "")).strip().lower()
        preset = get_provider_preset(raw_provider) if raw_provider else None

        if raw_provider and preset is None:
            return {"ok": False, "error": "请选择在线文字模型服务"}
        base_url = str(payload.get("base_url") or "").strip() or str((preset or {}).get("base_url") or "")
        model = str(payload.get("model") or "").strip() or str((preset or {}).get("model") or "")
        error = validate_online_gateway(base_url, model, raw_provider)
        if error:
            return {"ok": False, "error": error}
        if old_base_url and base_url.rstrip("/") != old_base_url and not provided_api_key:
            return {"ok": False, "error": "变更 base_url 时必须重新填写 API Key，拒绝复用旧密钥"}

        if base_url.rstrip("/") != old_base_url and not provided_api_key:
            api_key = ""
        else:
            api_key = provided_api_key or cfg.get("DEEPSEEK_API_KEY", "").strip()

        if not api_key:
            return {"ok": False, "error": "请填写所选在线网关的 API Key"}

        resolved_provider = resolve_provider_id(
            provider=raw_provider or None,
            base_url=base_url,
            has_api_key=bool(api_key),
        )
        save_local_api_key(
            api_key,
            base_url=base_url,
            model=model,
            provider=resolved_provider,
            config_path=self.config_path,
        )
        self._append_log(
            f"[Gateway] 已保存配置: provider={resolved_provider}, base_url={base_url}, model={model}"
        )
        return {"ok": True, "gateway": self.get_gateway_info()}

    def test_gateway(self) -> dict[str, Any]:
        info = self.get_gateway_info()
        provider = str(info.get("provider") or DEFAULT_PROVIDER_ID)
        if info["error"]:
            return {"ok": False, "error": info["error"]}
        cfg = load_local_config(self.config_path)
        api_key = cfg.get("DEEPSEEK_API_KEY") or os.environ.get("DEEPSEEK_API_KEY", "")
        base_url = str(info.get("base_url") or DEFAULT_DEEPSEEK_BASE_URL).rstrip("/")
        model = str(info.get("model") or DEFAULT_DEEPSEEK_MODEL)
        ok_url, url_err = _validate_gateway_base_url(base_url)
        if not ok_url:
            return {"ok": False, "error": url_err}
        if not api_key:
            return {"ok": False, "error": f"当前源 ({provider}) 尚未配置 API Key"}
        t0 = time.perf_counter()
        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(
            f"{base_url}/models",
            headers=headers,
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                ok = 200 <= resp.status < 300
                self._append_log(f"[Gateway] 连通性测试 ({provider}) HTTP {resp.status} ({elapsed_ms}ms)")
                return {"ok": ok, "status": resp.status, "latency_ms": elapsed_ms, "model": model}
        except urllib.error.HTTPError as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            self._append_log(f"[Gateway] 连通性测试 ({provider}) HTTP {exc.code} ({elapsed_ms}ms)")
            return {"ok": False, "status": exc.code, "latency_ms": elapsed_ms, "error": f"HTTP {exc.code}"}
        except Exception as exc:
            self._append_log(f"[Gateway] 连通性测试 ({provider}) 失败: {exc}")
            return {"ok": False, "error": str(exc)}

    def get_accounts_info(self) -> dict[str, Any]:
        try:
            accounts = self.store.list_accounts()
            active_uid = self.store.get_active_uid()
        except Exception:
            accounts = []
            active_uid = None
        items = []
        active_roster = []
        trial_count = 0
        for index, acc in enumerate(accounts):
            items.append(
                {
                    "uid": acc.uid,
                    "label": acc.nickname or acc.uid,
                    "character_count": int(acc.character_count),
                    "investment_tier": acc.investment_tier,
                    "updated_at": acc.last_synced_at,
                }
            )
            if acc.uid == active_uid or (not active_uid and index == 0):
                full_acc = self.store.get_account(acc.uid)
                for ch in (full_acc.characters if full_acc else acc.characters):
                    if "trial_opening" in ch.tags:
                        trial_count += 1
                        continue
                    active_roster.append(
                        {
                            "name": ch.key,
                            "level": ch.level,
                            "constellation": ch.constellation,
                            "element": getattr(ch, "element", ""),
                        }
                    )
                items[-1]["character_count"] = len(active_roster)
                items[-1]["owned_count"] = len(active_roster)
        roster_summary = {}
        if active_uid:
            _, s_body = self.roster_service.handle_get_summary(active_uid)
            roster_summary = s_body
        irm_status = _annotate_irminsul_status(self.irminsul.get_status())
        return {
            "active_uid": active_uid,
            "accounts": items,
            "active_roster": active_roster[:200],
            "owned_count": len(active_roster),
            "trial_count": trial_count,
            "discovered_good_json": "",  # Never suggest the newest file across unrelated accounts.
            "roster_summary": roster_summary,
            "irminsul": irm_status,
        }

    # ------------------------------------------------------------------ Irminsul & Roster import/query
    def get_irminsul_status(self) -> dict[str, Any]:
        return {"ok": True, **_annotate_irminsul_status(self.irminsul.get_status())}

    def irminsul_first_run_scan(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.inventory.running:
            return {"ok":False,"error":"OCR 扫描背包中"}
        uid = str(payload.get("uid") or "").strip() or self.store.get_active_uid() or ""
        if not _UID_RE.fullmatch(uid):
            return {"ok":False, "error":"请先核对游戏账号或选择账号"}
        user_confirmed = bool(payload.get("user_confirmed", False))
        auto_download = bool(payload.get("auto_download", False))
        allow_gui_fallback = bool(payload.get("allow_gui_fallback", False))
        raw_timeout = payload.get("timeout_sec", payload.get("wait_for_export_sec", 180))
        try:
            timeout_sec = int(float(raw_timeout or 180))
        except (TypeError, ValueError):
            timeout_sec = 180
        res = self.irminsul.start_headless_export_async(
            uid=uid,
            trigger="auto_first_run",
            user_confirmed=user_confirmed,
            timeout_sec=max(10, timeout_sec),
            allow_gui_fallback=allow_gui_fallback,
            auto_download=auto_download,
            on_complete=lambda done: self._append_log(
                f"[Irminsul] first_run_done status={done.status} uid={done.uid} msg={done.message}"
            ),
        )
        self._append_log(f"[Irminsul] first_run status={res.status} uid={res.uid} msg={res.message}")
        return {
            "ok": res.status not in ("error", "missing_binary", "headless_missing", "requires_admin"),
            "status": res.status,
            "trigger": res.trigger,
            "uid": res.uid,
            "good_path": res.good_path,
            "roster_count": res.roster_count,
            "detailed_counts": res.detailed_counts,
            "headless_supported": bool(res.headless_supported),
            "requires_external_gui": bool(res.requires_external_gui),
            "events": list(res.events),
            "job": self.irminsul.get_job_status(),
            "requires_admin": res.requires_admin,
            "message": res.message,
            "guide": res.guide.to_dict() if res.guide else None,
            "accounts": self.get_accounts_info(),
        }

    def irminsul_manual_scan(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.inventory.running:
            return {"ok":False,"error":"OCR 扫描背包中"}
        uid = str(payload.get("uid") or "").strip() or self.store.get_active_uid() or ""
        if not _UID_RE.fullmatch(uid):
            return {"ok":False, "error":"请先核对游戏账号或选择账号"}
        auto_download = bool(payload.get("auto_download", False))
        allow_gui_fallback = bool(payload.get("allow_gui_fallback", False))
        raw_timeout = payload.get("timeout_sec", payload.get("wait_for_export_sec", 180))
        try:
            timeout_sec = int(float(raw_timeout or 180))
        except (TypeError, ValueError):
            timeout_sec = 180
        skip_launch = bool(payload.get("skip_launch_if_good_exists", False))
        res = self.irminsul.start_headless_export_async(
            uid=uid,
            trigger="manual",
            timeout_sec=max(10, timeout_sec),
            allow_gui_fallback=allow_gui_fallback,
            auto_download=auto_download,
            skip_launch_if_good_exists=skip_launch,
            on_complete=lambda done: self._append_log(
                f"[Irminsul] manual_done status={done.status} uid={done.uid} msg={done.message}"
            ),
        )
        self._append_log(f"[Irminsul] manual status={res.status} uid={res.uid} msg={res.message}")
        return {
            "ok": res.status not in ("error", "missing_binary", "headless_missing", "requires_admin"),
            "status": res.status,
            "trigger": res.trigger,
            "uid": res.uid,
            "good_path": res.good_path,
            "roster_count": res.roster_count,
            "detailed_counts": res.detailed_counts,
            "headless_supported": bool(res.headless_supported),
            "requires_external_gui": bool(res.requires_external_gui),
            "events": list(res.events),
            "job": self.irminsul.get_job_status(),
            "requires_admin": res.requires_admin,
            "message": res.message,
            "guide": res.guide.to_dict() if res.guide else None,
            "accounts": self.get_accounts_info(),
        }

    def irminsul_cancel_scan(self) -> dict[str, Any]:
        res = self.irminsul.cancel_export()
        self._append_log(f"[Irminsul] cancel cancelled={res.get('cancelled')}")
        return {
            **res,
            "accounts": self.get_accounts_info(),
        }

    def irminsul_auto_import_latest(self, payload: dict[str, Any]) -> dict[str, Any]:
        from .games.genshin_theater.account_sync import save_sync_result
        uid = str(payload.get("uid") or "").strip() or self.store.get_active_uid() or ""
        if not _UID_RE.fullmatch(uid):
            return {"ok":False, "error":"请先核对游戏账号或选择账号"}
        try:
            after = max(0.0,float(payload.get("modified_after") or 0))
        except (TypeError,ValueError):
            after = 0
        result = self.store.auto_import_good(uid=uid, modified_after=after)
        save_sync_result(self.store,uid,result)
        if result["status"] not in ("imported","unchanged"):
            return {"ok":False, "error":result["message"]}
        counts = result["counts"]
        return dict(ok=True,uid=uid,message=result["message"],changed=result["changed"],
                    count=counts["characters"],roster_count=counts["characters"],
                    detailed_counts=counts,accounts=self.get_accounts_info())

    def get_roster_summary(self, uid: str) -> tuple[int, dict[str, Any]]:
        target_uid = str(uid or "").strip() or (self.store.get_active_uid() or "")
        return self.roster_service.handle_get_summary(target_uid)

    def get_roster_snapshot(
        self,
        *,
        uid: str = "",
        candidates: list[str] | None = None,
    ) -> dict[str, Any]:
        active = self.season_db.get_active_season()
        return query_account_roster_snapshot(
            db_path=self.store.db_path,
            uid=uid or None,
            game_id=self.store.game_id,
            candidate_characters=candidates or (),
            special_guests=list(active.special_guests or []),
            opening_characters=list(active.opening_characters or []),
            resolver=self.name_resolver,
        )

    def _sync_account_store_from_characters_table(self, uid: str) -> None:
        """Mirror rows from `characters` (written by Enka/quick-check) into AccountStore `account_characters`."""
        db_file = Path(self.store.db_path)
        if not db_file.exists():
            return
        conn = sqlite3.connect(str(db_file), timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.row_factory = sqlite3.Row
            tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='characters' LIMIT 1"
            ).fetchone()
            if not tbl:
                return
            rows = conn.execute(
                "SELECT char_key, level, constellation, talent_auto, talent_skill, talent_burst, element "
                "FROM characters WHERE uid=?",
                (uid,),
            ).fetchall()
        finally:
            conn.close()
        if not rows:
            return
        chars: list[RosterCharacter] = []
        for r in rows:
            ckey = str(r["char_key"]).strip()
            lv = int(r["level"])
            cons = int(r["constellation"])
            talent_sum = int(r["talent_auto"]) + int(r["talent_skill"]) + int(r["talent_burst"])
            score = round(lv * 0.6 + talent_sum * 2.0 + cons * 4.0, 1)
            chars.append(
                RosterCharacter(
                    key=ckey,
                    level=lv,
                    constellation=cons,
                    vigor=2,
                    power_score=score,
                    element=str(r["element"] or ""),
                )
            )
        self.store.refresh_account_on_login(uid=uid, characters=chars)

    def handle_roster_import_good(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        uid = str(payload.get("uid", "")).strip()
        if not _UID_RE.fullmatch(uid):
            return 400, {"ok": False, "error": "uid 必须为 6-12 位纯数字"}
        data = payload.get("payload")
        if isinstance(data, dict) and not any(data.get(k) for k in ("characters", "weapons", "artifacts")):
            return 422, {"ok": False, "error": "GOOD 文件没有角色、武器或圣遗物，已保留原有记录"}
        from .games.genshin_theater.account_sync import save_sync_result
        try:
            counts, changed = self.store.import_selected_good(uid, data, payload.get("filename") or "selected.json")
        except (ValueError,TypeError,KeyError,OverflowError,AttributeError,RecursionError):
            return 422, {"ok":False, "error_count":1, "error":"GOOD 校验失败，请核对文件内容和账号 UID"}
        except sqlite3.Error:
            return 500, {"ok":False, "error":"数据库写入失败，未合并本次导入"}
        save_sync_result(self.store,uid,dict(status="imported" if changed else "unchanged",
                         changed=changed,counts=counts,message="已核对所选账号和本地文件"))
        return 200, dict(ok=True,uid=uid,counts=counts,changed=changed,
                         import_source="GOOD", accounts=self.get_accounts_info())

    def handle_roster_sync_enka(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        status, body = self.roster_service.handle_sync_enka(payload)
        if body.get("ok"):
            uid = str(payload.get("uid", "")).strip()
            if _UID_RE.fullmatch(uid):
                try:
                    self._sync_account_store_from_characters_table(uid)
                except Exception as exc:
                    self._append_log(f"[WARN] Enka 同步后更新 AccountStore 失败 (UID={uid}): {exc}")
            body["accounts"] = self.get_accounts_info()
            self._append_log(f"[Roster] Enka 展示柜同步成功 UID={uid} counts={body.get('counts')}")
        else:
            self._append_log(f"[WARN] Enka 展示柜同步未完成: {body.get('status')} {body.get('error', '')}")
        return status, body

    def handle_roster_quick_check(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        status, body = self.roster_service.handle_quick_check(payload)
        if body.get("ok"):
            uid = str(payload.get("uid", "")).strip()
            if _UID_RE.fullmatch(uid):
                try:
                    self._sync_account_store_from_characters_table(uid)
                except Exception as exc:
                    self._append_log(f"[WARN] 快速勾选后更新 AccountStore 失败 (UID={uid}): {exc}")
            body["accounts"] = self.get_accounts_info()
            self._append_log(f"[Roster] 快速勾选已保存 UID={uid} counts={body.get('counts')}")
        return status, body

    def set_active_account(self, uid: str) -> dict[str, Any]:
        uid = uid.strip()
        if not _UID_RE.fullmatch(uid):
            return {"ok": False, "error": "UID 必须为 6-12 位纯数字"}
        try:
            self.store.set_active_uid(uid)
            self._append_log(f"[Account] 已切换当前账号: {uid}")
            return {"ok": True, "accounts": self.get_accounts_info()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def save_good_export(self, uid: str) -> dict[str, Any]:
        """Save only local, non-trial data outside the auto-import directories."""
        uid = uid.strip()
        if not _UID_RE.fullmatch(uid):
            return {"ok": False, "error": "请先锁定有效 UID"}
        try:
            data = self.store.export_account_good(uid)
            counts = {key: len(data[key]) for key in ("characters", "weapons", "artifacts")}
            if not any(counts.values()):
                return {"ok": False, "error": "暂无可导出的账号数据。开幕试用角色不计入个人角色库。"}
            parsed = parse_good_payload(data)
            if not parsed.is_valid:
                return {"ok": False, "error": "本地数据未通过 GOOD 校验，未导出"}
            parent = self.store.db_path.resolve().parent
            folder = (parent / "exports").resolve()
            if folder.parent != parent:
                return {"ok": False, "error": "导出目录异常"}
            folder.mkdir(exist_ok=True)
            # Exclusive creation keeps every previous user export intact.
            dest = folder / f"GOOD_{uid}_{time.time_ns()}.json"
            with dest.open("x", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
            return {"ok": True, "path": str(dest), "counts": counts}
        except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
            return {"ok": False, "error": f"GOOD 导出失败：{exc}"}

    def import_good_json(self, *, path: str = "", uid: str = "") -> dict[str, Any]:
        if path:
            raw_path = path.strip()
            if "\x00" in raw_path or raw_path.startswith(("\\\\", "//")):
                return {"ok": False, "error": "拒绝不安全的文件路径"}
            target = Path(raw_path).expanduser()
            if target.suffix.lower() != ".json":
                return {"ok": False, "error": "仅允许导入 .json 文件"}
            try:
                target = target.resolve()
            except OSError:
                return {"ok": False, "error": "无法解析指定文件路径"}
            allowed_roots = [
                self.store.db_path.parent.resolve(),
                *[Path(p).resolve() for p in self.irminsul.watch_dirs if Path(p).exists()],
            ]
            forbidden_names = {
                "config.json",
                "accounts.db",
                "accounts.db-wal",
                "accounts.db-shm",
                "accounts.db-journal",
            }
            forbidden_paths = {self.config_path.resolve(), self.store.db_path.resolve()}
            if target in forbidden_paths or target.name.lower() in forbidden_names:
                return {"ok": False, "error": "拒绝导入受保护的系统文件（config.json / accounts.db）"}
            if not any(target == r or r in target.parents for r in allowed_roots):
                return {"ok": False, "error": "路径超出允许导入目录（请将 GOOD.json 放入 data/imports/、tools/irminsul/ 或 Downloads）"}
        else:
            return self.irminsul_auto_import_latest({"uid":uid})
        if not target or not target.is_file():
            return {"ok": False, "error": "未找到可用的 GOOD.json 文件，请先导出或指定路径"}
        try:
            target_uid = uid.strip() or (self.store.get_active_uid() or "")
            if target.stat().st_size > MAX_JSON_BODY_BYTES:
                return {"ok": False, "error": "GOOD 文件超过 32 MB"}
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
            from .importers.local_good import owner_ids
            if isinstance(raw,dict):
                ids = owner_ids(target,raw,data=self.store.db_path.parent)
                if ids and ids != {target_uid}:
                    return {"ok":False,"error":"文件 UID 与所选账号不一致"}
            _, result = self.handle_roster_import_good({"uid": target_uid, "payload": raw})
            if result.get("ok"):
                result["count"] = result["counts"]["characters"]
            return result
        except Exception as exc:
            self._append_log(f"[ERROR] 导入 GOOD.json 失败: {exc}")
            return {"ok": False, "error": str(exc)}

    def _compute_season_mtime(self) -> float:
        seasons_dir = REPO_ROOT / "assets" / "seasons"
        if not seasons_dir.exists():
            return 0.0
        try:
            return max((p.stat().st_mtime for p in seasons_dir.glob("*.json")), default=0.0)
        except Exception:
            return 0.0

    def get_season_info(self) -> dict[str, Any]:
        cur_mtime = self._compute_season_mtime()
        if cur_mtime != self._season_mtime:
            try:
                self.season_db.reload()
                self._season_mtime = cur_mtime
            except Exception:
                pass
        active = self.season_db.get_active_season()
        all_seasons = [
            {
                "season_id": s.season_id,
                "label": s.display_name or s.season_id,
                "elements": list(s.elements),
            }
            for s in self.season_db.list_seasons()
        ]
        stages = []
        for st in active.stages:
            act_txt = "Boss" if st.is_boss else "/".join(str(x) for x in st.act_range)
            stages.append(
                {
                    "act": act_txt,
                    "title": st.title_zh or st.title_en or st.stage_id,
                    "monsters": list(st.flat_monsters()),
                    "notes": st.quick_tip,
                }
            )
        return {
            "auto_latest": bool(self.season_db.is_auto_latest),
            "active": {
                "season_id": active.season_id,
                "label": active.display_name or active.season_id,
                "elements": list(active.elements),
                "opening_characters": list(active.opening_characters or []),
                "special_guests": list(active.special_guests or []),
                "stages": stages,
            },
            "seasons": all_seasons,
        }

    def select_season(self, season_id: str | None) -> dict[str, Any]:
        try:
            self.season_db.select_season(season_id or None)
            self._append_log(f"[Season] 切换赛季策略: {season_id or '自动跟随最新'}")
            return {"ok": True, "season": self.get_season_info()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def run_self_check(self) -> dict[str, Any]:
        script = REPO_ROOT / "scripts" / "self_check_live.py"
        if not script.exists():
            return {"ok": False, "error": "未找到 scripts/self_check_live.py"}
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            res = subprocess.run(
                [sys.executable or "python", str(script)],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            out = (res.stdout or "") + ("\n" + res.stderr if res.stderr else "")
            for ln in out.splitlines():
                if ln.strip():
                    self._append_log(f"[SelfCheck] {ln}")
            return {"ok": res.returncode == 0, "returncode": res.returncode, "output": out.strip()}
        except Exception as exc:
            self._append_log(f"[ERROR] 自检失败: {exc}")
            return {"ok": False, "error": str(exc)}

    def get_state(self) -> dict[str, Any]:
        running = self.is_overlay_running()
        ocr = self._ocr_deps_cache
        ocr_ready = all(ocr.get(k, False) for k in ("rapidocr_onnxruntime", "onnxruntime", "numpy", "cv2"))
        return {
            "version": __version__,
            "battle": self.battle.status() if hasattr(self, "battle") else {"active": False},
            "overlay_running": running,
            "overlay_mode": self._overlay_mode if running else "stopped",
            "is_admin": _is_windows_admin(),
            "genshin": _probe_genshin_window(),
            "ocr": {"ready": ocr_ready, "deps": ocr},
            "gateway": self.get_gateway_info(),
            "accounts": self.get_accounts_info(),
            "season": self.get_season_info(),
            "account_sync": self.account_sync.status(),
            "auto_showcase": self.store.get_state("account.auto_showcase") == "1" if hasattr(self, "store") else False,
            "inventory_scan": self.inventory.status() if hasattr(self,"inventory") else None,
            "good_revision": self._good_changes.revision() if hasattr(self,"_good_changes") else 0,
        }


def _make_handler(backend: HubBackend):
    class HubHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_security_headers(self, *, is_html: bool = False) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", _CSP_HTML if is_html else _CSP_API)

        def _send_json(self, data: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers(is_html=False)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                return {}
            if length <= 0 or length > MAX_JSON_BODY_BYTES:
                return {}
            body = self.rfile.read(length)
            try:
                parsed = json.loads(body.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}

        def _serve_file(self, file_path: Path, content_type: str) -> None:
            if not file_path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "max-age=3600")
            self._send_security_headers(is_html=False)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _check_request_security(self, *, is_post: bool = False) -> bool:
            host_info = _parse_host_header(self.headers.get("Host") or "")
            if host_info is None or host_info[0] not in _LOOPBACK_HOSTS:
                self._send_json({"ok": False, "error": "非法的 Host 请求头（仅允许本机回环地址）"}, status=403)
                return False
            origin = (self.headers.get("Origin") or "").strip()
            if origin:
                try:
                    op = urlparse(origin)
                    op_host = (op.hostname or "").lower()
                    op_port = op.port
                except ValueError:
                    self._send_json({"ok": False, "error": "非法的 Origin 请求头"}, status=403)
                    return False
                if (op.scheme or "").lower() != "http" or op_host != host_info[0] or op_port != host_info[1]:
                    self._send_json({"ok": False, "error": "拒绝跨源请求（Origin 必须与 Host 同源）"}, status=403)
                    return False
            if is_post:
                ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    self._send_json({"ok": False, "error": "POST 请求必须使用 Content-Type: application/json"}, status=415)
                    return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_request_security(is_post=False):
                return
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/favicon.ico":
                self._serve_file(FAVICON_PATH, "image/x-icon")
                return
            if path == "/assets/app_icon.png":
                self._serve_file(APP_ICON_PNG_PATH, "image/png")
                return
            if path in ("/", "/index.html"):
                if not UI_HTML_PATH.exists():
                    self.send_error(HTTPStatus.NOT_FOUND, "UI file missing")
                    return
                html = UI_HTML_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self._send_security_headers(is_html=True)
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            if path == "/api/theme":
                from .overlay_settings import read_theme
                self._send_json({"ok": True, "theme": read_theme(backend.overlay_settings_path)})
                return
            if path == "/api/voice":
                self._send_json({"ok": True, **backend.voice.status()})
                return
            if path == "/api/battle":
                self._send_json({"ok": True, **backend.battle.status()})
                return
            if path == "/api/state":
                self._send_json(backend.get_state())
                return
            if path == "/api/overlay/settings":
                self._send_json({"ok": True, **read_settings(backend.overlay_settings_path)})
                return
            if path == "/api/gateway/routes":
                self._send_json({"ok": True, "routes": planning_routes.read_routes(backend.planning_routes_path)})
                return
            if path == "/api/diagnostics/settings":
                self._send_json({"ok": True, "level": read_log_level(backend.diagnostic_settings_path),
                                 "levels": LOG_LEVELS})
                return
            if path == "/api/logs":
                qs = parse_qs(parsed.query)
                since = 0
                try:
                    since = int((qs.get("since") or ["0"])[0])
                except ValueError:
                    since = 0
                self._send_json(backend.get_logs(since=since))
                return
            if path == "/api/accounts":
                self._send_json(backend.get_accounts_info())
                return
            if path == "/api/account/export":
                qs = parse_qs(parsed.query)
                uid = (qs.get("uid") or [""])[0].strip()
                if not _UID_RE.fullmatch(uid):
                    self._send_json({"ok": False, "error": "uid 必须为 6-12 位纯数字"}, status=400)
                    return
                try:
                    payload = backend.store.export_account_good(uid)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                    return
                except KeyError:
                    self._send_json({"ok": False, "error": f"未找到 UID={uid} 的账号数据"}, status=404)
                    return
                self._send_json(payload, status=200)
                return
            if path == "/api/gateway":
                self._send_json(backend.get_gateway_info())
                return
            if path == "/api/season":
                self._send_json(backend.get_season_info())
                return
            if path == "/api/irminsul/status":
                self._send_json(backend.get_irminsul_status())
                return
            if path == "/api/roster/summary":
                qs = parse_qs(parsed.query)
                uid = (qs.get("uid") or [""])[0]
                code, body = backend.get_roster_summary(uid)
                self._send_json(body, status=code)
                return
            if path == "/api/roster/snapshot":
                qs = parse_qs(parsed.query)
                uid = (qs.get("uid") or [""])[0]
                cand_raw = (qs.get("candidates") or [""])[0]
                cands = [c.strip() for c in cand_raw.split(",") if c.strip()] if cand_raw else None
                self._send_json({"ok": True, **backend.get_roster_snapshot(uid=uid, candidates=cands)})
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_request_security(is_post=True):
                return
            path = urlparse(self.path).path
            payload = self._read_json()
            if path == "/api/theme":
                from .overlay_settings import write_theme
                try:
                    write_theme(backend.overlay_settings_path, payload.get("theme"))
                    self._send_json({"ok": True, "theme":payload["theme"]})
                except (OSError, ValueError):
                    self._send_json({"ok":False, "error":"配色未保存，请重试"}, status=400)
                return
            if path == "/api/voice":
                try:
                    backend.voice.change(payload.get("action"))
                    self._send_json({"ok": True, **backend.voice.status()})
                except ValueError as exc:
                    self._send_json({"ok":False, "error":str(exc)}, status=400)
                except Exception:
                    self._send_json({"ok":False, "error":"无法准备语音模型，请检查网络和磁盘空间"}, status=503)
                return
            if path == "/api/battle":
                try:
                    self._send_json({"ok": True, **backend.battle.apply(payload)})
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                except OSError:
                    self._send_json({"ok": False, "error": "本场指令未保存，请重试"}, status=503)
                return
            if path == "/api/account/showcase-export":
                self._send_json(backend.account_sync.request(export=True))
                return
            if path == "/api/account/showcase-settings":
                enabled = payload.get("enabled")
                if type(enabled) is not bool:
                    self._send_json({"ok": False, "error":"需要指定是否自动同步"}, status=400)
                    return
                from .importers.showcase_sync import OPT_IN
                backend.store.set_state(OPT_IN, "1" if enabled else "0")
                self._send_json({"ok": True, "enabled": enabled})
                return
            if path == "/api/account/inventory-settings":
                self._send_json(backend.inventory.configure(payload.get("enabled"), payload.get("each_login", False)))
                return
            if path == "/api/account/scan-inventory":
                self._send_json(backend.start_inventory())
                return
            if path == "/api/account/sync-local":
                self._send_json(backend.account_sync.request())
                return
            if path == "/api/diagnostics/settings":
                try:
                    if set(payload) != {"level"}:
                        raise ValueError("指定日志等级即可")
                    write_log_level(payload["level"], backend.diagnostic_settings_path)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                except OSError:
                    self._send_json({"ok": False, "error": "无法保存日志等级，请检查目录写入权限"}, status=500)
                else:
                    self._send_json({"ok": True, "level": payload["level"]})
                return
            if path == "/api/overlay/settings":
                try:
                    settings = write_settings(backend.overlay_settings_path, payload)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                except OSError:
                    self._send_json({"ok": False, "error": "无法保存助手设置，请检查目录写入权限"}, status=500)
                else:
                    self._send_json({"ok": True, **settings})
                return
            if path == "/api/overlay/start":
                if payload.get("offline") or payload.get("provider") in ("offline", "ollama", "local"):
                    self._send_json({"ok": False, "error": "实机仅支持在线文字模型"}, status=400)
                    return
                self._send_json(backend.start_overlay(demo=False))
                return
            if path == "/api/overlay/demo":
                self._send_json(backend.start_overlay(demo=True))
                return
            if path == "/api/overlay/stop":
                self._send_json(backend.stop_overlay())
                return
            if path == "/api/overlay/recognize_now":
                self._send_json(backend.trigger_recognize_now())
                return
            if path == "/api/logs/clear":
                self._send_json(backend.clear_logs())
                return
            if path == "/api/accounts/select":
                self._send_json(backend.set_active_account(str(payload.get("uid", ""))))
                return
            if path == "/api/accounts/import_good":
                self._send_json(
                    backend.import_good_json(
                        path=str(payload.get("path", "")),
                        uid=str(payload.get("uid", "")),
                    )
                )
                return
            if path == "/api/accounts/export_good":
                self._send_json(backend.save_good_export(str(payload.get("uid") or "")))
                return
            if path == "/api/accounts/export_sightings":
                from .games.genshin_theater.account_sync import export_sightings
                try:
                    result = export_sightings(backend.store, str(payload.get("uid") or ""))
                except (OSError, sqlite3.Error):
                    result = {"ok":False,"error":"剧诗角色记录导出失败"}
                self._send_json(result)
                return
            if path == "/api/gateway/save":
                self._send_json(backend.save_gateway(payload))
                return
            if path == "/api/gateway/routes":
                try:
                    routes = planning_routes.write_routes(backend.planning_routes_path, payload)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                except OSError:
                    self._send_json({"ok": False, "error": "无法保存分阶段规划设置，请检查目录权限"}, status=500)
                else:
                    self._send_json({"ok": True, "routes": routes})
                return
            if path == "/api/gateway/test":
                self._send_json(backend.test_gateway())
                return
            if path == "/api/season/select":
                sid = payload.get("season_id")
                self._send_json(backend.select_season(str(sid) if sid else None))
                return
            if path == "/api/self_check":
                self._send_json(backend.run_self_check())
                return
            if path == "/api/irminsul/first-run":
                self._send_json(backend.irminsul_first_run_scan(payload))
                return
            if path == "/api/irminsul/manual-scan":
                self._send_json(backend.irminsul_manual_scan(payload))
                return
            if path == "/api/irminsul/cancel":
                self._send_json(backend.irminsul_cancel_scan())
                return
            if path == "/api/irminsul/auto-import":
                self._send_json(backend.irminsul_auto_import_latest(payload))
                return
            if path == "/api/roster/import-good":
                code, body = backend.handle_roster_import_good(payload)
                self._send_json(body, status=code)
                return
            if path == "/api/roster/sync-enka":
                code, body = backend.handle_roster_sync_enka(payload)
                self._send_json(body, status=code)
                return
            if path == "/api/roster/quick-check":
                code, body = backend.handle_roster_quick_check(payload)
                self._send_json(body, status=code)
                return
            self.send_error(HTTPStatus.NOT_FOUND)

    return HubHandler


class HubApiServer:
    """Thin wrapper managing the localhost HTTP server lifecycle."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        config_path: str | Path = DEFAULT_CONFIG_PATH,
        db_path: str | Path | None = None,
    ) -> None:
        self.backend = HubBackend(config_path=config_path, db_path=db_path)
        self.httpd = ThreadingHTTPServer((host, port), _make_handler(self.backend))
        self.host = host
        self.port = int(self.httpd.server_address[1])
        self.backend.battle_port = self.port
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def start_background(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def serve_forever(self) -> None:
        try:
            self.httpd.serve_forever()
        finally:
            self.close()

    def close(self) -> None:
        try:
            self.backend.shutdown()
        finally:
            try:
                self.httpd.shutdown()
            except Exception:
                pass
            try:
                self.httpd.server_close()
            except Exception:
                pass
