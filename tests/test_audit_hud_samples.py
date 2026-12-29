"""Read-only source handling and deterministic replay-split tests."""
import csv
import json
from pathlib import Path

import pytest
from PIL import Image

from scripts.audit_hud_samples import COLUMNS, REVIEW, audit


def _recording(folder, items):
    folder.mkdir()
    records = []
    for i, overrides in enumerate(items):
        name = f"game-{1000+i}.jpg"
        Image.new("RGB", (64, 36), (i*17, 85, 52)).save(folder / name)
        row = dict(image=name, time=i, stage="战斗中", act=7, published=True, slot=1,
                   skill=False, burst=True, squad=["sensitive"], steps=["sensitive"])
        row.update(overrides)
        records.append(json.dumps(row, ensure_ascii=False))
    (folder / "observations.jsonl").write_text("\n".join(records), encoding="utf-8")


def _csv(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def test_whole_segments_and_no_raw_metadata(tmp_path):
    src, dest = tmp_path / "source", tmp_path / "report"
    _recording(src, [
        dict(act=4), {}, dict(stage=""), {}, dict(time=30), dict(time=31, published=False),
        dict(time=32, stage="sensitive"), dict(time=33), dict(time=34),
    ])
    before = {f.name: f.read_bytes() for f in src.iterdir()}
    result = audit(src, dest)
    assert result["combat_segments"] == 4
    assert result["hud_splits"] == {"cross_act_regression": 1, "development": 2,
                                    "calibration": 1, "regression": 2}
    rows = _csv(dest / "weak_labels.csv")
    assert rows[1]["segment"] == rows[3]["segment"]
    assert rows[5]["complete_hud"] == "0"
    assert all(r[k] == "" for r in rows for k in REVIEW)
    assert all((src / r["image"]).is_file() and not Path(r["image"]).is_absolute() for r in rows)
    artifacts = {p.name: p.read_bytes() for p in dest.iterdir()}
    assert set(artifacts) == {"weak_labels.csv", "segments.csv", "summary.json"}
    for data in artifacts.values():
        assert b"sensitive" not in data and str(src).encode() not in data
    assert audit(src, dest) == result
    assert {p.name: p.read_bytes() for p in dest.iterdir()} == artifacts
    assert {f.name: f.read_bytes() for f in src.iterdir()} == before


def test_duplicates_missing_files_and_malformed_rows(tmp_path):
    src, dest = tmp_path / "capture", tmp_path / "output"
    _recording(src, [{}, {}, dict(image="game-1000.jpg"), dict(image="../outside.jpg"),
                     dict(image="game-555.jpg"), dict(slot=True), dict(skill="False"),
                     dict(burst=None)])
    (src / "game-1001.jpg").write_bytes((src / "game-1000.jpg").read_bytes())
    with (src / "observations.jsonl").open("a", encoding="utf-8") as output:
        output.write("\n{")
    result = audit(src, dest)
    assert result["counts"] == {"records": 9, "invalid_record": 2,
                                "repeated_reference": 1, "missing_image": 1}
    assert result["images"] == 5 and result["unique_images"] == 4
    assert result["complete_hud"] == 1
    assert _csv(dest / "weak_labels.csv")[1]["duplicate_of"] == "game-1000.jpg"


def test_protect_input_and_manual_review(tmp_path):
    src, dest = tmp_path / "frames", tmp_path / "audit"
    _recording(src, [{}, dict(time=4), dict(time=7)])
    with pytest.raises(ValueError):
        audit(src, src / "export")
    assert audit(src, dest, gap=3)["combat_segments"] == 2
    path = dest / "weak_labels.csv"
    rows = _csv(path)
    rows[0]["review_scene"] = "approved"
    with path.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError):
        audit(src, dest)
    assert _csv(path)[0]["review_scene"] == "approved"
