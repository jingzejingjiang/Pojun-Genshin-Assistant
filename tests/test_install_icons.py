"""Synthetic PNG fixtures only. No real icons or user profiles are modified."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

from PIL import Image
import pytest

from scripts import install_icons as icons


@pytest.fixture
def folders(tmp_path):
    root, source = tmp_path / "app", tmp_path / "input"
    source.mkdir()
    for _, index, directory, prefix in icons.GROUPS:
        mapping = root / "models" / index
        mapping.parent.mkdir(parents=True, exist_ok=True)
        names = ["甲", "乙"] if directory == "monsters" else "甲"
        mapping.write_text(json.dumps({prefix+"Sample": names}), encoding="utf8")
    return root, source


def _png(path, color="red"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (25, 26), color).save(path, format="PNG")
    return path.read_bytes()


def test_cli_checks_then_installs_all_groups_and_keeps_originals(folders):
    root, source = folders
    script = root / "scripts" / "install_icons.py"
    script.parent.mkdir()
    shutil.copyfile(icons.__file__, script)
    expected = {}
    for _, _, directory, prefix in icons.GROUPS:
        expected[root/"models"/directory/(prefix+"Sample.png")] = _png(source/"nested"/(prefix+"Sample.PNG"))
    _png(source/"UI_AvatarIcon_Unknown.png")
    cmd = [sys.executable, "-B", str(script), str(source)]
    subprocess.run(cmd+["--check"], check=True)
    assert not list(root.rglob("*.png"))
    subprocess.run(cmd, check=True)
    assert set(root.rglob("*.png")) == set(expected)
    _png(source/"nested"/"UI_AvatarIcon_Sample.PNG", "blue")
    subprocess.run(cmd, check=True)
    assert all(dest.read_bytes() == raw for dest, raw in expected.items())


def test_reject_wrong_format_duplicate_and_truncated_png(folders):
    root, source = folders
    _png(source/"a"/"UI_AvatarIcon_Sample.png")
    _png(source/"b"/"UI_AvatarIcon_Sample.png")
    Image.new("RGB", (20, 20)).save(source/"UI_AvatarIcon_Side_Sample.png", format="JPEG")
    (source/"UI_MonsterIcon_Sample.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    report = icons.install(source, root=root)
    assert all(row["invalid"] == 1 for row in report.values())
    assert not list(root.rglob("*.png"))


def test_bad_manifest_rejected_before_any_write(folders):
    root, source = folders
    _png(source/"UI_AvatarIcon_Sample.png")
    (root/"models/monsters/index.json").write_text(
        json.dumps({"UI_MonsterIcon_../../outside": ["甲"]}), encoding="utf8")
    with pytest.raises(ValueError):
        icons.install(source, root=root)
    assert not list(root.rglob("*.png"))


def test_reject_symlinked_destination(folders, monkeypatch):
    root, source = folders
    _png(source/"UI_AvatarIcon_Sample.png")
    try:
        (root/"models/avatar/icons").symlink_to(source, target_is_directory=True)
    except OSError:
        # On Windows without symlink privileges simulate a junction attribute.
        from types import SimpleNamespace
        dest = root/"models/avatar/icons"
        original = Path.lstat
        monkeypatch.setattr(Path, "lstat", lambda path: SimpleNamespace(
            st_mode=0, st_file_attributes=icons.stat.FILE_ATTRIBUTE_REPARSE_POINT)
            if path == dest else original(path))
    with pytest.raises(ValueError):
        icons.install(source, root=root)


def test_real_index_destinations():
    manifest = icons._manifest(Path(icons.ROOT).resolve())
    for _, _, directory, prefix in icons.GROUPS:
        assert any(dest.parent == icons.ROOT/"models"/directory and dest.name.startswith(prefix)
                   for _, dest in manifest.values())
