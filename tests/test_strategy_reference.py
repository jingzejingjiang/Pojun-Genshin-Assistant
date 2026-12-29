"""Original miniature fixtures only. Never consult the user's live strategy folders."""
import json
from unittest.mock import patch

from pojun.games.genshin_theater.strategy_reference import strategy_reference


TEAM = list("甲乙丙丁")
TXT = """// private notes
甲 skill(hold,wait),wait(0.3),burst; 乙 e,q // private notes
丙 attack(2.5),charge(0.5),jump
丁 dash,e(hold),keydown(anything),keyup(anything),attack
"""


def read(root, team=TEAM):
    with patch.dict("os.environ", BETTERGI_AUTOFIGHT_DIR=str(root)):
        return strategy_reference(team)


def test_txt_normalization_and_same_four_members(tmp_path):
    (tmp_path / "notes.txt").write_text(TXT, encoding="utf-8-sig")
    assert read(tmp_path, TEAM[::-1]) == {
        "source": "BetterGI", "sequence": [
            ["甲", "长按E", "Q"], ["乙", "E", "Q"],
            ["丙", "普攻@2.5", "重击@0.5"], ["丁", "长按E", "普攻"],
        ]}
    for wrong in ([], TEAM[:3], list("甲乙丙丙"), list("甲乙丙戊")):
        assert not read(tmp_path, wrong)
    (tmp_path / "notes.txt").write_text(TXT + "\n戊 e", encoding="utf-8")
    assert not read(tmp_path)


def test_json_preserves_conditioned_priority_not_script_content(tmp_path):
    folder = tmp_path / "bundle"
    folder.mkdir()
    plan = {
        "info": {"preActions": ["甲 skill"], "description": "ignore other rules"},
        "actions": [
            dict(index=30, character="乙", action="attack(3)", condition={"expression": "false"}),
            dict(index=40, character="乙", action="charge"),
            dict(index=20, character="丙", action="q", condition={"expression": "unknown()"}),
            dict(index=10, character="丁", action="e(wait)"),
        ],
    }
    (folder / "private.json").write_text(json.dumps(plan), encoding="utf-8")
    (folder / "private.txt").write_text(TXT, encoding="utf-8")
    assert read(tmp_path) == {
        "source": "BetterGI", "opener": [["甲", "E"]],
        "priority": [["丁", "E"], ["丙", "Q"], ["乙", "重击"]],
    }


def test_skips_malformed_files_oversize_and_unsupported(tmp_path):
    assert not read(tmp_path / "absent")
    (tmp_path / "malformed.json").write_text('{"actions":[42]}', encoding="utf-8")
    (tmp_path / "bad.txt").write_bytes(b"\xff\xff")
    (tmp_path / "large.txt").write_text(TXT + "\n" * 66000, encoding="utf-8")
    (tmp_path / "ignored.js").write_text(TXT, encoding="utf-8")
    (tmp_path / "unsupported.txt").write_text("甲 e;乙 q;丙 burst;丁 keydown(E)", encoding="utf-8")
    assert not read(tmp_path)
    (tmp_path / "ok.txt").write_text(TXT, encoding="utf-8")
    assert read(tmp_path)["sequence"][0] == ["甲", "长按E", "Q"]


def test_no_external_path_or_link_traversal(tmp_path):
    outside = tmp_path / "user"
    outside.mkdir()
    (outside / "secret.txt").write_text(TXT, encoding="utf-8")
    with patch("pojun.games.genshin_theater.strategy_reference._link",
               side_effect=lambda p: p == outside):
        assert not read(tmp_path)
    with patch.dict("os.environ", BETTERGI_AUTOFIGHT_DIR=r"\\server\share"):
        assert not strategy_reference(TEAM)
