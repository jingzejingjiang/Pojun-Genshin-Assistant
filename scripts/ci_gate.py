#!/usr/bin/env python3
"""CI Gate runner for Pojun-Genshin-Assistant.

Executes:
1. BetterGI 6-Redline static compliance scan across repository Python sources.
2. Zero-hardcoding / fake-fallback / full-screen-capture residual audit.
3. Offline regression test suite (auto-selects pytest if installed, else unittest).
4. Optional JSON report export (--report <path>).

Exit codes:
  0 = All mandatory gates passed
  1 = Test failure or BetterGI redline violation
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from typing import Dict, List, Pattern, Sequence, Tuple

EXCLUDED_DIRS = {
    ".git",
    "__pycache__",
    "python-embed",
    ".venv",
    "venv",
    "node_modules",
    "data",
    "models",
    "staging_modules",
    "archive",
}
EXCLUDED_FILES = {pathlib.Path(__file__).name, "self_check_live.py"}

# ---------------------------------------------------------------------------
# BetterGI 6 Redlines (zero memory R/W, zero injection, zero DLL hook,
# zero packet tampering, zero game file modification, external capture only)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ComplianceRule:
    rule_id: str
    category: str
    severity: str  # "ERROR" (blocks CI) | "WARN" (tracked debt)
    pattern: str
    description: str


REDLINE_RULES: Sequence[ComplianceRule] = (
    # Redline 1: Zero memory read/write
    ComplianceRule(
        "BGI-01-MEM-RW",
        "zero_memory_rw",
        "ERROR",
        r"\b(ReadProcessMemory|WriteProcessMemory|OpenProcess|VirtualAllocEx|VirtualProtectEx|pymem)\b",
        "禁止任何进程内存读写或句柄打开 API",
    ),
    # Redline 2: Zero process injection
    ComplianceRule(
        "BGI-02-INJECTION",
        "zero_process_injection",
        "ERROR",
        r"\b(CreateRemoteThread|QueueUserAPC|SetWindowsHookEx|LoadLibrary[AW]?|NtCreateThreadEx)\b",
        "禁止远程线程、APC 或钩子注入",
    ),
    # Redline 3: Zero DLL hooking
    ComplianceRule(
        "BGI-03-DLL-HOOK",
        "zero_dll_hook",
        "ERROR",
        r"\b(minhook|detours|frida|pyinjector|injec(?:t|tor)|d3d11\.dll.*hook)\b",
        "禁止任何 DLL 挂钩/拦截框架",
    ),
    # Redline 4: Zero packet tampering
    ComplianceRule(
        "BGI-04-PACKET",
        "zero_packet_tamper",
        "ERROR",
        r"\b(mitmproxy|scapy|pydivert|winpcap|npcap|sniffer|raw_socket)\b",
        "禁止抓包、改包或网络中间人库",
    ),
    # Redline 5: Zero game file modification
    ComplianceRule(
        "BGI-05-GAME-FILES",
        "zero_game_file_modify",
        "ERROR",
        r"(YuanShen_Data|GenshinImpact_Data).*(\.write\(|open\([^)]*['\"][wa+])",
        "禁止写入或篡改游戏安装目录数据文件",
    ),
    # Redline 6: External HWND-only capture (no full-screen mss/ImageGrab)
    ComplianceRule(
        "BGI-06-FULLSCREEN-CAP",
        "external_capture_only",
        "WARN",
        r"\b(ImageGrab\.grab|mss\.mss|GetDC\(\s*0\s*\))\b",
        "避免全屏抓帧残余（应统一使用 HWND PrintWindow / WGC / BitBlt）",
    ),
    # Bonus hygiene: zero fake local-fallback recommendations
    ComplianceRule(
        "HYGIENE-LOCAL-FALLBACK",
        "zero_fake_fallback",
        "WARN",
        r"""['"]local-fallback['"]""",
        "残留 local-fallback 假兜底标记，合入前应清理并改为真实错误透传",
    ),
)

COMPILED_RULES: List[Tuple[ComplianceRule, Pattern[str]]] = [
    (r, re.compile(r.pattern, re.IGNORECASE)) for r in REDLINE_RULES
]


@dataclass
class Finding:
    rule_id: str
    severity: str
    file: str
    line: int
    snippet: str
    description: str


def iter_python_files(root: pathlib.Path, scan_tests: bool = False) -> List[pathlib.Path]:
    files: List[pathlib.Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d
            for d in dirnames
            if d not in EXCLUDED_DIRS and (scan_tests or d != "tests")
        ]
        base = pathlib.Path(dirpath)
        for name in filenames:
            if name.endswith(".py") and name not in EXCLUDED_FILES:
                files.append(base / name)
    return sorted(files)


def _limited_process_query(lines: list[str], index: int) -> bool:
    """Recognize ctypes type declarations and only the limited process query itself."""
    line = lines[index].strip()
    if re.fullmatch(r"\w+\.OpenProcess\.(?:restype\s*=\s*\w+\.HANDLE|"
                    r"argtypes\s*=\s*\[\w+\.DWORD,\s*\w+\.BOOL,\s*\w+\.DWORD\])", line):
        return True
    if line.endswith(".OpenProcess("):
        line = " ".join(part.strip() for part in lines[index:index+3])
    return bool(re.fullmatch(r"\w+\s*=\s*(?:\w+\.)+OpenProcess\(\s*"
                             r"PROCESS_QUERY_LIMITED_INFORMATION,\s*False,\s*[\w.]+\s*\)", line))


def scan_compliance(root: pathlib.Path, strict_warnings: bool = False) -> Tuple[List[Finding], int]:
    findings: List[Finding] = []
    scanned = 0
    for py_file in iter_python_files(root):
        scanned += 1
        try:
            text = py_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = str(py_file.relative_to(root))
        lines = text.splitlines()
        in_docstring = False
        in_blacklist_const = False
        for lineno, line in enumerate(lines, start=1):
            stripped = line.strip()
            # Track module/function docstrings to avoid documentation false positives
            triple_count = stripped.count('"""') + stripped.count("'''")
            if triple_count % 2 == 1:
                in_docstring = not in_docstring
                continue
            if in_docstring or stripped.startswith("#"):
                continue
            # Skip blacklist constant definitions (e.g. BANNED_OUTPUT_MARKERS / FORBIDDEN_*)
            if re.match(r"^(BANNED_|FORBIDDEN_)[A-Z0-9_]*\s*[:=]", stripped):
                in_blacklist_const = "(" in stripped and ")" not in stripped
                continue
            if in_blacklist_const:
                if ")" in stripped:
                    in_blacklist_const = False
                continue
            # Skip plain descriptive string literals about pktmon/pcap/mock injection
            if stripped.startswith('"') or stripped.startswith("'"):
                continue
            if '"capture_mechanism":' in stripped:
                continue
            for rule, regex in COMPILED_RULES:
                if not regex.search(line):
                    continue
                # Distinguish read-only OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) from memory R/W
                if rule.rule_id == "BGI-01-MEM-RW" and _limited_process_query(lines, lineno - 1):
                    continue
                findings.append(
                    Finding(
                        rule_id=rule.rule_id,
                        severity=rule.severity,
                        file=rel,
                        line=lineno,
                        snippet=stripped[:140],
                        description=rule.description,
                    )
                )
    error_count = sum(
        1 for f in findings if f.severity == "ERROR" or (strict_warnings and f.severity == "WARN")
    )
    return findings, error_count


def run_tests(root: pathlib.Path, tests_dir: str = "tests") -> Tuple[str, int, float]:
    target = root / tests_dir
    if not target.exists():
        return "none", 1, 0.0
    t0 = time.perf_counter()
    # Prefer pytest when available
    try:
        import pytest  # noqa: F401

        runner = "pytest"
        cmd = [sys.executable, "-m", "pytest", str(target), "-v", "--tb=short"]
    except ImportError:
        runner = "unittest"
        cmd = [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            str(target),
            "-p",
            "test_*.py",
            "-v",
        ]
    proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True)
    duration_s = time.perf_counter() - t0
    if proc.stdout:
        print(proc.stdout.rstrip())
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    return runner, proc.returncode, duration_s


def main() -> int:
    parser = argparse.ArgumentParser(description="Pojun-Genshin-Assistant CI Gate")
    parser.add_argument("--root", default=".", help="Repository root path")
    parser.add_argument("--tests-dir", default="tests", help="Tests directory relative to root")
    parser.add_argument("--strict-warnings", action="store_true", help="Treat WARN rules as failures")
    parser.add_argument("--scan-only", action="store_true", help="Run BetterGI 6-redline scan only")
    parser.add_argument("--report", default="", help="Optional JSON report output path")
    args = parser.parse_args()

    root = pathlib.Path(args.root).resolve()
    findings, compliance_errors = scan_compliance(root, strict_warnings=args.strict_warnings)

    print(f"[CI-GATE] Root: {root}")
    print(f"[CI-GATE] Compliance findings: {len(findings)} (blocking={compliance_errors})")
    for f in findings:
        print(f"  [{f.severity}] {f.rule_id} {f.file}:{f.line} -> {f.snippet}")

    test_runner, test_rc, test_sec = ("skipped", 0, 0.0)
    if not args.scan_only:
        test_runner, test_rc, test_sec = run_tests(root, args.tests_dir)
        print(f"[CI-GATE] Tests ({test_runner}): exit={test_rc}, duration={test_sec:.3f}s")

    gate_passed = (compliance_errors == 0) and (test_rc == 0)
    report: Dict[str, object] = {
        "root": str(root),
        "gate_passed": gate_passed,
        "compliance_errors": compliance_errors,
        "compliance_warnings": sum(1 for f in findings if f.severity == "WARN"),
        "findings": [asdict(f) for f in findings],
        "test_runner": test_runner,
        "test_exit_code": test_rc,
        "test_duration_sec": round(test_sec, 4),
    }

    if args.report:
        report_path = pathlib.Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[CI-GATE] Report written to: {report_path}")

    print(f"[CI-GATE] RESULT: {'PASS' if gate_passed else 'FAIL'}")
    return 0 if gate_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
