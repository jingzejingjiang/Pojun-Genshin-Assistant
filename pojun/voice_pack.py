"""Opt-in local dictation. No model lookup over the network unless Install was requested."""
import hashlib
import json
import os
from pathlib import Path
import threading
from urllib.request import urlopen
from uuid import uuid4

REV = "536b0662742c02347bc0e980a01041f333bce120"
FILES = {
    "config.json": (2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"),
    "tokenizer.json": (2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
    "vocabulary.txt": (459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
    "model.bin": (483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
}
BASE = f"https://huggingface.co/Systran/faster-whisper-small/resolve/{REV}/"


def cache_path():
    return Path.home()/".cache/huggingface/hub/models--Systran--faster-whisper-small/snapshots"/REV


def complete(folder):
    try:
        return all((folder/name).is_file() and (folder/name).stat().st_size == size
                   for name, (size, _) in FILES.items())
    except OSError:
        return False


class VoicePack:
    def __init__(self, config):
        self.root = Path(config).parent/"voice"
        self.local = self.root/REV
        self.flag = self.root/"enabled.json"
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.received = 0

    def model(self):
        try:
            source = json.loads(self.flag.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if source not in ("local", "cache"):
            return None
        path = self.local if source == "local" else cache_path()
        return path if complete(path) else None

    def status(self):
        return dict(enabled=self.model() is not None, installed=complete(self.local),
                    cached=complete(cache_path()), busy=self.lock.locked(),
                    percent=int(100*self.received/sum(v[0] for v in FILES.values())))

    def change(self, action):
        if action == "cancel":
            self.stop.set()
            return
        if action not in ("disable", "enable", "download"):
            raise ValueError("无法识别语音设置")
        if not self.lock.acquire(blocking=False):
            raise ValueError("正在准备语音模型")
        try:
            self.stop.clear()
            self.received = 0
            self.root.mkdir(parents=True, exist_ok=True)
            if action == "disable":
                self.flag.unlink(missing_ok=True)
                return
            use_cache = action == "enable" and not complete(self.local)
            folder = cache_path() if use_cache else self.local
            if action == "enable" and not complete(folder):
                raise ValueError("没有找到完整的离线模型")
            if action == "download":
                self.local.mkdir(parents=True, exist_ok=True)
            for name, (size, digest) in FILES.items():
                dest = folder/name
                if dest.is_file() and dest.stat().st_size == size:
                    with dest.open("rb") as src:
                        if hashlib.file_digest(src,"sha256").hexdigest() == digest:
                            self.received += size
                            continue
                if action != "download":
                    raise ValueError("语音模型校验失败，请重新下载")
                self._fetch(name, dest, size, digest)
            if self.stop.is_set():
                raise ValueError("已取消，仍使用文字输入")
            tmp = self.root/(uuid4().hex+".tmp")
            tmp.write_text(json.dumps("cache" if use_cache else "local"), encoding="utf-8")
            os.replace(tmp, self.flag)
        finally:
            self.lock.release()

    def _fetch(self, name, dest, size, digest):
        tmp = self.local/(uuid4().hex+".part")
        check = hashlib.sha256()
        count = 0
        try:
            with urlopen(BASE+name, timeout=30) as response, tmp.open("xb") as out:
                while True:
                    if self.stop.is_set():
                        raise ValueError("已取消，仍使用文字输入")
                    chunk = response.read(256*1024)
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > size:
                        raise ValueError("模型文件大小异常")
                    out.write(chunk)
                    check.update(chunk)
                    self.received += len(chunk)
            if count != size or check.hexdigest() != digest:
                raise ValueError("下载不完整，请重试")
            os.replace(tmp,dest)
        finally:
            tmp.unlink(missing_ok=True)
