"""Offline unit tests for game_locator.py using mocked filesystem, registry, and processes."""

from __future__ import annotations


import unittest
import sys
from pathlib import Path as _TestPath
_REPO_ROOT = _TestPath(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT), str(_REPO_ROOT / "pojun" / "pipeline")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Tuple

from game_locator import (
    FileMeta,
    GameLocator,
    classify_server_region,
    discover_all,
    parse_config_ini,
)


def _norm(path: str) -> str:
    s = path.strip().replace("/", "\\")
    if len(s) > 3:
        s = s.rstrip("\\")
    return s.lower()


@dataclass
class FakeLocatorBackend:
    """In-memory mock backend for Windows filesystem, registry, and processes."""

    running_processes: List[str] = field(default_factory=list)
    registry_entries: List[Tuple[str, Dict[str, str]]] = field(default_factory=list)
    drives: List[str] = field(default_factory=list)
    dirs: set[str] = field(default_factory=set)
    files: Dict[str, str] = field(default_factory=dict)  # norm_path -> content
    file_sizes: Dict[str, int] = field(default_factory=dict)
    env: Dict[str, str] = field(default_factory=dict)
    read_calls: List[str] = field(default_factory=list)

    def _ensure_parents(self, np: str) -> None:
        parts = np.split("\\")
        for i in range(1, len(parts)):
            parent = "\\".join(parts[:i])
            if len(parent) == 2 and parent.endswith(":"):
                parent += "\\"
            self.dirs.add(parent)

    def add_dir(self, path: str) -> None:
        np = _norm(path)
        self.dirs.add(np)
        self._ensure_parents(np)

    def add_file(self, path: str, content: str = "", size: Optional[int] = None) -> None:
        np = _norm(path)
        self.files[np] = content
        self.file_sizes[np] = size if size is not None else len(content.encode("utf-8"))
        self._ensure_parents(np)

    def list_running_process_paths(self, exe_names_lower: FrozenSet[str]) -> List[str]:
        return [
            p for p in self.running_processes
            if p.replace("/", "\\").rsplit("\\", 1)[-1].lower() in exe_names_lower
        ]

    def read_registry_entries(self) -> List[Tuple[str, Dict[str, str]]]:
        return list(self.registry_entries)

    def list_drives(self) -> List[str]:
        return list(self.drives)

    def exists(self, path: str) -> bool:
        np = _norm(path)
        return np in self.files or np in self.dirs

    def is_dir(self, path: str) -> bool:
        return _norm(path) in self.dirs

    def is_file(self, path: str) -> bool:
        return _norm(path) in self.files

    def list_dir(self, path: str) -> List[str]:
        np = _norm(path)
        prefix = np if np.endswith("\\") else np + "\\"
        children: set[str] = set()
        for entry in list(self.dirs) + list(self.files.keys()):
            if entry.startswith(prefix) and entry != np:
                rest = entry[len(prefix) :]
                child = rest.split("\\", 1)[0]
                if child:
                    children.add(child)
        return sorted(children)

    def read_text(self, path: str, max_bytes: int = 65536) -> Optional[str]:
        np = _norm(path)
        self.read_calls.append(np)
        content = self.files.get(np)
        if content is None:
            return None
        return content[:max_bytes]

    def stat_meta(self, path: str) -> Optional[FileMeta]:
        np = _norm(path)
        if np in self.files:
            return FileMeta(size_bytes=self.file_sizes.get(np, 0), modified_iso="2026-12-24T00:00:00+00:00")
        if np in self.dirs:
            return FileMeta(size_bytes=0, modified_iso="2026-12-24T00:00:00+00:00")
        return None

    def get_env(self, name: str) -> Optional[str]:
        return self.env.get(name)


# ---------------------------------------------------------------------------
# 1. config.ini & server classification
# ---------------------------------------------------------------------------


class TestGameLocator(unittest.TestCase):
    def test_parse_config_ini_official_and_bilibili(self) -> None:
        cn_cfg = "\ufeff[general]\nchannel=1\ncps=mihoyo\ngame_version=5.3.0\nsub_channel=1\n"
        parsed_cn = parse_config_ini(cn_cfg)
        assert parsed_cn["game_version"] == "5.3.0"
        assert classify_server_region("YuanShen.exe", parsed_cn) == "cn_official"

        bili_cfg = "channel=14\ncps=bilibili\ngame_version=5.3.0\nsub_channel=0\n"
        parsed_bili = parse_config_ini(bili_cfg)
        assert classify_server_region("YuanShen.exe", parsed_bili) == "cn_bilibili"

        global_cfg = "[general]\nchannel=1\ncps=os_asia\ngame_version=5.3.0\n"
        parsed_global = parse_config_ini(global_cfg)
        assert classify_server_region("GenshinImpact.exe", parsed_global) == "global"


    # ---------------------------------------------------------------------------
    # 2. Priority & deduplication: process > registry > common_dir
    # ---------------------------------------------------------------------------

    def test_discovery_priority_process_over_registry_over_common_dir(self) -> None:
        b = FakeLocatorBackend(
            drives=["C:\\", "D:\\"],
            running_processes=[r"D:\Games\Genshin Impact\Genshin Impact Game\YuanShen.exe"],
            registry_entries=[
                (
                    r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\原神",
                    {
                        "DisplayName": "原神",
                        "InstallPath": r"D:\Games\Genshin Impact",
                    },
                ),
                (
                    r"HKCU\SOFTWARE\miHoYo\HYP",
                    {
                        "GameInstallPath": r"C:\HoYoPlay\games\Genshin Impact Game",
                    },
                ),
            ],
        )
        # Process + Registry both point to D:\Games\Genshin Impact\Genshin Impact Game
        b.add_file(r"D:\Games\Genshin Impact\Genshin Impact Game\YuanShen.exe")
        b.add_file(
            r"D:\Games\Genshin Impact\Genshin Impact Game\config.ini",
            "[general]\nchannel=1\ncps=mihoyo\ngame_version=5.3.0\nsub_channel=1\n",
        )
        # Registry-only global install
        b.add_file(r"C:\HoYoPlay\games\Genshin Impact Game\GenshinImpact.exe")
        b.add_file(
            r"C:\HoYoPlay\games\Genshin Impact Game\config.ini",
            "[general]\nchannel=1\ncps=os_usa\ngame_version=5.3.0\nsub_channel=0\n",
        )

        report = GameLocator(backend=b).discover_all()
        assert report.primary_install is not None
        assert report.primary_install.discovery_source == "process"
        assert report.primary_install.server_region == "cn_official"
        assert report.primary_install.game_version == "5.3.0"
        assert len(report.installs) == 2
        assert report.installs[1].discovery_source == "registry"
        assert report.installs[1].server_region == "global"


    def test_discovery_from_common_dir_bilibili(self) -> None:
        b = FakeLocatorBackend(drives=["E:\\"])
        b.add_file(r"E:\Games\Genshin Impact\Genshin Impact Game\YuanShen.exe")
        b.add_file(
            r"E:\Games\Genshin Impact\Genshin Impact Game\config.ini",
            "[general]\nchannel=14\ncps=bilibili\ngame_version=5.2.0\nsub_channel=0\n",
        )

        report = GameLocator(backend=b).discover_all()
        assert report.primary_install is not None
        assert report.primary_install.discovery_source == "common_dir"
        assert report.primary_install.server_region == "cn_bilibili"
        assert report.primary_install.cps == "bilibili"
        assert report.primary_install.game_version == "5.2.0"


    def test_discovery_empty_returns_warning_not_crash(self) -> None:
        b = FakeLocatorBackend(drives=["C:\\"])
        report = GameLocator(backend=b).discover_all()
        assert report.primary_install is None
        assert report.installs == []
        assert len(report.warnings) == 1


    # ---------------------------------------------------------------------------
    # 3. Compliant local data source discovery & sensitive file exclusion
    # ---------------------------------------------------------------------------

    def test_discover_data_sources_and_skip_sensitive_files(self) -> None:
        b = FakeLocatorBackend(
            drives=["C:\\", "D:\\"],
            env={
                "LOCALAPPDATA": r"C:\Users\Demo\AppData\Local",
                "APPDATA": r"C:\Users\Demo\AppData\Roaming",
                "USERPROFILE": r"C:\Users\Demo",
            },
        )
        b.add_dir(r"C:\Users\Demo\AppData\Local\Snap.Hutao")
        b.add_dir(r"D:\Tools\BetterGI")
        b.add_dir(r"D:\Tools\Starward")
        b.add_dir(r"D:\Tools\yas")
        b.add_dir(r"D:\Tools\Irminsul")
        b.add_file(r"C:\Users\Demo\Downloads\genshin_GOOD_export.json", '{"format":"GOOD"}', size=1024)
        # Sensitive files that MUST be ignored and NEVER read
        b.add_file(r"C:\Users\Demo\AppData\Local\Snap.Hutao\cookies.db", "SECRET_COOKIE")
        b.add_file(r"C:\Users\Demo\Downloads\good_auth_token.json", "SECRET_TOKEN")

        payload = discover_all(backend=b)
        # Must be cleanly JSON-serializable
        text = json.dumps(payload, ensure_ascii=False)
        decoded = json.loads(text)

        tools_found = {item["tool"] for item in decoded["data_sources"]}
        assert {"good_json", "snap_hutao", "bettergi", "starward", "yas", "irminsul"}.issubset(
            tools_found
        )

        paths_found = [item["path"].lower() for item in decoded["data_sources"]]
        assert any("genshin_good_export.json" in p for p in paths_found)
        assert all("cookie" not in p and "token" not in p for p in paths_found)
        assert all(item["read_only_metadata_only"] is True for item in decoded["data_sources"])

        # Verify read_text was NEVER called on any data source JSON or sensitive file
        assert all("good_export" not in p for p in b.read_calls)
        assert all("cookie" not in p and "token" not in p for p in b.read_calls)


    def test_compliance_static_check_read_only(self) -> None:
        src = (_REPO_ROOT / "pojun" / "pipeline" / "game_locator.py").read_text(encoding="utf-8")
        code_lines = [
            line for line in src.splitlines()
            if not line.lstrip().startswith("#")
        ]
        joined = "\n".join(code_lines)
        for forbidden in (
            "ReadProcessMemory",
            "WriteProcessMemory",
            "CreateRemoteThread",
            "SetValueEx",
            "CreateKey",
            'open(path, "w"',
            "open(path, 'w'",
        ):
            assert forbidden not in joined, f"Forbidden operation found in game_locator.py: {forbidden}"


if __name__ == "__main__":
    unittest.main()
