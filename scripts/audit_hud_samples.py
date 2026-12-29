"""Build an offline HUD review manifest from one FieldRecorder directory.

Run from the project root with --input data/field_tests/<date> and --output
<separate-directory>. Image references are relative to --input. Only recorder
filenames, bounded numeric fields and a normalized scene category are exported.
Make manual annotations in a copy. The generated file refuses to replace edits.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

from PIL import Image


REVIEW = ("review_scene", "review_slot", "review_skill_ready", "review_burst_ready",
          "review_switch_locked", "review_usable", "review_notes")
COLUMNS = ("image", "width", "height", "weak_scene", "weak_act", "weak_slot",
           "weak_skill_ready", "weak_burst_ready", "published", "complete_hud",
           "duplicate_of", "segment", "suggested_split", *REVIEW)
SEGMENTS = ("segment", "weak_act", "first_image", "last_image", "duration_s",
            "frames", "complete_hud", "suggested_split")


def _number(value, limit):
    return value if type(value) is int and 1 <= value <= limit else ""


def _flag(value):
    return int(value) if isinstance(value, bool) else ""


def _frames(folder, counts):
    seen, hashes = set(), {}
    with (folder / "observations.jsonl").open(encoding="utf-8-sig") as source:
        for line in source:
            counts["records"] += 1
            try:
                item = json.loads(line)
            except ValueError:
                counts["invalid_record"] += 1
                continue
            if not isinstance(item, dict):
                counts["invalid_record"] += 1
                continue
            name = item.get("image")
            stamp = item.get("time")
            if (not isinstance(name, str) or not re.fullmatch(r"game-[0-9]+\.jpg", name)
                    or type(stamp) not in (int, float) or not math.isfinite(stamp)):
                counts["invalid_record"] += 1
                continue
            if name in seen:
                counts["repeated_reference"] += 1
                continue
            image = folder / name
            if image.is_symlink() or not image.is_file():
                counts["missing_image"] += 1
                continue
            try:
                with Image.open(image) as im:
                    w, h = im.size
                    im.verify()
                digest = hashlib.sha256(image.read_bytes()).digest()
            except (OSError, ValueError, SyntaxError):
                counts["unreadable_image"] += 1
                continue
            seen.add(name)
            duplicate = hashes.get(digest, "")
            hashes.setdefault(digest, name)
            stage = item.get("stage")
            scene = "combat" if stage == "战斗中" else "other" if stage else "unknown"
            slot = _number(item.get("slot"), 4)
            skill, burst = _flag(item.get("skill")), _flag(item.get("burst"))
            published = _flag(item.get("published"))
            complete = (scene == "combat" and published == 1 and slot != ""
                        and skill != "" and burst != "" and not duplicate)
            yield dict(image=name, width=w, height=h, weak_scene=scene, weak_slot=slot,
                       weak_act=_number(item.get("act"), 99), weak_skill_ready=skill,
                       weak_burst_ready=burst, published=published, complete_hud=int(complete),
                       duplicate_of=duplicate, segment="", suggested_split="review_pool",
                       _time=stamp)


def _segments(rows, gap):
    groups = []
    last = None
    # An isolated empty label can occur mid-cast. Only a positive noncombat
    # publication, act change, time reversal or gap ends a combat segment.
    for row in rows:
        if row["weak_scene"] != "combat":
            if row["published"] == 1 and row["weak_scene"] == "other":
                last = None
            continue
        if (last is None or not 0 <= row["_time"] - last["_time"] <= gap
                or row["weak_act"] != last["weak_act"]):
            groups.append([])
        groups[-1].append(row)
        last = row

    totals = Counter(row["weak_act"] for row in rows if row["complete_hud"])
    main = totals.most_common(1)[0][0] if totals else None
    eligible = [i for i, group in enumerate(groups)
                if group[0]["weak_act"] == main and any(r["complete_hud"] for r in group)]
    segments = []
    for i, group in enumerate(groups):
        head, tail = group[0], group[-1]
        count = sum(r["complete_hud"] for r in group)
        if not count:
            split = "review_pool"
        elif head["weak_act"] != main:
            split = "cross_act_regression"
        elif len(eligible) >= 2 and i == eligible[-1]:
            split = "regression"
        elif len(eligible) >= 3 and i == eligible[-2]:
            split = "calibration"
        else:
            split = "development"
        segment = f"combat-{i+1:03d}"
        for row in group:
            row.update(segment=segment, suggested_split=split)
        segments.append(dict(segment=segment, weak_act=head["weak_act"], first_image=head["image"],
                             last_image=tail["image"], duration_s=round(tail["_time"]-head["_time"], 3),
                             frames=len(group), complete_hud=count, suggested_split=split))
    return segments


def _write(path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def audit(folder: Path, output: Path, gap: float = 15.0) -> dict:
    folder, output = folder.resolve(), output.resolve()
    if not math.isfinite(gap) or gap <= 0 or output.is_relative_to(folder):
        raise ValueError("Use a positive gap and an output directory outside the capture directory.")
    manifest = output / "weak_labels.csv"
    if manifest.exists():
        with manifest.open(encoding="utf-8-sig", newline="") as saved:
            reader = csv.DictReader(saved)
            if reader.fieldnames != list(COLUMNS) or any(
                    row.get(key) for row in reader for key in REVIEW):
                raise ValueError("Existing review edits detected. Choose another output directory.")
    counts = Counter()
    rows = list(_frames(folder, counts))
    groups = _segments(rows, gap)
    usable = [row for row in rows if row["complete_hud"]]
    summary = dict(
        counts=dict(counts), images=len(rows), unique_images=sum(not r["duplicate_of"] for r in rows),
        scenes=dict(Counter(r["weak_scene"] for r in rows)),
        dimensions=dict(Counter(f"{r['width']}x{r['height']}" for r in rows)),
        segment_gap_s=gap, combat_segments=len(groups), complete_hud=len(usable),
        hud_splits=dict(Counter(r["suggested_split"] for r in usable)),
        hud_slots=dict(Counter(str(r["weak_slot"]) for r in usable)),
        hud_acts=dict(Counter(str(r["weak_act"]) for r in usable)),
        hud_skill_burst=dict(Counter(f"{r['weak_skill_ready']},{r['weak_burst_ready']}" for r in usable)),
        guidance=[
            "Paths are relative to the input recording directory. No images were copied.",
            "Program labels are unverified. Blank review fields require independent annotation.",
            "Only complete_hud=1 rows have fresh, complete, nonduplicate HUD weak labels.",
            "The main act's last eligible segment is regression and its penultimate segment is calibration when sufficient segments exist.",
            "Other acts are cross-act regression. Replayed footage is never an unseen test set.",
            "Splits are snapshot suggestions. Freeze before training and review boundaries and near duplicates.",
        ])
    output.mkdir(parents=True, exist_ok=True)
    _write(manifest, COLUMNS, rows)
    _write(output / "segments.csv", SEGMENTS, groups)
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Directory containing observations.jsonl")
    parser.add_argument("--output", required=True, type=Path, help="Separate report directory")
    parser.add_argument("--gap-seconds", default=15.0, type=float)
    args = parser.parse_args()
    print(json.dumps(audit(args.input, args.output, args.gap_seconds), ensure_ascii=False, indent=2))
