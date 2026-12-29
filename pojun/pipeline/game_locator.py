"""Automatic read-only game path and compliant data source locator for ``Pojun-Genshin-Assistant``.

Compliance Red Lines (strictly enforced):
- Strictly READ-ONLY: zero file writes, zero registry writes, zero game file edits.
- Zero Cookie / credential / token reads: sensitive filenames are explicitly blocked.
- Zero memory read/write: process path lookup uses ``PROCESS_QUERY_LIMITED_INFORMATION``
  with ``QueryFullProcessImageNameW`` only.
- Zero hardcoding of personal paths, usernames, UIDs, or specific rosters.

Discovery priority for Genshin Impact installations:
1. Running process path (``YuanShen.exe`` / ``GenshinImpact.exe``)
2. Windows Registry uninstall entries & HoYoPlay / miHoYo launcher records
3. Common directories across all available drive letters
"""

from __future__ import annotations

import configparser
import ctypes
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import PureWindowsPath
from typing import Dict, FrozenSet, List, Optional, Protocol, Tuple

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SCHEMA_VERSION: str = "1.0.0"

GAME_EXES: FrozenSet[str] = frozenset({"YuanShen.exe", "GenshinImpact.exe"})
GAME_EXES_LOWER: FrozenSet[str] = frozenset(name.lower() for name in GAME_EXES)

# Relative sub-folders commonly holding Genshin Impact under each drive root
COMMON_PARENT_DIRS: Tuple[str, ...] = (
    "",
    "Program Files",
    "Program Files (x86)",
    "Games",
    "Game",
    "HoYoPlay",
    "HoYoPlay/games",
    "miHoYo Launcher",
    "miHoYo Launcher/games",
)

GAME_DIR_KEYWORDS: Tuple[str, ...] = (
    "genshin impact",
    "yuanshen",
    "原神",
    "mihoyo",
    "hoyoplay",
)

# Registry paths inspected strictly with KEY_READ
REGISTRY_ROOT_SPECS: Tuple[Tuple[str, str], ...] = (
    ("HKLM", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKLM", r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKCU", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKCU", r"SOFTWARE\miHoYo\HYP"),
    ("HKLM", r"SOFTWARE\miHoYo\HYP"),
    ("HKCU", r"SOFTWARE\Cognosphere\HYP"),
    ("HKCU", r"SOFTWARE\miHoYo\原神"),
    ("HKCU", r"SOFTWARE\miHoYo\Genshin Impact"),
)

# Filenames/substrings strictly excluded from any read or export scan
SENSITIVE_NAME_PATTERNS: Tuple[str, ...] = (
    "cookie",
    "token",
    "credential",
    "authkey",
    "auth_key",
    "password",
    "passwd",
    "secret",
    "login",
    "session",
    "webcache",
    "local state",
    "accounts.db",
)

# Process query limited info (image path metadata only, ZERO memory read)
PROCESS_QUERY_LIMITED_INFORMATION: int = 0x1000
TH32CS_SNAPPROCESS: int = 0x00000002

SOURCE_PRIORITY: Dict[str, int] = {
    "process": 0,
    "registry": 1,
    "common_dir": 2,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _norm_win_path(raw: str) -> str:
    """Normalize Windows-style path slashes without mutating case."""
    cleaned = raw.strip().strip('"').strip("'").replace("/", "\\")
    # Remove trailing backslash except drive root like C:\
    if len(cleaned) > 3:
        cleaned = cleaned.rstrip("\\")
    return cleaned


def _canon_key(raw: str) -> str:
    """Case-insensitive canonical key for deduplication."""
    return _norm_win_path(raw).lower()


def _join_win(base: str, *parts: str) -> str:
    p = PureWindowsPath(_norm_win_path(base))
    for part in parts:
        if part:
            p = p / part.replace("/", "\\")
    return str(p)


def _parent_win(path: str) -> str:
    return str(PureWindowsPath(_norm_win_path(path)).parent)


def _basename_win(path: str) -> str:
    return PureWindowsPath(_norm_win_path(path)).name


def _is_sensitive_name(name_or_path: str) -> bool:
    """Return True if filename or path segment may contain credentials/cookies."""
    low = name_or_path.lower().replace("/", "\\")
    base = low.rsplit("\\", 1)[-1]
    return any(pat in base for pat in SENSITIVE_NAME_PATTERNS)


def parse_config_ini(text: str) -> Dict[str, str]:
    """Parse Genshin ``config.ini`` robustly (handles BOM & missing section headers)."""
    if not text:
        return {}
    cleaned = text.lstrip("\ufeff").strip()
    if not cleaned:
        return {}
    if not cleaned.startswith("["):
        cleaned = "[general]\n" + cleaned
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # preserve original key casing
    try:
        parser.read_string(cleaned)
    except configparser.Error:
        return {}
    out: Dict[str, str] = {}
    for section in parser.sections():
        for k, v in parser.items(section):
            out[k.strip().lower()] = v.strip()
    return out


def classify_server_region(
    exe_name: str,
    config: Dict[str, str],
) -> str:
    """Classify server edition from executable name and ``config.ini`` metadata."""
    low_exe = exe_name.lower()
    channel = config.get("channel", "")
    cps = config.get("cps", "").lower()

    if low_exe == "genshinimpact.exe" or cps.startswith("os_") or "hoyoverse" in cps:
        return "global"
    if channel == "14" or "bilibili" in cps:
        return "cn_bilibili"
    if channel == "1" or "mihoyo" in cps or low_exe == "yuanshen.exe":
        return "cn_official"
    return "unknown"


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FileMeta:
    """Read-only file/directory metadata (never reads contents)."""

    size_bytes: int
    modified_iso: str


@dataclass(frozen=True)
class GameInstall:
    """Discovered Genshin Impact installation metadata."""

    install_path: str
    exe_path: str
    exe_name: str
    server_region: str
    channel: Optional[str]
    sub_channel: Optional[str]
    cps: Optional[str]
    game_version: Optional[str]
    config_ini_path: Optional[str]
    has_config_ini: bool
    discovery_source: str  # "process" | "registry" | "common_dir"

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class DataSourceHit:
    """Discovered local compliant data source or export file (metadata only)."""

    tool: str
    path: str
    kind: str  # "file" | "directory"
    size_bytes: Optional[int]
    modified_iso: Optional[str]
    note: str
    read_only_metadata_only: bool = True

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass
class DiscoveryReport:
    """JSON-serializable result returned by ``discover_all()``."""

    schema_version: str
    generated_at_iso: str
    platform: str
    primary_install: Optional[GameInstall]
    installs: List[GameInstall] = field(default_factory=list)
    data_sources: List[DataSourceHit] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    compliance: Dict[str, bool] = field(
        default_factory=lambda: {
            "read_only": True,
            "zero_memory_read": True,
            "zero_cookie_or_credential_read": True,
            "zero_game_file_modification": True,
        }
    )

    def to_dict(self) -> Dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "generated_at_iso": self.generated_at_iso,
            "platform": self.platform,
            "primary_install": self.primary_install.to_dict() if self.primary_install else None,
            "installs": [item.to_dict() for item in self.installs],
            "data_sources": [item.to_dict() for item in self.data_sources],
            "warnings": list(self.warnings),
            "compliance": dict(self.compliance),
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


# ---------------------------------------------------------------------------
# Backend Protocol (Cleanly mockable for offline pytest)
# ---------------------------------------------------------------------------

class LocatorBackend(Protocol):
    """Read-only OS discovery boundary mocked during offline unit tests."""

    def list_running_process_paths(self, exe_names_lower: FrozenSet[str]) -> List[str]: ...
    def read_registry_entries(self) -> List[Tuple[str, Dict[str, str]]]: ...
    def list_drives(self) -> List[str]: ...
    def exists(self, path: str) -> bool: ...
    def is_dir(self, path: str) -> bool: ...
    def is_file(self, path: str) -> bool: ...
    def list_dir(self, path: str) -> List[str]: ...
    def read_text(self, path: str, max_bytes: int = 65536) -> Optional[str]: ...
    def stat_meta(self, path: str) -> Optional[FileMeta]: ...
    def get_env(self, name: str) -> Optional[str]: ...


# ---------------------------------------------------------------------------
# Real Read-Only Windows Backend
# ---------------------------------------------------------------------------

class WindowsLocatorBackend:
    """Read-only Windows implementation using stdlib ``winreg`` and ``ctypes``."""

    def list_running_process_paths(self, exe_names_lower: FrozenSet[str]) -> List[str]:
        if sys.platform != "win32":
            return []
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return []

        paths: List[str] = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                exe_name = entry.szExeFile.lower()
                if exe_name in exe_names_lower:
                    h_proc = kernel32.OpenProcess(
                        PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID
                    )
                    if h_proc:
                        try:
                            buf = ctypes.create_unicode_buffer(1024)
                            size = wintypes.DWORD(len(buf))
                            if kernel32.QueryFullProcessImageNameW(
                                h_proc, 0, buf, ctypes.byref(size)
                            ):
                                paths.append(buf.value)
                        finally:
                            kernel32.CloseHandle(h_proc)
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
        return paths

    def read_registry_entries(self) -> List[Tuple[str, Dict[str, str]]]:
        if sys.platform != "win32":
            return []
        import winreg

        hive_map = {
            "HKLM": winreg.HKEY_LOCAL_MACHINE,
            "HKCU": winreg.HKEY_CURRENT_USER,
        }
        results: List[Tuple[str, Dict[str, str]]] = []
        for hive_name, subkey in REGISTRY_ROOT_SPECS:
            hive = hive_map.get(hive_name)
            if hive is None:
                continue
            try:
                with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
                    self._collect_key_values(winreg, key, f"{hive_name}\\{subkey}", results)
                    num_subkeys, _, _ = winreg.QueryInfoKey(key)
                    for i in range(num_subkeys):
                        try:
                            child_name = winreg.EnumKey(key, i)
                            with winreg.OpenKey(key, child_name, 0, winreg.KEY_READ) as ckey:
                                self._collect_key_values(
                                    winreg, ckey, f"{hive_name}\\{subkey}\\{child_name}", results
                                )
                        except OSError:
                            continue
            except OSError:
                continue
        return results

    @staticmethod
    def _collect_key_values(
        winreg_mod: object,
        key: object,
        full_key_name: str,
        out: List[Tuple[str, Dict[str, str]]],
    ) -> None:
        try:
            _, num_values, _ = winreg_mod.QueryInfoKey(key)  # type: ignore[attr-defined]
        except OSError:
            return
        vals: Dict[str, str] = {}
        for i in range(num_values):
            try:
                name, value, _ = winreg_mod.EnumValue(key, i)  # type: ignore[attr-defined]
                if isinstance(value, str) and value.strip():
                    vals[name] = value.strip()
            except OSError:
                continue
        if vals:
            out.append((full_key_name, vals))

    def list_drives(self) -> List[str]:
        if sys.platform != "win32":
            return []
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        drives: List[str] = []
        for idx in range(26):
            if mask & (1 << idx):
                drives.append(f"{chr(65 + idx)}:\\")
        return drives

    def exists(self, path: str) -> bool:
        return os.path.exists(path)

    def is_dir(self, path: str) -> bool:
        return os.path.isdir(path)

    def is_file(self, path: str) -> bool:
        return os.path.isfile(path)

    def list_dir(self, path: str) -> List[str]:
        try:
            return os.listdir(path)
        except OSError:
            return []

    def read_text(self, path: str, max_bytes: int = 65536) -> Optional[str]:
        # Hard guard: never read sensitive files (cookies/tokens/credentials)
        if _is_sensitive_name(path):
            return None
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                return fh.read(max_bytes)
        except OSError:
            return None

    def stat_meta(self, path: str) -> Optional[FileMeta]:
        try:
            st = os.stat(path)
            mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
            return FileMeta(size_bytes=int(st.st_size), modified_iso=mtime)
        except OSError:
            return None

    def get_env(self, name: str) -> Optional[str]:
        return os.environ.get(name)


# ---------------------------------------------------------------------------
# GameLocator
# ---------------------------------------------------------------------------

class GameLocator:
    """Read-only locator for Genshin Impact installs and compliant local data sources."""

    def __init__(self, backend: Optional[LocatorBackend] = None) -> None:
        self.backend: LocatorBackend = backend if backend is not None else WindowsLocatorBackend()

    # ---- Step 1: Game Install Inspection ----

    def _inspect_install_dir(
        self,
        install_dir: str,
        discovery_source: str,
        explicit_exe_path: Optional[str] = None,
    ) -> Optional[GameInstall]:
        norm_dir = _norm_win_path(install_dir)
        exe_path: Optional[str] = None
        exe_name: Optional[str] = None

        if explicit_exe_path and self.backend.is_file(explicit_exe_path):
            cand_name = _basename_win(explicit_exe_path)
            if cand_name.lower() in GAME_EXES_LOWER:
                exe_path = _norm_win_path(explicit_exe_path)
                exe_name = cand_name

        if exe_path is None:
            for candidate in ("YuanShen.exe", "GenshinImpact.exe"):
                full = _join_win(norm_dir, candidate)
                if self.backend.is_file(full):
                    exe_path = full
                    exe_name = candidate
                    break

        if exe_path is None or exe_name is None:
            return None

        # Inspect config.ini (install dir first, then parent launcher dir fallback)
        config_ini_path: Optional[str] = None
        config_data: Dict[str, str] = {}
        for ini_candidate in (
            _join_win(norm_dir, "config.ini"),
            _join_win(_parent_win(norm_dir), "config.ini"),
        ):
            if self.backend.is_file(ini_candidate):
                text = self.backend.read_text(ini_candidate, max_bytes=32768)
                if text is not None:
                    parsed = parse_config_ini(text)
                    if parsed:
                        config_ini_path = ini_candidate
                        config_data = parsed
                        break

        server_region = classify_server_region(exe_name, config_data)
        return GameInstall(
            install_path=norm_dir,
            exe_path=exe_path,
            exe_name=exe_name,
            server_region=server_region,
            channel=config_data.get("channel") or None,
            sub_channel=config_data.get("sub_channel") or None,
            cps=config_data.get("cps") or None,
            game_version=config_data.get("game_version") or None,
            config_ini_path=config_ini_path,
            has_config_ini=config_ini_path is not None,
            discovery_source=discovery_source,
        )

    def _discover_from_processes(self) -> List[GameInstall]:
        hits: List[GameInstall] = []
        for proc_path in self.backend.list_running_process_paths(GAME_EXES_LOWER):
            if not proc_path:
                continue
            install_dir = _parent_win(proc_path)
            inst = self._inspect_install_dir(
                install_dir, discovery_source="process", explicit_exe_path=proc_path
            )
            if inst is not None:
                hits.append(inst)
        return hits

    @staticmethod
    def _extract_paths_from_registry_entry(
        key_name: str, values: Dict[str, str]
    ) -> List[str]:
        low_key = key_name.lower()
        display_name = values.get("DisplayName", "").lower()
        relevant = any(
            kw in low_key or kw in display_name
            for kw in ("genshin", "yuanshen", "原神", "mihoyo", "hoyoplay", "hyp")
        )
        if not relevant:
            return []

        candidates: List[str] = []
        for field_name, raw_val in values.items():
            low_field = field_name.lower()
            if low_field in (
                "installpath",
                "installlocation",
                "gameinstallpath",
                "displayicon",
                "uninstallstring",
            ):
                cleaned = raw_val.strip().strip('"')
                # Strip trailing icon index like ",0"
                cleaned = re.sub(r",\d+$", "", cleaned)
                if cleaned.lower().endswith(".exe"):
                    cleaned = _parent_win(cleaned)
                candidates.append(_norm_win_path(cleaned))
                # Launcher install dirs often keep actual game inside "Genshin Impact Game"
                candidates.append(_join_win(cleaned, "Genshin Impact Game"))
                candidates.append(_join_win(cleaned, "games", "Genshin Impact Game"))
        return candidates

    def _discover_from_registry(self) -> List[GameInstall]:
        hits: List[GameInstall] = []
        for key_name, values in self.backend.read_registry_entries():
            for cand_dir in self._extract_paths_from_registry_entry(key_name, values):
                if not self.backend.is_dir(cand_dir):
                    continue
                inst = self._inspect_install_dir(cand_dir, discovery_source="registry")
                if inst is not None:
                    hits.append(inst)
        return hits

    def _discover_from_common_dirs(self) -> List[GameInstall]:
        hits: List[GameInstall] = []
        for drive in self.backend.list_drives():
            for rel_parent in COMMON_PARENT_DIRS:
                parent_dir = _join_win(drive, rel_parent) if rel_parent else _norm_win_path(drive)
                if not self.backend.is_dir(parent_dir):
                    continue

                # Check direct executable inside parent_dir (e.g., D:\Games\YuanShen.exe)
                direct = self._inspect_install_dir(parent_dir, discovery_source="common_dir")
                if direct is not None:
                    hits.append(direct)

                for child in self.backend.list_dir(parent_dir):
                    if _is_sensitive_name(child):
                        continue
                    low_child = child.lower()
                    if not any(kw in low_child for kw in GAME_DIR_KEYWORDS):
                        continue
                    child_dir = _join_win(parent_dir, child)
                    if not self.backend.is_dir(child_dir):
                        continue

                    inst = self._inspect_install_dir(child_dir, discovery_source="common_dir")
                    if inst is not None:
                        hits.append(inst)
                        continue

                    # Check one level deeper (e.g. "Genshin Impact\Genshin Impact Game")
                    for grand in self.backend.list_dir(child_dir):
                        if _is_sensitive_name(grand):
                            continue
                        grand_dir = _join_win(child_dir, grand)
                        if not self.backend.is_dir(grand_dir):
                            continue
                        nested = self._inspect_install_dir(
                            grand_dir, discovery_source="common_dir"
                        )
                        if nested is not None:
                            hits.append(nested)
        return hits

    def discover_installs(self) -> List[GameInstall]:
        """Discover and deduplicate Genshin Impact installs ordered by priority."""
        raw_hits: List[GameInstall] = []
        raw_hits.extend(self._discover_from_processes())
        raw_hits.extend(self._discover_from_registry())
        raw_hits.extend(self._discover_from_common_dirs())

        dedup: Dict[str, GameInstall] = {}
        for item in raw_hits:
            key = _canon_key(item.install_path)
            existing = dedup.get(key)
            if existing is None or SOURCE_PRIORITY.get(item.discovery_source, 99) < SOURCE_PRIORITY.get(
                existing.discovery_source, 99
            ):
                dedup[key] = item

        ordered = sorted(
            dedup.values(),
            key=lambda x: (SOURCE_PRIORITY.get(x.discovery_source, 99), x.install_path.lower()),
        )
        return ordered

    # ---- Step 2: Compliant Local Data Source Discovery (Metadata Only) ----

    def _add_hit_if_exists(
        self,
        hits: List[DataSourceHit],
        seen: set[str],
        *,
        tool: str,
        path: str,
        note: str,
    ) -> None:
        if _is_sensitive_name(path):
            return
        norm = _norm_win_path(path)
        key = f"{tool}:{_canon_key(norm)}"
        if key in seen:
            return
        is_f = self.backend.is_file(norm)
        is_d = self.backend.is_dir(norm) if not is_f else False
        if not (is_f or is_d):
            return
        meta = self.backend.stat_meta(norm)
        seen.add(key)
        hits.append(
            DataSourceHit(
                tool=tool,
                path=norm,
                kind="file" if is_f else "directory",
                size_bytes=meta.size_bytes if meta else None,
                modified_iso=meta.modified_iso if meta else None,
                note=note,
                read_only_metadata_only=True,
            )
        )

    def _scan_good_json(
        self,
        folder: str,
        hits: List[DataSourceHit],
        seen: set[str],
        max_depth: int = 2,
    ) -> None:
        if max_depth < 0 or not self.backend.is_dir(folder):
            return
        for name in self.backend.list_dir(folder):
            if _is_sensitive_name(name):
                continue
            full = _join_win(folder, name)
            low = name.lower()
            if self.backend.is_file(full) and low.endswith(".json") and "good" in low:
                self._add_hit_if_exists(
                    hits,
                    seen,
                    tool="good_json",
                    path=full,
                    note="检测到 GOOD 格式 JSON 导出文件（仅元数据，未读取内容）",
                )
            elif max_depth > 0 and self.backend.is_dir(full):
                if any(kw in low for kw in ("good", "hutao", "bettergi", "starward", "yas", "irminsul", "export", "genshin")):
                    self._scan_good_json(full, hits, seen, max_depth=max_depth - 1)

    def discover_data_sources(self) -> List[DataSourceHit]:
        """Discover local compliant third-party tool directories and GOOD.json exports."""
        hits: List[DataSourceHit] = []
        seen: set[str] = set()

        local_app = self.backend.get_env("LOCALAPPDATA") or ""
        roaming_app = self.backend.get_env("APPDATA") or ""
        user_profile = self.backend.get_env("USERPROFILE") or ""

        # Known read-only tool data directories (no cookie/credential reads)
        tool_dirs: List[Tuple[str, str, str]] = []
        if local_app:
            tool_dirs.extend(
                [
                    ("snap_hutao", _join_win(local_app, "Snap.Hutao"), "Snap Hutao 数据目录"),
                    ("snap_hutao", _join_win(local_app, "Hutao"), "Snap Hutao 数据目录"),
                    ("bettergi", _join_win(local_app, "BetterGI"), "BetterGI 数据目录"),
                    ("starward", _join_win(local_app, "Starward"), "Starward 数据目录"),
                    ("yas", _join_win(local_app, "yas"), "Yas 扫描器目录"),
                    ("irminsul", _join_win(local_app, "Irminsul"), "Irminsul 数据目录"),
                ]
            )
        if roaming_app:
            tool_dirs.extend(
                [
                    ("snap_hutao", _join_win(roaming_app, "Snap.Hutao"), "Snap Hutao Roaming 目录"),
                    ("bettergi", _join_win(roaming_app, "BetterGI"), "BetterGI Roaming 目录"),
                    ("starward", _join_win(roaming_app, "Starward"), "Starward Roaming 目录"),
                    ("irminsul", _join_win(roaming_app, "Irminsul"), "Irminsul Roaming 目录"),
                ]
            )
        if user_profile:
            for sub in ("Documents", "Downloads", "Desktop"):
                scan_root = _join_win(user_profile, sub)
                self._scan_good_json(scan_root, hits, seen, max_depth=2)
                for tool, folder_name in (
                    ("snap_hutao", "Hutao"),
                    ("bettergi", "BetterGI"),
                    ("starward", "Starward"),
                    ("yas", "Yas"),
                    ("irminsul", "Irminsul"),
                ):
                    tool_dirs.append(
                        (tool, _join_win(scan_root, folder_name), f"{folder_name} 用户目录")
                    )

        # Also check portable installations under drive roots
        for drive in self.backend.list_drives():
            for parent in ("", "Games", "Tools", "Program Files"):
                base = _join_win(drive, parent) if parent else _norm_win_path(drive)
                if not self.backend.is_dir(base):
                    continue
                for child in self.backend.list_dir(base):
                    if _is_sensitive_name(child):
                        continue
                    low = child.lower()
                    full = _join_win(base, child)
                    if not self.backend.is_dir(full):
                        continue
                    if "hutao" in low:
                        tool_dirs.append(("snap_hutao", full, "Snap Hutao 便携/安装目录"))
                    elif "bettergi" in low:
                        tool_dirs.append(("bettergi", full, "BetterGI 便携/安装目录"))
                    elif "starward" in low:
                        tool_dirs.append(("starward", full, "Starward 便携/安装目录"))
                    elif low == "yas" or low.startswith("yas-") or low.startswith("yas_"):
                        tool_dirs.append(("yas", full, "Yas 便携/扫描器目录"))
                    elif "irminsul" in low:
                        tool_dirs.append(("irminsul", full, "Irminsul 便携/安装目录"))

        for tool, path, note in tool_dirs:
            self._add_hit_if_exists(hits, seen, tool=tool, path=path, note=note)
            if self.backend.is_dir(path):
                self._scan_good_json(path, hits, seen, max_depth=1)

        hits.sort(key=lambda h: (h.tool, h.kind != "file", h.path.lower()))
        return hits

    # ---- Unified Public API ----

    def discover_all(self) -> DiscoveryReport:
        """Run full read-only discovery and return a JSON-serializable report."""
        warnings: List[str] = []
        installs = self.discover_installs()
        if not installs:
            warnings.append("未在运行进程、注册表或常见磁盘目录中检测到原神安装路径。")
        data_sources = self.discover_data_sources()

        return DiscoveryReport(
            schema_version=SCHEMA_VERSION,
            generated_at_iso=datetime.now(timezone.utc).isoformat(),
            platform=sys.platform,
            primary_install=installs[0] if installs else None,
            installs=installs,
            data_sources=data_sources,
            warnings=warnings,
        )


def discover_all(backend: Optional[LocatorBackend] = None) -> Dict[str, object]:
    """Convenience function returning a JSON-serializable discovery dictionary."""
    return GameLocator(backend=backend).discover_all().to_dict()
