"""Lightweight wrapper around open-source Irminsul (`konkers/irminsul`) GOOD.json exporter.

Security & compliance notes (verified against upstream v0.2.4 README & release metadata):
- Zero game memory read/write and zero DLL injection.
- Uses Windows packet capture (`pktmon` default, no Npcap needed; optional `pcap`).
- Requires Administrator privileges for `pktmon` capture and must be launched when
  Genshin Impact starts to observe the server handshake.
- Official CLI flags (upstream README):
    --capture-backend <pktmon|pcap>
    --no-admin
  No headless `--output` CLI flag is documented upstream; Irminsul's GUI exports
  GOOD.json either to a file or clipboard. This bridge launches Irminsul, watches
  candidate directories for the newest valid GOOD.json, and auto-imports it into
  `data/accounts.db`.

Scan policy:
- `first_run_auto_scan_once`: runs AT MOST once when `accounts` table is empty AND
  the player explicitly confirmed startup (`user_confirmed=True`). Records
  `irminsul_initial_scan_done=1` in `app_state` so subsequent runs NEVER auto-scan.
- `trigger_manual_scan()`: explicit button-triggered scan at any time afterward.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from ..core.logging_setup import redact_text
from ..core.storage import (
    DEFAULT_DB_PATH,
    DEFAULT_GAME_ID,
    GameAccountStore,
    StoredCharacter,
)

_logger = logging.getLogger(__name__)
_SHA256_CACHE: dict[tuple[str, int, int], str] = {}
_SHA256_CACHE_LOCK = threading.Lock()


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_IRMINSUL_DIR = REPO_ROOT / "tools" / "irminsul"
DEFAULT_IRMINSUL_EXE = DEFAULT_IRMINSUL_DIR / "irminsul.exe"
DEFAULT_HEADLESS_CORE_EXE = DEFAULT_IRMINSUL_DIR / "tv_capture_core.exe"
DEFAULT_IMPORT_DIR = REPO_ROOT / "data" / "imports"

HEADLESS_CORE_SHA256 = "0e147c0031c580f0af27c310d1351b4aa5041a797806647b3b274344a46a4c95"
HEADLESS_EVENT_TYPES = frozenset(
    {"started", "capture_ready", "packet", "settling", "exported", "error"}
)

APP_STATE_INITIAL_SCAN_DONE = "irminsul_initial_scan_done"
APP_STATE_LAST_SCAN_AT = "irminsul_last_scan_at"
APP_STATE_LAST_GOOD_PATH = "irminsul_last_good_path"
APP_STATE_LAST_GOOD_MTIME = "irminsul_last_good_mtime"

# Verified via https://api.github.com/repos/konkers/irminsul/releases/latest
IRMINSUL_RELEASE_INFO: dict[str, Any] = {
    "repo": "konkers/irminsul",
    "version": "v0.2.4",
    "published_at": "2026-12-16T05:04:51Z",
    "changelog": "Add Version 7.3 Support",
    "asset_name": "irminsul.exe",
    "size_bytes": 18662912,
    "sha256": "77a762606fb8a451c19fbfacf2adbd24c674188c8fabb1bfb50407a11de140df",
    "download_url": "https://github.com/konkers/irminsul/releases/download/v0.2.4/irminsul.exe",
    "releases_page": "https://github.com/konkers/irminsul/releases/tag/v0.2.4",
    "capture_mechanism": "packet_capture (pktmon default on Windows; optional pcap/Npcap)",
    "requires_admin": True,
    "requires_start_with_game": True,
    "zero_memory_read_write": True,
    "zero_dll_injection": True,
    "cli_flags": ["--capture-backend <pktmon|pcap>", "--no-admin"],
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_sha256(file_path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with Path(file_path).open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def compute_sha256_cached(file_path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 cached by `(resolved_path, size, mtime_ns)`."""
    p = Path(file_path).resolve()
    st = p.stat()
    cache_key = (str(p), int(st.st_size), int(st.st_mtime_ns))
    with _SHA256_CACHE_LOCK:
        cached = _SHA256_CACHE.get(cache_key)
        if cached is not None:
            return cached
    digest = compute_sha256(p, chunk_size=chunk_size)
    with _SHA256_CACHE_LOCK:
        _SHA256_CACHE[cache_key] = digest
    return digest


def is_valid_good_json(path: str | Path) -> bool:
    """Return True if `path` is a readable GOOD v2/v3 JSON file."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size == 0:
        return False
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    if data.get("format") != "GOOD":
        return False
    ver = data.get("version")
    return ver in (2, 3)


def default_watch_dirs(irminsul_dir: Path = DEFAULT_IRMINSUL_DIR) -> list[Path]:
    """Candidate directories where players or Irminsul commonly save GOOD.json."""
    dirs: list[Path] = [
        DEFAULT_IMPORT_DIR,
        irminsul_dir,
    ]
    home = Path.home()
    for sub in ("Downloads", "Desktop", "Documents"):
        cand = home / sub
        if cand.exists():
            dirs.append(cand)
    return dirs


def discover_latest_good_json(
    watch_dirs: Sequence[Path],
    *,
    modified_after: float = 0.0,
) -> Path | None:
    """Find the newest valid GOOD.json across `watch_dirs` (non-recursive + 1-level check)."""
    candidates: list[tuple[float, Path]] = []
    seen: set[Path] = set()
    for root in watch_dirs:
        root_p = Path(root)
        if not root_p.exists() or not root_p.is_dir():
            continue
        for pat in ("*GOOD*.json", "*good*.json", "*irminsul*.json", "*.json"):
            for p in root_p.glob(pat):
                try:
                    resolved = p.resolve()
                except OSError:
                    continue
                if resolved in seen or not p.is_file():
                    continue
                seen.add(resolved)
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_mtime <= modified_after:
                    continue
                # Fast-skip huge unrelated JSON files (> 32 MB)
                if st.st_size == 0 or st.st_size > 32 * 1024 * 1024:
                    continue
                if is_valid_good_json(p):
                    candidates.append((st.st_mtime, p))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _load_staging_good_importer() -> Any | None:
    """Import package-local `good_importer`; warn on failure instead of failing silently."""
    try:
        from . import good_importer

        return good_importer
    except Exception as exc:
        _logger.warning("Failed to import package-local good_importer: %s", exc)
        return None


@dataclass
class IrminsulDownloadGuide:
    version: str
    download_url: str
    releases_page: str
    target_path: str
    expected_sha256: str
    size_bytes: int
    requires_admin: bool
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "download_url": self.download_url,
            "releases_page": self.releases_page,
            "target_path": self.target_path,
            "expected_sha256": self.expected_sha256,
            "size_bytes": self.size_bytes,
            "requires_admin": self.requires_admin,
            "message": self.message,
        }


def parse_headless_event(line: str) -> dict[str, Any] | None:
    """Parse one stdout JSON line emitted by `tv_capture_core.exe`."""
    raw = (line or "").strip()
    if not raw or not raw.startswith("{"):
        return None
    try:
        obj = json.loads(raw)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    evt = str(obj.get("event") or obj.get("type") or "").strip().lower()
    if evt not in HEADLESS_EVENT_TYPES:
        return None
    normalized = dict(obj)
    normalized["event"] = evt
    return normalized


def _terminate_process(proc: Any, *, wait_timeout: float = 2.0) -> None:
    """Best-effort graceful terminate() -> wait() -> kill() cleanup for a subprocess."""
    if proc is None:
        return
    term_fn = getattr(proc, "terminate", None)
    wait_fn = getattr(proc, "wait", None)
    kill_fn = getattr(proc, "kill", None)
    if callable(term_fn):
        try:
            term_fn()
        except Exception:
            pass
    if callable(wait_fn):
        try:
            wait_fn(timeout=wait_timeout)
            return
        except Exception:
            pass
    if callable(kill_fn):
        try:
            kill_fn()
        except Exception:
            pass
    if callable(wait_fn):
        try:
            wait_fn(timeout=wait_timeout)
        except Exception:
            pass


def _stage_for_headless_event(evt: dict[str, Any]) -> tuple[str, str, int | None]:
    """Map a normalized headless event dict to (stage, message, optional_packet_count)."""
    name = str(evt.get("event") or "").strip().lower()
    if name == "started":
        return "starting", "无头核心已启动，正在初始化抓包…", None
    if name == "capture_ready":
        return "capture_ready", "抓包就绪，请进入游戏触发角色数据同步", None
    if name == "packet":
        raw_cnt = evt.get("count", evt.get("packets"))
        try:
            packets = int(raw_cnt) if raw_cnt is not None else 0
        except (TypeError, ValueError):
            packets = 0
        msg = f"已捕获数据包（{packets}）" if packets > 0 else "已捕获数据包"
        return "capturing", msg, packets
    if name == "settling":
        return "settling", "等待稳定，正在整理导出数据…", None
    if name == "exported":
        return "importing", "数据导出完成，正在导入 accounts.db…", None
    if name == "error":
        err = redact_text(str(evt.get("message") or evt.get("error") or "未知错误"))
        return "error", f"无头导出报错：{err}", None
    return "starting", "", None


def _headless_missing_message(headless_exe: Path) -> str:
    return (
        f"未检测到无头采集核心（{headless_exe.name}），已禁用自动弹出外部 Irminsul 窗口。"
        "请等待无头核心部署完成，或点击「选择 GOOD.json」手动导入。"
    )


@dataclass
class IrminsulScanResult:
    status: str  # "started" | "already_running" | "imported" | "cancelled" | "headless_missing" | "requires_admin" | "launched_waiting_export" | "skipped_already_done" | "skipped_not_empty" | "skipped_no_confirm" | "missing_binary" | "error"
    trigger: str  # "auto_first_run" | "manual" | "import_only"
    uid: str = ""
    exe_path: str = ""
    command: list[str] = field(default_factory=list)
    good_path: str = ""
    changed: bool = False
    roster_count: int = 0
    detailed_counts: dict[str, int] = field(default_factory=dict)
    requires_admin: bool = True
    headless_supported: bool = False
    requires_external_gui: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""
    guide: IrminsulDownloadGuide | None = None


class IrminsulBridge:
    """Thin lifecycle wrapper for headless capture core, optional GUI fallback, once-only auto-scan, and GOOD.json auto-import."""

    def __init__(
        self,
        *,
        db_path: str | Path = DEFAULT_DB_PATH,
        game_id: str = DEFAULT_GAME_ID,
        store: Any | None = None,
        good_sync_fn: Callable[..., tuple[Any, bool]] | None = None,
        irminsul_exe: str | Path = DEFAULT_IRMINSUL_EXE,
        headless_exe: str | Path | None = None,
        watch_dirs: Sequence[str | Path] | None = None,
        capture_backend: str = "pktmon",
        no_admin: bool = False,
        popen_fn: Callable[..., Any] | None = None,
        download_fn: Callable[[str, Path], None] | None = None,
        is_admin_fn: Callable[[], bool] | None = None,
    ) -> None:
        if capture_backend not in ("pktmon", "pcap"):
            raise ValueError(f"Unsupported capture_backend: {capture_backend!r}")
        self.db_path = Path(db_path)
        self.game_id = str(game_id or DEFAULT_GAME_ID).strip() or DEFAULT_GAME_ID
        self.store = store if store is not None else GameAccountStore(self.db_path, game_id=self.game_id)
        self._good_sync_fn = good_sync_fn
        self.irminsul_exe = Path(irminsul_exe)
        self.headless_exe = (
            Path(headless_exe)
            if headless_exe is not None
            else self.irminsul_exe.parent / "tv_capture_core.exe"
        )
        self.watch_dirs = [Path(p) for p in watch_dirs] if watch_dirs is not None else default_watch_dirs(self.irminsul_exe.parent)
        self.capture_backend = capture_backend
        self.no_admin = no_admin
        self._popen = popen_fn or subprocess.Popen
        self._download_fn = download_fn
        self._is_admin_fn = is_admin_fn
        self._scan_lock = threading.Lock()
        self._job_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._active_proc: Any | None = None
        self._job_thread: threading.Thread | None = None
        self._job_started_monotonic: float | None = None
        self._job_state: dict[str, Any] = {
            "running": False,
            "status": "idle",
            "stage": "idle",
            "event": "",
            "message": "",
            "packets": 0,
            "elapsed_sec": 0.0,
            "last_error": "",
            "trigger": "",
            "uid": "",
            "roster_count": 0,
            "good_path": "",
        }
        self._last_headless_event: dict[str, Any] = {}

    def _is_admin(self) -> bool:
        if self._is_admin_fn is not None:
            return bool(self._is_admin_fn())
        if os.name != "nt":
            return True
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    # ------------------------------------------------------------------
    # app_state helpers (reuses accounts.db app_state(k, v) table)
    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _get_state(self, key: str) -> str | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT v FROM app_state WHERE k=?", (key,)).fetchone()
            return str(row[0]) if row else None
        finally:
            conn.close()

    def _set_state(self, key: str, value: str) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO app_state(k, v) VALUES(?, ?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (key, value),
                )
        finally:
            conn.close()

    def _claim_initial_scan_once(self) -> bool:
        """Atomically claim `irminsul_initial_scan_done=1`. Returns True only for the first caller."""
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO app_state(k, v) VALUES(?, '1')",
                    (APP_STATE_INITIAL_SCAN_DONE,),
                )
                claimed = cur.rowcount == 1
                if claimed:
                    conn.execute(
                        "INSERT INTO app_state(k, v) VALUES(?, ?) "
                        "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                        (APP_STATE_LAST_SCAN_AT, _utc_now()),
                    )
                return claimed
        finally:
            conn.close()

    def is_initial_scan_done(self) -> bool:
        return (self._get_state(APP_STATE_INITIAL_SCAN_DONE) or "") in ("1", "true", "yes")

    def mark_initial_scan_done(self) -> None:
        self._set_state(APP_STATE_INITIAL_SCAN_DONE, "1")
        self._set_state(APP_STATE_LAST_SCAN_AT, _utc_now())

    def accounts_is_empty(self) -> bool:
        if len(self.store.list_accounts()) == 0:
            return True
        conn = self._connect()
        try:
            row = conn.execute("SELECT COUNT(*) FROM account_characters").fetchone()
            return (int(row[0]) if row else 0) == 0
        except sqlite3.Error:
            return False
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Binary detection, SHA-256 verification, optional download
    # ------------------------------------------------------------------

    def build_download_guide(self, reason: str = "") -> IrminsulDownloadGuide:
        info = IRMINSUL_RELEASE_INFO
        msg = (
            f"{reason + ' ' if reason else ''}"
            f"请下载 Irminsul {info['version']} (Windows x64, 零内存读写/零注入, 需要管理员 pktmon 权限):\n"
            f"  下载地址: {info['download_url']}\n"
            f"  校验 SHA-256: {info['sha256']}\n"
            f"  放置路径: {self.irminsul_exe}"
        )
        return IrminsulDownloadGuide(
            version=info["version"],
            download_url=info["download_url"],
            releases_page=info["releases_page"],
            target_path=str(self.irminsul_exe),
            expected_sha256=info["sha256"],
            size_bytes=int(info["size_bytes"]),
            requires_admin=bool(info["requires_admin"]),
            message=msg,
        )

    def check_binary(self, *, verify_sha256: bool = False) -> dict[str, Any]:
        exists = self.irminsul_exe.is_file()
        result: dict[str, Any] = {
            "exists": exists,
            "path": str(self.irminsul_exe),
            "version": IRMINSUL_RELEASE_INFO["version"],
            "expected_sha256": IRMINSUL_RELEASE_INFO["sha256"],
            "sha256": "",
            "sha256_ok": None,
        }
        if exists:
            result["size_bytes"] = self.irminsul_exe.stat().st_size
            if verify_sha256:
                actual = compute_sha256_cached(self.irminsul_exe)
                result["sha256"] = actual
                result["sha256_ok"] = (actual == IRMINSUL_RELEASE_INFO["sha256"].lower())
        return result

    def ensure_binary(self, *, auto_download: bool = False, timeout_sec: float = 120.0) -> tuple[bool, IrminsulDownloadGuide | None]:
        """Ensure `tools/irminsul/irminsul.exe` exists and matches the pinned SHA-256."""
        expected_sha = str(IRMINSUL_RELEASE_INFO["sha256"]).lower()
        if self.irminsul_exe.is_file():
            try:
                actual_sha = compute_sha256_cached(self.irminsul_exe)
            except OSError as exc:
                return False, self.build_download_guide(f"无法读取本地 irminsul.exe 进行校验: {exc}。")
            if actual_sha == expected_sha:
                return True, None
            return False, self.build_download_guide(
                f"本地 irminsul.exe SHA-256 不匹配 (got {actual_sha[:12]}..., expected {expected_sha[:12]}...)。"
            )
        if not auto_download:
            return False, self.build_download_guide("未检测到本地 irminsul.exe。")

        url = str(IRMINSUL_RELEASE_INFO["download_url"])
        self.irminsul_exe.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.irminsul_exe.with_suffix(".exe.part")
        try:
            if self._download_fn is not None:
                self._download_fn(url, tmp_path)
            else:
                req = urllib.request.Request(url, headers={"User-Agent": "Pojun-Genshin-Assistant"})
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    with tmp_path.open("wb") as out:
                        while True:
                            buf = resp.read(1024 * 256)
                            if not buf:
                                break
                            out.write(buf)
            actual_sha = compute_sha256(tmp_path)
            if actual_sha != expected_sha:
                tmp_path.unlink(missing_ok=True)
                return False, self.build_download_guide(f"SHA-256 校验失败 (got {actual_sha[:12]}...)。")
            os.replace(tmp_path, self.irminsul_exe)
            return True, None
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            return False, self.build_download_guide(f"自动下载失败（可能网络受限）: {exc}。")

    # ------------------------------------------------------------------
    # Command builder & launch
    # ------------------------------------------------------------------

    def has_headless_core(self) -> bool:
        return self.headless_exe.is_file()

    def check_headless_binary(self, *, verify_sha256: bool = False) -> dict[str, Any]:
        exists = self.headless_exe.is_file()
        result: dict[str, Any] = {
            "exists": exists,
            "path": str(self.headless_exe),
            "expected_sha256": HEADLESS_CORE_SHA256,
            "sha256": "",
            "sha256_ok": None,
        }
        if exists:
            result["size_bytes"] = self.headless_exe.stat().st_size
            if verify_sha256:
                actual = compute_sha256_cached(self.headless_exe)
                result["sha256"] = actual
                result["sha256_ok"] = actual == HEADLESS_CORE_SHA256
        return result

    def build_headless_command(
        self,
        out_path: str | Path,
        *,
        timeout_sec: int = 180,
        settle_sec: int = 3,
    ) -> list[str]:
        return [
            str(self.headless_exe),
            "--headless-export",
            str(out_path),
            "--timeout-sec",
            str(int(timeout_sec)),
            "--settle-sec",
            str(int(settle_sec)),
        ]

    def _update_job_state(self, **updates: Any) -> None:
        with self._job_lock:
            self._job_state.update(updates)
            if self._job_started_monotonic is not None and self._job_state.get("running"):
                self._job_state["elapsed_sec"] = round(
                    max(0.0, time.monotonic() - self._job_started_monotonic), 2
                )

    def get_job_status(self) -> dict[str, Any]:
        headless_ok = self.has_headless_core()
        with self._job_lock:
            snap = dict(self._job_state)
            if snap.get("running") and self._job_started_monotonic is not None:
                snap["elapsed_sec"] = round(
                    max(0.0, time.monotonic() - self._job_started_monotonic), 2
                )
        snap["headless_supported"] = headless_ok
        snap["requires_external_gui"] = False
        return snap

    def cancel_export(self) -> dict[str, Any]:
        """Request cancellation of the active headless export job and terminate its process."""
        with self._job_lock:
            was_running = bool(self._job_state.get("running"))
            proc = self._active_proc
            self._cancel_event.set()
            if was_running:
                self._job_state["stage"] = "cancelled"
                self._job_state["message"] = "正在取消无头导出…"
        if proc is not None:
            _terminate_process(proc, wait_timeout=2.0)
        if not was_running:
            with self._job_lock:
                if self._job_state.get("stage") in ("idle", "starting", "capture_ready", "capturing", "settling", "importing"):
                    self._job_state["running"] = False
                    self._job_state["status"] = "cancelled"
                    self._job_state["stage"] = "cancelled"
                    self._job_state["message"] = "已取消导出。"
        return {
            "ok": True,
            "cancelled": was_running,
            "job": self.get_job_status(),
        }

    def _run_headless_export(
        self,
        *,
        uid: str,
        trigger: str,
        timeout_sec: int = 180,
        settle_sec: int = 3,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> IrminsulScanResult:
        if not self.no_admin and not self._is_admin():
            msg = "无头抓包（pktmon）需要管理员权限。请右键以管理员身份运行 Pojun.exe，或在提权弹窗确认后再试。"
            self._update_job_state(
                running=False,
                status="requires_admin",
                stage="requires_admin",
                message=msg,
                last_error=msg,
                trigger=trigger,
                uid=uid,
            )
            return IrminsulScanResult(
                status="requires_admin",
                trigger=trigger,
                uid=uid,
                exe_path=str(self.headless_exe),
                requires_admin=True,
                headless_supported=True,
                requires_external_gui=False,
                message=msg,
            )

        out_dir = self.watch_dirs[0] if self.watch_dirs else DEFAULT_IMPORT_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_uid = "".join(ch for ch in str(uid) if ch.isalnum()) or "default"
        ts_tag = time.time_ns()
        initial_out_path = out_dir / f"headless_good_{safe_uid}_{os.getpid()}_{ts_tag}.json"
        out_path = initial_out_path
        cmd = self.build_headless_command(out_path, timeout_sec=timeout_sec, settle_sec=settle_sec)
        kwargs: dict[str, Any] = {
            "cwd": str(self.headless_exe.parent),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            kwargs["startupinfo"] = startupinfo
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        events: list[dict[str, Any]] = []
        raw_tail: list[str] = []
        last_error = ""
        try:
            proc = self._popen(cmd, **kwargs)
        except Exception as exc:
            _logger.warning("tv_capture_core headless launch failed: %s", exc)
            msg = f"启动无头核心 tv_capture_core.exe 失败：{redact_text(str(exc))}"
            self._update_job_state(
                running=False,
                status="error",
                stage="error",
                message=msg,
                last_error=msg,
            )
            return IrminsulScanResult(
                status="error",
                trigger=trigger,
                uid=uid,
                exe_path=str(self.headless_exe),
                command=cmd,
                requires_admin=not self.no_admin,
                headless_supported=True,
                requires_external_gui=False,
                message=msg,
            )

        with self._job_lock:
            self._active_proc = proc

        stdout = getattr(proc, "stdout", None)
        timed_out = False
        cancelled = False
        exit_code: int | None = None
        wall_budget = max(5.0, float(timeout_sec) + float(settle_sec) + 30.0)
        deadline = time.monotonic() + wall_budget

        def _drain_stdout() -> None:
            nonlocal last_error, out_path
            if stdout is None:
                return
            for raw_line in iter(stdout.readline, ""):
                s = raw_line.strip()
                if s:
                    raw_tail.append(s)
                    if len(raw_tail) > 12:
                        del raw_tail[:-12]
                evt = parse_headless_event(raw_line)
                if evt is None:
                    continue
                events.append(evt)
                self._last_headless_event = dict(evt)
                stage, stage_msg, pkt_cnt = _stage_for_headless_event(evt)
                updates: dict[str, Any] = {
                    "event": evt["event"],
                    "stage": stage,
                }
                if stage_msg:
                    updates["message"] = stage_msg
                if pkt_cnt is not None:
                    updates["packets"] = pkt_cnt
                if evt["event"] == "error":
                    last_error = str(evt.get("message") or evt.get("error") or s)
                    updates["last_error"] = redact_text(last_error)
                elif evt["event"] == "exported" and evt.get("path"):
                    out_path = Path(str(evt["path"]))
                self._update_job_state(**updates)
                if on_event is not None:
                    try:
                        on_event(evt)
                    except Exception:
                        pass

        reader = threading.Thread(target=_drain_stdout, daemon=True)
        reader.start()

        poll_fn = getattr(proc, "poll", None)
        wait_fn = getattr(proc, "wait", None)
        try:
            if callable(poll_fn):
                while poll_fn() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        break
                    time.sleep(0.05)
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                if cancelled or timed_out:
                    _terminate_process(proc, wait_timeout=2.0)
                elif callable(wait_fn):
                    exit_code = wait_fn()
                else:
                    exit_code = poll_fn()
            elif callable(wait_fn):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    _terminate_process(proc, wait_timeout=2.0)
                else:
                    exit_code = wait_fn()
            reader.join(timeout=2.0)
        finally:
            with self._job_lock:
                if self._active_proc is proc:
                    self._active_proc = None
            if timed_out or cancelled:
                exit_code = -1

        def _cleanup_temp_files() -> None:
            for cand in {initial_out_path, out_path}:
                if cand.name.startswith("headless_good_"):
                    try:
                        cand.unlink(missing_ok=True)
                    except OSError:
                        pass

        if cancelled:
            _cleanup_temp_files()
            msg = "已取消无头导出并清理临时文件。"
            self._update_job_state(
                running=False,
                status="cancelled",
                stage="cancelled",
                message=msg,
                last_error="",
            )
            return IrminsulScanResult(
                status="cancelled",
                trigger=trigger,
                uid=uid,
                exe_path=str(self.headless_exe),
                command=cmd,
                requires_admin=not self.no_admin,
                headless_supported=True,
                requires_external_gui=False,
                events=events,
                message=msg,
            )

        try:
            if not timed_out and out_path.is_file() and is_valid_good_json(out_path):
                profile, changed, counts = self.import_good_json(out_path, uid=uid)
                # Persist initial_scan_done ONLY after a valid GOOD.json is successfully imported.
                self._claim_initial_scan_once() if trigger == "auto_first_run" else None
                msg = f"已自动导入 {len(profile.characters)} 个角色。"
                self._update_job_state(
                    running=False,
                    status="imported",
                    stage="done",
                    event="exported",
                    message=msg,
                    roster_count=len(profile.characters),
                    good_path=str(out_path),
                    last_error="",
                )
                return IrminsulScanResult(
                    status="imported",
                    trigger=trigger,
                    uid=uid,
                    exe_path=str(self.headless_exe),
                    command=cmd,
                    good_path=str(out_path),
                    changed=changed,
                    roster_count=len(profile.characters),
                    detailed_counts=counts,
                    requires_admin=not self.no_admin,
                    headless_supported=True,
                    requires_external_gui=False,
                    events=events,
                    message=msg,
                )
        finally:
            _cleanup_temp_files()

        tail_redacted = redact_text(" | ".join(raw_tail[-4:]))
        if timed_out:
            msg = f"无头导出超时（>{int(wall_budget)}s），已终止进程。"
            if tail_redacted:
                msg += f" 尾部日志：{tail_redacted}"
            self._update_job_state(
                running=False,
                status="error",
                stage="error",
                message=msg,
                last_error=msg,
            )
            return IrminsulScanResult(
                status="error",
                trigger=trigger,
                uid=uid,
                exe_path=str(self.headless_exe),
                command=cmd,
                requires_admin=not self.no_admin,
                headless_supported=True,
                requires_external_gui=False,
                events=events,
                message=msg,
            )
        if last_error:
            redacted_err = redact_text(last_error)
            msg = f"无头导出报错：{redacted_err}"
            self._update_job_state(
                running=False,
                status="error",
                stage="error",
                message=msg,
                last_error=redacted_err,
            )
            return IrminsulScanResult(
                status="error",
                trigger=trigger,
                uid=uid,
                exe_path=str(self.headless_exe),
                command=cmd,
                requires_admin=not self.no_admin,
                headless_supported=True,
                requires_external_gui=False,
                events=events,
                message=msg,
            )
        code_txt = f"退出码 {exit_code}" if exit_code is not None else "已退出"
        msg = f"无头核心{code_txt}，未生成有效 GOOD.json。"
        if tail_redacted:
            msg += f" 尾部日志：{tail_redacted}"
        msg = redact_text(msg)
        self._update_job_state(
            running=False,
            status="error",
            stage="error",
            message=msg,
            last_error=msg,
        )
        return IrminsulScanResult(
            status="error",
            trigger=trigger,
            uid=uid,
            exe_path=str(self.headless_exe),
            command=cmd,
            requires_admin=not self.no_admin,
            headless_supported=True,
            requires_external_gui=False,
            events=events,
            message=msg,
        )

    def build_command(self) -> list[str]:
        cmd = [str(self.irminsul_exe), "--capture-backend", self.capture_backend]
        if self.no_admin:
            cmd.append("--no-admin")
        return cmd

    def _launch_process(self) -> list[str]:
        """Launch standalone Irminsul GUI (`WINDOWS_GUI` / `eframe`).

        Note: upstream `konkers/irminsul` has no headless CLI export flag and
        self-escalates via `ShellExecuteExW("runas", SW_SHOWNORMAL)` when not
        already elevated. `CREATE_NO_WINDOW` / `SW_HIDE` only suppress any
        console window on the initial launch stub; they cannot hide Irminsul's
        own `eframe`/`egui` GUI window or its UAC prompt.
        """
        cmd = self.build_command()
        kwargs: dict[str, Any] = {
            "cwd": str(self.irminsul_exe.parent),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0  # SW_HIDE (console stub only)
            kwargs["startupinfo"] = startupinfo
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        self._popen(cmd, **kwargs)
        return cmd

    # ------------------------------------------------------------------
    # GOOD.json import pipeline
    # ------------------------------------------------------------------

    def _sync_good_into_store(
        self,
        *,
        uid: str,
        good_path: Path,
        nickname: str = "",
        server: str = "",
    ) -> tuple[Any, bool]:
        if self._good_sync_fn is not None:
            return self._good_sync_fn(
                uid=uid,
                good_path=good_path,
                nickname=nickname,
                server=server,
            )
        sync_method = getattr(self.store, "sync_from_good_json", None)
        if callable(sync_method):
            return sync_method(
                uid=uid,
                good_path=good_path,
                nickname=nickname,
                server=server,
            )
        raw = json.loads(good_path.read_text(encoding="utf-8-sig"))
        chars_raw = raw.get("characters", []) if isinstance(raw, dict) else []
        if not isinstance(chars_raw, list):
            chars_raw = []
        stored_chars: list[StoredCharacter] = []
        for entry in chars_raw:
            if not isinstance(entry, dict):
                continue
            key = str(entry.get("key") or "").strip()
            if not key:
                continue
            level = entry.get("level", 1)
            constellation = entry.get("constellation", 0)
            lv_int = int(level) if isinstance(level, (int, float)) and not isinstance(level, bool) else 1
            con_int = int(constellation) if isinstance(constellation, (int, float)) and not isinstance(constellation, bool) else 0
            stored_chars.append(
                StoredCharacter(
                    key=key,
                    level=max(1, min(100, lv_int)),
                    constellation=max(0, min(6, con_int)),
                    element=str(entry.get("element") or "").strip(),
                )
            )
        return self.store.refresh_account(
            uid=uid,
            characters=stored_chars,
            nickname=nickname,
            server=server,
        )

    def import_good_json(
        self,
        good_path: str | Path,
        *,
        uid: str = "default",
        nickname: str = "",
        server: str = "",
    ) -> tuple[Any, bool, dict[str, int]]:
        """Import a GOOD.json into `accounts.db` (GameAccountStore + optional good_importer detail tables)."""
        path = Path(good_path)
        if not is_valid_good_json(path):
            raise ValueError(f"无效的 GOOD.json 文件: {path}")
        if self._good_sync_fn is None and hasattr(self.store, "auto_import_good"):
            result = self.store.auto_import_good(uid=uid, good_path=path)
            if result["status"] not in ("imported","unchanged"):
                raise ValueError(result["message"])
            self._record_good_import(path)
            return self.store.get_account(uid), result["changed"], result["counts"]
        from .local_good import owner_ids
        ids = owner_ids(path, json.loads(path.read_text(encoding="utf-8-sig")), data=self.db_path.parent)
        if ids and ids != {str(uid)}:
            raise ValueError("GOOD 账号与当前账号不一致")

        profile, changed = self._sync_good_into_store(
            uid=uid,
            good_path=path,
            nickname=nickname,
            server=server,
        )

        detailed_counts: dict[str, int] = {}
        good_importer = _load_staging_good_importer()
        if good_importer is not None:
            try:
                parsed = good_importer.parse_good_payload(path)
                if parsed.is_valid:
                    detailed_counts = good_importer.write_import_to_sqlite(
                        parsed,
                        self.db_path,
                        uid=uid,
                        replace_existing=True,
                        allow_warnings=True,
                    )
            except Exception as exc:
                # Never break core AccountStore import if optional detail tables fail
                _logger.warning("Optional good_importer detail sync failed for %s: %s", path, exc)
                detailed_counts = {}

        self._record_good_import(path)
        return profile, changed, detailed_counts

    def _record_good_import(self, path: Path) -> None:
        mtime = path.stat().st_mtime
        self._set_state(APP_STATE_LAST_GOOD_PATH, str(path.resolve()))
        self._set_state(APP_STATE_LAST_GOOD_MTIME, f"{mtime:.6f}")
        self._set_state(APP_STATE_LAST_SCAN_AT, _utc_now())

    def poll_and_import_latest(
        self,
        *,
        uid: str = "default",
        modified_after: float | None = None,
        timeout_sec: float = 0.0,
        poll_interval_sec: float = 0.5,
    ) -> tuple[Path | None, Any | None, bool, dict[str, int]]:
        """Watch `watch_dirs` for a newer valid GOOD.json and import it automatically."""
        scoped = self._good_sync_fn is None and hasattr(self.store, "auto_import_good")
        if scoped and modified_after is None:
            # A last-export time shared across accounts could hide a valid older file.
            modified_after = 0.0
        elif modified_after is None:
            raw_mtime = self._get_state(APP_STATE_LAST_GOOD_MTIME)
            modified_after = float(raw_mtime) if raw_mtime else 0.0

        deadline = time.monotonic() + max(0.0, timeout_sec)
        while True:
            if scoped:
                result = self.store.auto_import_good(uid=uid, search_dirs=self.watch_dirs,
                                                     modified_after=modified_after, include_path=True)
                if found := result.get("selected_path"):
                    self._record_good_import(found)
                    return found, self.store.get_account(uid), result["changed"], result["counts"]
            else:
                found = discover_latest_good_json(self.watch_dirs, modified_after=modified_after)
                if found is not None:
                    profile, changed, counts = self.import_good_json(found, uid=uid)
                    return found, profile, changed, counts
            if time.monotonic() >= deadline:
                return None, None, False, {}
            time.sleep(max(0.05, poll_interval_sec))

    # ------------------------------------------------------------------
    # Public workflows: first_run_auto_scan_once & trigger_manual_scan
    # ------------------------------------------------------------------

    def start_headless_export_async(
        self,
        *,
        uid: str = "default",
        trigger: str = "manual",
        user_confirmed: bool = False,
        timeout_sec: int = 180,
        settle_sec: int = 3,
        allow_gui_fallback: bool = False,
        auto_download: bool = False,
        skip_launch_if_good_exists: bool = False,
        on_complete: Callable[[IrminsulScanResult], None] | None = None,
    ) -> IrminsulScanResult:
        """Start a headless export in a background thread and return immediately."""
        norm_trigger = "auto_first_run" if trigger == "auto_first_run" else "manual"
        if norm_trigger == "auto_first_run" and not user_confirmed:
            return IrminsulScanResult(
                status="skipped_no_confirm",
                trigger=norm_trigger,
                uid=uid,
                headless_supported=self.has_headless_core(),
                requires_external_gui=False,
                message="未获得玩家确认启动，跳过首次自动扫描。",
            )

        with self._scan_lock:
            if norm_trigger == "auto_first_run":
                if self.is_initial_scan_done():
                    return IrminsulScanResult(
                        status="skipped_already_done",
                        trigger=norm_trigger,
                        uid=uid,
                        headless_supported=self.has_headless_core(),
                        requires_external_gui=False,
                        message="已完成过首次自动扫描（app_state.irminsul_initial_scan_done=1），不再自动扫描。请手动点击按钮触发。",
                    )
                if not self.accounts_is_empty():
                    self.mark_initial_scan_done()
                    return IrminsulScanResult(
                        status="skipped_not_empty",
                        trigger=norm_trigger,
                        uid=uid,
                        headless_supported=self.has_headless_core(),
                        requires_external_gui=False,
                        message="检测到 accounts.db 已有账号数据，已标记首次扫描完成，不再自动扫描。",
                    )

            with self._job_lock:
                if self._job_state.get("running"):
                    return IrminsulScanResult(
                        status="already_running",
                        trigger=norm_trigger,
                        uid=uid,
                        headless_supported=self.has_headless_core(),
                        requires_external_gui=False,
                        message="无头导出任务正在进行中，请等待完成或点击「取消导出」。",
                    )

            if skip_launch_if_good_exists:
                found, profile, changed, counts = self.poll_and_import_latest(
                    uid=uid,
                    timeout_sec=0.0,
                )
                if found is not None and profile is not None:
                    if norm_trigger == "auto_first_run":
                        self._claim_initial_scan_once()
                    msg = f"已自动识别并导入最新 GOOD.json（{len(profile.characters)} 名角色）。"
                    self._update_job_state(
                        running=False,
                        status="imported",
                        stage="done",
                        message=msg,
                        roster_count=len(profile.characters),
                        good_path=str(found),
                        last_error="",
                        trigger="import_only",
                        uid=uid,
                    )
                    return IrminsulScanResult(
                        status="imported",
                        trigger="import_only",
                        uid=uid,
                        good_path=str(found),
                        changed=changed,
                        roster_count=len(profile.characters),
                        detailed_counts=counts,
                        headless_supported=self.has_headless_core(),
                        requires_external_gui=False,
                        message=msg,
                    )

            if not self.has_headless_core():
                if not allow_gui_fallback:
                    msg = _headless_missing_message(self.headless_exe)
                    self._update_job_state(
                        running=False,
                        status="headless_missing",
                        stage="headless_missing",
                        event="",
                        message=msg,
                        packets=0,
                        elapsed_sec=0.0,
                        last_error="",
                        trigger=norm_trigger,
                        uid=uid,
                        roster_count=0,
                        good_path="",
                    )
                    return IrminsulScanResult(
                        status="headless_missing",
                        trigger=norm_trigger,
                        uid=uid,
                        exe_path=str(self.headless_exe),
                        requires_admin=not self.no_admin,
                        headless_supported=False,
                        requires_external_gui=False,
                        message=msg,
                    )
                if norm_trigger == "auto_first_run":
                    return self.first_run_auto_scan_once(
                        uid=uid,
                        user_confirmed=user_confirmed,
                        auto_download=auto_download,
                        wait_for_export_sec=0.0,
                        allow_gui_fallback=True,
                    )
                return self.trigger_manual_scan(
                    uid=uid,
                    auto_download=auto_download,
                    wait_for_export_sec=0.0,
                    allow_gui_fallback=True,
                )

            if not self.no_admin and not self._is_admin():
                msg = "无头抓包（pktmon）需要管理员权限。请右键以管理员身份运行 Pojun.exe，或在提权弹窗确认后再试。"
                self._update_job_state(
                    running=False,
                    status="requires_admin",
                    stage="requires_admin",
                    message=msg,
                    last_error=msg,
                    trigger=norm_trigger,
                    uid=uid,
                )
                return IrminsulScanResult(
                    status="requires_admin",
                    trigger=norm_trigger,
                    uid=uid,
                    exe_path=str(self.headless_exe),
                    requires_admin=True,
                    headless_supported=True,
                    requires_external_gui=False,
                    message=msg,
                )

            self._cancel_event = threading.Event()
            local_cancel = self._cancel_event
            self._job_started_monotonic = time.monotonic()
            with self._job_lock:
                self._job_state = {
                    "running": True,
                    "status": "running",
                    "stage": "starting",
                    "event": "started",
                    "message": "已启动无头导出任务，正在初始化抓包…",
                    "packets": 0,
                    "elapsed_sec": 0.0,
                    "last_error": "",
                    "trigger": norm_trigger,
                    "uid": uid,
                    "roster_count": 0,
                    "good_path": "",
                }

            def _worker() -> None:
                try:
                    res = self._run_headless_export(
                        uid=uid,
                        trigger=norm_trigger,
                        timeout_sec=int(timeout_sec) if timeout_sec >= 1 else 180,
                        settle_sec=max(0, int(settle_sec)),
                        cancel_event=local_cancel,
                    )
                except Exception as exc:
                    err_msg = redact_text(f"无头导出线程异常：{exc}")
                    _logger.exception("Headless export worker failed")
                    self._update_job_state(
                        running=False,
                        status="error",
                        stage="error",
                        message=err_msg,
                        last_error=err_msg,
                    )
                    res = IrminsulScanResult(
                        status="error",
                        trigger=norm_trigger,
                        uid=uid,
                        exe_path=str(self.headless_exe),
                        requires_admin=not self.no_admin,
                        headless_supported=True,
                        requires_external_gui=False,
                        message=err_msg,
                    )
                if on_complete is not None:
                    try:
                        on_complete(res)
                    except Exception:
                        pass

            worker = threading.Thread(
                target=_worker,
                name="tv-headless-export",
                daemon=True,
            )
            self._job_thread = worker
            worker.start()

        return IrminsulScanResult(
            status="started",
            trigger=norm_trigger,
            uid=uid,
            exe_path=str(self.headless_exe),
            requires_admin=not self.no_admin,
            headless_supported=True,
            requires_external_gui=False,
            message="已启动无头导出任务，正在初始化抓包…",
        )

    def first_run_auto_scan_once(
        self,
        *,
        uid: str = "default",
        user_confirmed: bool = False,
        auto_download: bool = False,
        wait_for_export_sec: float = 0.0,
        allow_gui_fallback: bool = False,
    ) -> IrminsulScanResult:
        """Run Irminsul auto-scan ONLY ONCE on first launch when accounts table is empty."""
        if not user_confirmed:
            return IrminsulScanResult(
                status="skipped_no_confirm",
                trigger="auto_first_run",
                uid=uid,
                headless_supported=self.has_headless_core(),
                requires_external_gui=False,
                message="未获得玩家确认启动，跳过首次自动扫描。",
            )
        with self._scan_lock:
            if self.is_initial_scan_done():
                return IrminsulScanResult(
                    status="skipped_already_done",
                    trigger="auto_first_run",
                    uid=uid,
                    headless_supported=self.has_headless_core(),
                    requires_external_gui=False,
                    message="已完成过首次自动扫描（app_state.irminsul_initial_scan_done=1），不再自动扫描。请手动点击按钮触发。",
                )
            if not self.accounts_is_empty():
                self.mark_initial_scan_done()
                return IrminsulScanResult(
                    status="skipped_not_empty",
                    trigger="auto_first_run",
                    uid=uid,
                    headless_supported=self.has_headless_core(),
                    requires_external_gui=False,
                    message="检测到 accounts.db 已有账号数据，已标记首次扫描完成，不再自动扫描。",
                )

            if self.has_headless_core():
                return self._run_headless_export(
                    uid=uid,
                    trigger="auto_first_run",
                    timeout_sec=int(wait_for_export_sec) if wait_for_export_sec >= 10 else 180,
                )

            if not allow_gui_fallback:
                msg = _headless_missing_message(self.headless_exe)
                self._update_job_state(
                    running=False,
                    status="headless_missing",
                    stage="headless_missing",
                    message=msg,
                    trigger="auto_first_run",
                    uid=uid,
                )
                return IrminsulScanResult(
                    status="headless_missing",
                    trigger="auto_first_run",
                    uid=uid,
                    exe_path=str(self.headless_exe),
                    requires_admin=not self.no_admin,
                    headless_supported=False,
                    requires_external_gui=False,
                    message=msg,
                )

            ok, guide = self.ensure_binary(auto_download=auto_download)
            if not ok:
                return IrminsulScanResult(
                    status="missing_binary",
                    trigger="auto_first_run",
                    uid=uid,
                    exe_path=str(self.irminsul_exe),
                    requires_external_gui=True,
                    message=guide.message if guide else "缺少 irminsul.exe",
                    guide=guide,
                )

            launch_started_at = time.time() - 1.0
            try:
                cmd = self._launch_process()
            except Exception as exc:
                _logger.warning("Irminsul first-run launch failed: %s", exc)
                return IrminsulScanResult(
                    status="error",
                    trigger="auto_first_run",
                    uid=uid,
                    exe_path=str(self.irminsul_exe),
                    command=self.build_command(),
                    requires_admin=not self.no_admin,
                    requires_external_gui=True,
                    message=f"启动 Irminsul 失败：{exc}",
                )

        found, profile, changed, counts = self.poll_and_import_latest(
            uid=uid,
            modified_after=launch_started_at,
            timeout_sec=wait_for_export_sec,
        )
        if found is not None and profile is not None:
            self._claim_initial_scan_once()
            return IrminsulScanResult(
                status="imported",
                trigger="auto_first_run",
                uid=uid,
                exe_path=str(self.irminsul_exe),
                command=cmd,
                good_path=str(found),
                changed=changed,
                roster_count=len(profile.characters),
                detailed_counts=counts,
                requires_admin=not self.no_admin,
                requires_external_gui=True,
                message=f"首次扫描已自动导入 GOOD.json（{len(profile.characters)} 名角色）。",
            )
        return IrminsulScanResult(
            status="launched_waiting_export",
            trigger="auto_first_run",
            uid=uid,
            exe_path=str(self.irminsul_exe),
            command=cmd,
            requires_admin=not self.no_admin,
            requires_external_gui=True,
            message="已显式启动外部 Irminsul 回退模式；导出 GOOD.json 后助手将自动识别导入（导入成功后才会标记首扫完成）。",
        )

    def trigger_manual_scan(
        self,
        *,
        uid: str = "default",
        auto_download: bool = False,
        wait_for_export_sec: float = 0.0,
        skip_launch_if_good_exists: bool = False,
        allow_gui_fallback: bool = False,
    ) -> IrminsulScanResult:
        """Manually run headless export (or explicit GUI fallback when allow_gui_fallback=True)."""
        with self._scan_lock:
            if skip_launch_if_good_exists:
                found, profile, changed, counts = self.poll_and_import_latest(
                    uid=uid,
                    timeout_sec=0.0,
                )
                if found is not None and profile is not None:
                    return IrminsulScanResult(
                        status="imported",
                        trigger="import_only",
                        uid=uid,
                        good_path=str(found),
                        changed=changed,
                        roster_count=len(profile.characters),
                        detailed_counts=counts,
                        headless_supported=self.has_headless_core(),
                        requires_external_gui=False,
                        message=f"已自动识别并导入最新 GOOD.json（{len(profile.characters)} 名角色）。",
                    )

            if self.has_headless_core():
                return self._run_headless_export(
                    uid=uid,
                    trigger="manual",
                    timeout_sec=int(wait_for_export_sec) if wait_for_export_sec >= 10 else 180,
                )

            if not allow_gui_fallback:
                msg = _headless_missing_message(self.headless_exe)
                self._update_job_state(
                    running=False,
                    status="headless_missing",
                    stage="headless_missing",
                    message=msg,
                    trigger="manual",
                    uid=uid,
                )
                return IrminsulScanResult(
                    status="headless_missing",
                    trigger="manual",
                    uid=uid,
                    exe_path=str(self.headless_exe),
                    requires_admin=not self.no_admin,
                    headless_supported=False,
                    requires_external_gui=False,
                    message=msg,
                )

            ok, guide = self.ensure_binary(auto_download=auto_download)
            if not ok:
                return IrminsulScanResult(
                    status="missing_binary",
                    trigger="manual",
                    uid=uid,
                    exe_path=str(self.irminsul_exe),
                    requires_external_gui=True,
                    message=guide.message if guide else "缺少 irminsul.exe",
                    guide=guide,
                )

            launch_started_at = time.time() - 1.0
            try:
                cmd = self._launch_process()
            except Exception as exc:
                _logger.warning("Irminsul manual launch failed: %s", exc)
                return IrminsulScanResult(
                    status="error",
                    trigger="manual",
                    uid=uid,
                    exe_path=str(self.irminsul_exe),
                    command=self.build_command(),
                    requires_admin=not self.no_admin,
                    requires_external_gui=True,
                    message=f"启动 Irminsul 失败：{exc}",
                )

        found, profile, changed, counts = self.poll_and_import_latest(
            uid=uid,
            modified_after=launch_started_at,
            timeout_sec=wait_for_export_sec,
        )
        if found is not None and profile is not None:
            return IrminsulScanResult(
                status="imported",
                trigger="manual",
                uid=uid,
                exe_path=str(self.irminsul_exe),
                command=cmd,
                good_path=str(found),
                changed=changed,
                roster_count=len(profile.characters),
                detailed_counts=counts,
                requires_admin=not self.no_admin,
                requires_external_gui=True,
                message=f"手动扫描完成并已自动导入 GOOD.json（{len(profile.characters)} 名角色）。",
            )
        return IrminsulScanResult(
            status="launched_waiting_export",
            trigger="manual",
            uid=uid,
            exe_path=str(self.irminsul_exe),
            command=cmd,
            requires_admin=not self.no_admin,
            requires_external_gui=True,
            message="已显式启动外部 Irminsul 回退模式；导出 GOOD.json 到监视目录后将自动导入 accounts.db。",
        )

    def get_status(self) -> dict[str, Any]:
        headless_bin = self.check_headless_binary(verify_sha256=True)
        headless_ok = bool(headless_bin.get("exists"))
        return {
            "binary": self.check_binary(verify_sha256=True),
            "headless_binary": headless_bin,
            "headless_supported": headless_ok,
            "requires_external_gui": False,
            "headless_event": dict(self._last_headless_event),
            "job": self.get_job_status(),
            "initial_scan_done": self.is_initial_scan_done(),
            "accounts_empty": self.accounts_is_empty(),
            "last_scan_at": self._get_state(APP_STATE_LAST_SCAN_AT) or "",
            "last_good_path": self._get_state(APP_STATE_LAST_GOOD_PATH) or "",
            "watch_dirs": [str(p) for p in self.watch_dirs],
            "capture_backend": self.capture_backend,
            "no_admin": self.no_admin,
            "release_info": dict(IRMINSUL_RELEASE_INFO),
        }
