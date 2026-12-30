"""Verified, local GGScannerOCR CLI. The caller owns game focus and pre/post UID checks."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from .inventory_snapshot import _convert, _signature, _UNTRUSTED
from .local_good import _local, _local_path, _MAX_SIZE, owner_ids, validate_export

_TOOL = Path(__file__).resolve().parents[2] / "tools" / "ggscanner"
_HASHES = {
    "GGScannerOCR.exe": "9ba1eb071fd457ce97051da3e68330f0423eea227b4919df4f71060dfc83d37c",
    "onnxruntime.dll": "3d6bd02dc137b9a1dfdac045a52b147ffb920bb06ab812b08fc8e14279859855",
}
_TIMEOUT = 30 * 60.
_EXIT_GRACE = 4.
_SCAN_LOCK = threading.Lock()
_VERIFIED = None
_NAME = re.compile(r"good_export_[a-zA-Z0-9_-]+\.json", re.I)


def _verify(*, fresh):
    global _VERIFIED
    try:
        files = [_TOOL / name for name in _HASHES]
        config = _TOOL / "data" / "good_config.json"
        if not _local(config.parent) or not _local_path(config) or not config.is_file():
            return False
        if not _local(_TOOL) or any(not _local(p) or not p.is_file() for p in files):
            return False
        signature = tuple((p, _signature(p)) for p in files)
        if not fresh and _VERIFIED == signature:
            return True
        for path, previous in signature:
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != _HASHES[path.name] or _signature(path) != previous:
                _VERIFIED = None
                return False
        _VERIFIED = signature
        return True
    except OSError:
        return False


def scanner_available() -> bool:
    return sys.platform == "win32" and _verify(fresh=False)


class ScanReadError(ValueError):
    """A failed OCR pass. Retrying requires a new world and account check."""


class _ScanProgress:
    """Drain the subprocess without retaining screenshots, names or raw OCR text."""
    def __init__(self, publish=None):
        self.publish = publish
        self.phase = "角色"
        self.reason = ""
        self.incomplete = False
        self.interrupted = False
        self.previous = ""

    def consume(self, raw):
        line = raw.decode("utf-8", errors="replace").lower()
        for marker, label in (("[character]", "角色"), ("[weapon]", "武器"), ("[artifact]", "圣遗物")):
            if marker in line:
                self.phase = label
                break
        if re.search(r"用户中断|user interrupt|user cancel|右键中断扫描成功", line):
            self.interrupted = True
        if re.search(r"cannot identify.*skipping|无法识别.*跳过|consecutive failures|连续\d+次失败|"
                     r"停止扫描.*失败|second pass:.*skip.*(open|failed)|第二轮.*无法打开角色界面|"
                     r"第二轮.*截图失败|second pass.*capture failed|impossible level|不可能的等级", line):
            self.incomplete = True
        if re.search(r"talent overview failed|天赋概览失败", line):
            self.reason = "天赋待复读"
        elif re.search(r"level unreadable|level ocr failed|等级无法识别", line):
            self.reason = "等级待复读"
        elif re.search(r"cannot identify character|无法识别角色", line):
            self.reason = "名字未识别"
        elif "second pass" in line or "第二轮" in line:
            self.phase, self.reason = "角色复读", ""
        elif self.phase in ("武器", "圣遗物"):
            self.reason = ""
        message = f"扫描{self.phase}" + (" · " + self.reason if self.reason else "")
        if message != self.previous:
            self.previous = message
            if self.publish:
                self.publish(message)

    def drain(self, stream):
        try:
            with stream:
                while raw := stream.readline(4096):
                    self.consume(raw)
        except Exception:
            self.incomplete = True

    def check(self, code):
        if self.interrupted:
            raise ValueError("已中断扫描，未导入")
        if self.incomplete:
            raise ScanReadError("扫描存在漏读或异常，未导入")
        if code:
            raise ScanReadError(f"{self.previous or '扫描'} · 组件退出 {code}，未导入")


def _start(folder):
    options = {}
    if sys.platform == "win32":
        start = subprocess.STARTUPINFO()
        start.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        start.wShowWindow = subprocess.SW_HIDE
        options.update(creationflags=subprocess.CREATE_NO_WINDOW, startupinfo=start)
    # Redirected EOF satisfies the CLI's final read_line without any simulated
    # keystroke on the user's desktop. Allow the native second OCR pass.
    return subprocess.Popen(
        [str(_TOOL / "GGScannerOCR.exe"), "--all", "--log-progress", "--output-dir", str(folder)],
        cwd=str(_TOOL), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, shell=False, **options)


def _stop(proc):
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2)
    except (subprocess.TimeoutExpired, OSError):
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)


def _read_scan(path, uid=None):
    if not _NAME.fullmatch(path.name) or "partial" in path.name.lower():
        raise ValueError("不是完整的本次扫描导出文件")
    try:
        if not _local(path) or not path.is_file():
            raise ValueError
        before = _signature(path)
        if not 0 < before[1] <= _MAX_SIZE:
            raise ValueError
        with path.open("rb") as stream:
            raw = stream.read(before[1] + 1)
        if len(raw) != before[1] or _signature(path) != before:
            raise ValueError
        obj = json.loads(raw.decode("utf-8-sig"))
        if (not isinstance(obj, dict) or obj.get("format") != "GOOD"
                or obj.get("version") not in (2, 3) or obj.get("partial")
                or obj.get("complete") is False or _UNTRUSTED.search(str(obj.get("source", "")))
                or obj.get("showAvatarInfoList") or obj.get("avatarInfoList")):
            raise ValueError
    except (ValueError, OSError, RecursionError):
        raise ValueError("扫描结果无效或未完成") from None
    owners = owner_ids(path, obj)
    if len(owners) > 1 or uid is not None and owners and owners != {uid}:
        raise ValueError("扫描结果与当前 UID 不符，未导入")
    if not all(isinstance(obj.get(k), list) and obj[k] for k in ("characters", "weapons", "artifacts")):
        raise ValueError("扫描未读全角色、武器和圣遗物，未导入")
    try:
        payload = _convert(obj)
        payload["source"] = "GGScannerOCR"
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False,
                             sort_keys=True, separators=(",", ":")).encode("utf8")
        status, _ = validate_export(path, payload, uid or "", encoded, explicit=True)
        if status != "ok" or len(encoded) > _MAX_SIZE:
            raise ValueError
    except (ValueError, TypeError, AttributeError, RecursionError, OverflowError, KeyError):
        raise ValueError("扫描明细未通过 GOOD 校验，未导入") from None
    return payload, encoded


def _check_focus(still_active):
    if still_active is not None and not still_active():
        raise ValueError("自动扫描已关闭或游戏不在前台，未导入。回到游戏后可重新核对")


def _wait(proc, folder, cancelled, still_active=None):
    deadline = time.monotonic() + _TIMEOUT
    stable = None
    while True:
        if cancelled.is_set():
            raise ValueError("已取消扫描")
        _check_focus(still_active)
        now = time.monotonic()
        if now >= deadline:
            raise ValueError("扫描超时，未导入")
        code = proc.poll()
        paths = list(folder.glob("good_export_*.json"))
        if any("partial" in p.name.lower() for p in paths):
            raise ValueError("扫描中断或仅有部分数据，未导入")
        if len(paths) > 1:
            raise ValueError("本次扫描出现多份导出，未导入")
        if code is not None:
            if code or not paths:
                raise ScanReadError(f"扫描器退出 {code}，未生成完整 GOOD")
            _read_scan(paths[0])
            return paths[0]
        if paths:
            # Some console configurations ignore redirected EOF. The scanner
            # writes and syncs its final export before waiting for Enter.
            signature = _signature(paths[0])
            if not stable or stable[0] != signature:
                stable = signature, now
            elif now - stable[1] >= _EXIT_GRACE:
                _read_scan(paths[0])
                return paths[0]
        cancelled.wait(.2)


def run_scan(data_dir, cancelled: threading.Event, *, still_active=None, progress=None) -> Path:
    """Run one bounded scan in a newly allocated, empty directory."""
    if not _SCAN_LOCK.acquire(blocking=False):
        raise ValueError("已有扫描正在运行")
    try:
        if cancelled.is_set():
            raise ValueError("已取消扫描")
        if sys.platform != "win32" or not _verify(fresh=True):
            raise ValueError("扫描器或 OCR 运行库未通过校验")
        root = Path(data_dir).absolute() / "scan_jobs"
        if any(p.exists() and not _local(p) for p in (root.parent, root)):
            raise ValueError("扫描目录不可用")
        root.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix="job-", dir=root))
        if cancelled.is_set():
            raise ValueError("已取消扫描")
        _check_focus(still_active)
        monitor = _ScanProgress(progress)
        proc = _start(folder)
        reader = threading.Thread(target=monitor.drain, args=(proc.stdout,), daemon=True,
                                  name="inventory-progress")
        try:
            reader.start()
            path = _wait(proc, folder, cancelled, still_active)
        except ScanReadError:
            reader.join(1)
            monitor.check(proc.poll())
            raise
        finally:
            _stop(proc)
            if reader.ident is not None:
                reader.join(1)
        if cancelled.is_set():
            raise ValueError("已取消扫描")
        if reader.is_alive():
            raise ScanReadError("扫描日志未收齐，未导入")
        monitor.check(0)
        return path
    except (OSError, subprocess.SubprocessError):
        raise ValueError("扫描器运行失败，请检查文件和窗口权限") from None
    finally:
        _SCAN_LOCK.release()


def inventory_roles(payload, resolve_role=None):
    """Count equipped owners by canonical GOOD key or the caller's localized aliases."""
    def role(label):
        return resolve_role(label or "") if resolve_role else (label or "").casefold()

    owned = {role(c["key"]) for c in payload["characters"]}
    # Same roster cutoff as AccountStore. Lower levels remain in GOOD.
    eligible = {
        role(c["key"])
        for c in payload["characters"]
        if isinstance(c.get("level"), (int, float))
        and not isinstance(c.get("level"), bool)
        and c["level"] >= 70
    }
    weapons = {role(w.get("location")) for w in payload["weapons"]}
    slots = defaultdict(set)
    for artifact in payload["artifacts"]:
        slot_key = artifact.get("slotKey")
        if slot_key:
            slots[role(artifact.get("location"))].add(slot_key)
    expected = {"flower", "plume", "sands", "goblet", "circlet"}
    return owned, eligible, {c for c in eligible & weapons if slots[c] == expected}


def _guard_auto_snapshot(store, uid, payload, resolve_role):
    try:
        previous = store.export_account_good(uid)
    except KeyError:
        return
    former = inventory_roles(previous, resolve_role)
    current = inventory_roles(payload, resolve_role)
    if any(before - after for before, after in zip(former, current)):
        raise ValueError("本次识别到的角色或装备齐全人数减少，已隔离扫描并保留原数据。请清空筛选后手动点「OCR 扫描背包」复核")


def import_scan(store, uid, path, *, automatic=False, resolve_role=None) -> dict:
    """Validate again after the caller confirms the current UID, then atomically publish."""
    uid = str(uid).strip()
    if not re.fullmatch(r"[0-9]{6,12}", uid):
        raise ValueError("无法确认扫描账号 UID")
    path = Path(path)
    data = Path(store.db_path).parent
    try:
        jobs = data / "scan_jobs"
        if (path.parent.parent.absolute() != jobs.absolute() or
                not _local(jobs) or not _local(path.parent)):
            raise ValueError("扫描结果不在本次任务目录")
        payload, raw = _read_scan(path, uid)
        # Reject regressions before publishing into the watched imports directory.
        if automatic:
            _guard_auto_snapshot(store, uid, payload, resolve_role)
        folder = data / "imports" / uid
        if any(p.exists() and not _local(p) for p in (data, folder.parent, folder)):
            raise ValueError("导入目录不可用")
        folder.mkdir(parents=True, exist_ok=True)
        filename = f"GOOD_scan_{hashlib.sha256(raw).hexdigest()[:24]}.json"
        target = folder / filename
        if target.exists():
            if not _local(target) or target.stat().st_size != len(raw) or target.read_bytes() != raw:
                raise ValueError("已有导出与扫描内容冲突")
        else:
            temp = folder / f".{uuid.uuid4().hex}.tmp"
            with temp.open("xb") as stream:
                stream.write(raw)
            temp.rename(target)
        result = store.auto_import_good(uid=uid, good_path=target)
        if result.get("status") not in ("imported", "unchanged"):
            raise ValueError("扫描结果入库失败")
        result["scan_counts"] = {k: len(payload[k]) for k in ("characters", "weapons", "artifacts")}
        result["message"] = "已核对扫描结果，武器范围为三星及以上，圣遗物为四星及以上"
        return result
    except OSError:
        raise ValueError("无法保存扫描文件，请检查本地目录") from None
