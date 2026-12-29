"""Install indexed PNGs from a local folder the user is authorized to use."""
from __future__ import annotations

import argparse
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
GROUPS = (
    ("正面", "avatar/icon_to_zh.json", "avatar/icons", "UI_AvatarIcon_"),
    ("侧面", "avatar/side_to_zh.json", "avatar/side_icons", "UI_AvatarIcon_Side_"),
    ("敌人", "monsters/index.json", "monsters", "UI_MonsterIcon_"),
)
LIMIT = 8 * 1024 * 1024


def _link(path: Path) -> bool:
    # Windows junctions are not always reported as symbolic links.
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _inside(root: Path, path: Path) -> Path:
    current = root
    for part in path.relative_to(root).parts:
        current /= part
        if _link(current):
            raise ValueError(f"拒绝经过链接或重解析点 {current}")
    if not path.resolve().is_relative_to(root):
        raise ValueError("路径超出指定目录")
    return path


def _manifest(root: Path):
    entries = {}
    for group, index, directory, prefix in GROUPS:
        mapping = _inside(root, root / "models" / index)
        rows = json.loads(mapping.read_text(encoding="utf-8-sig"))
        if not isinstance(rows, dict) or not rows:
            raise ValueError(f"无效的映射文件 {index}")
        for stem, labels in rows.items():
            if (not re.fullmatch(prefix + r"[A-Za-z0-9_]{1,128}", stem)
                    or (prefix == "UI_AvatarIcon_" and stem.startswith("UI_AvatarIcon_Side_"))):
                raise ValueError(f"映射含非法文件名 {index}")
            names = labels if directory == "monsters" else [labels]
            if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.strip() for n in names):
                raise ValueError(f"图标名称无效 {stem}")
            filename = stem + ".png"
            key = filename.casefold()
            if key in entries:
                raise ValueError(f"映射重名 {filename}")
            entries[key] = (group, _inside(root, root / "models" / directory / filename))
    return entries


def _read_png(path: Path) -> bytes:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("需要普通文件")
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT or not data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82"):
        raise ValueError("PNG 过大或文件尾异常")
    with Image.open(BytesIO(data), formats=("PNG",)) as image:
        if image.format != "PNG" or max(image.size) > 4096 or getattr(image, "is_animated", False):
            raise ValueError("只允许边长不超过 4096 像素的静态 PNG")
        image.verify()
    # verify() checks PNG chunks; load() also decodes compressed pixels.
    with Image.open(BytesIO(data), formats=("PNG",)) as image:
        image.load()
    return data


def install(source: Path, *, root: Path = ROOT, check: bool = False):
    root = root.resolve(strict=True)
    if _link(source) or not source.is_dir():
        raise ValueError("请选择本地原图目录，不能使用目录链接")
    source = source.resolve(strict=True)
    entries = _manifest(root)
    files = {}
    for directory, folders, names in os.walk(source, followlinks=False):
        folder = Path(directory)
        folders[:] = [d for d in folders if not _link(folder / d)]
        for name in names:
            key = name.casefold()
            if key in entries:
                # A collision may be two different skins. Never guess which file wins.
                files[key] = folder / name if key not in files else None

    report = {group: dict(installed=0, ready=0, existing=0, missing=0, invalid=0)
              for group, *_ in GROUPS}
    for key, (group, dest) in entries.items():
        counts = report[group]
        if key not in files and not dest.exists():
            counts["missing"] += 1
            continue
        try:
            if dest.exists():
                _read_png(_inside(root, dest))
                counts["existing"] += 1
                continue
            if files[key] is None:
                raise ValueError("多个同名原图")
            data = _read_png(_inside(source, files[key]))
            if check:
                counts["ready"] += 1
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with _inside(root, dest).open("xb") as out:
                out.write(data)
            counts["installed"] += 1
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            counts["invalid"] += 1
            print(f"跳过 {dest.name}（{exc}）")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线安装自备且已获授权的 PNG 图标，保留已有文件。")
    parser.add_argument("source", type=Path, help="按原始文件名递归查找 PNG 的目录")
    parser.add_argument("--check", action="store_true", help="只校验，不写入")
    args = parser.parse_args(argv)
    try:
        report = install(args.source, check=args.check)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for group, row in report.items():
        action = f"可安装 {row['ready']}" if args.check else f"新增 {row['installed']}"
        print(f"{group}  {action}  已有 {row['existing']}  缺少 {row['missing']}  异常 {row['invalid']}")
    if any(row["invalid"] for row in report.values()):
        return 1
    if not any(row["installed"] or row["existing"] or row["ready"] for row in report.values()):
        print("未匹配到任何图标，请核对原始英文文件名。")
        return 1
    if not args.check:
        print("重新启动浮窗后加载图标。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
