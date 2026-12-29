"""Offline 1080p Real-Frame Calibration & End-to-End Replay Benchmark (v0.3.1).

Runs the full production pipeline (`GenshinTheaterAdapter` -> `SeasonDatabase` ->
`OverlayV2State`) over a directory of native 1920x1080 (or 1280x720) frames
extracted from real Genshin Imaginarium Theater gameplay videos, reporting:
- Resolution distribution & native 1080p pass rate
- Scene classification distribution (combat vs non-combat)
- Active slot detection rate, E/Q ready rates, off-field Q triggers, Boss HP reads
- Pure-CPU average & p95 latency per frame
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater import GenshinTheaterAdapter, SeasonDatabase
from pojun.overlay_v2 import OverlayV2State


def run_calibration(frames_dir: Path, *, act: int = 6, limit: int = 100) -> dict:
    adapter = GenshinTheaterAdapter()
    db = SeasonDatabase()
    stage_match = db.match_stage("", act=act)

    files = sorted(
        p for p in frames_dir.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
    )[:limit]
    if not files:
        raise FileNotFoundError(f"No image frames found in {frames_dir}")

    latencies_ms: list[float] = []
    sizes: Counter[str] = Counter()
    scenes: Counter[str] = Counter()
    active_slots: Counter[str] = Counter()
    e_ready_cnt = 0
    q_ready_cnt = 0
    offfield_q_cnt = 0
    boss_hp_hits = 0
    samples: list[dict] = []

    for idx, fpath in enumerate(files):
        with Image.open(fpath) as im:
            rgb = im.convert("RGB")
            sizes[f"{rgb.width}x{rgb.height}"] += 1
            t0 = time.perf_counter()
            snap = adapter.analyze_hud(rgb)
            cmds = adapter.recommend(snap)
            overlay = OverlayV2State.from_combat(
                snap,
                cmds,
                macro_note=stage_match.stage.title_zh if stage_match else "",
            )
            dt_ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(dt_ms)

        scenes[snap.scene] += 1
        active_slots[str(snap.active_slot)] += 1
        if snap.skill_ready:
            e_ready_cnt += 1
        if snap.burst_ready:
            q_ready_cnt += 1
        if snap.burst_ready_slots:
            offfield_q_cnt += 1
        if snap.boss_hp_ratio is not None and snap.boss_hp_ratio > 0:
            boss_hp_hits += 1
        if idx < 8 or (snap.scene == "combat" and len(samples) < 12):
            samples.append(
                {
                    "frame": fpath.name,
                    "scene": snap.scene,
                    "active_slot": snap.active_slot,
                    "e_ready": snap.skill_ready,
                    "q_ready": snap.burst_ready,
                    "offfield_q": list(snap.burst_ready_slots),
                    "boss_hp": round(snap.boss_hp_ratio, 3) if snap.boss_hp_ratio is not None else None,
                    "pill": overlay.summary_line,
                    "keycaps": overlay.keycap_steps,
                    "ms": round(dt_ms, 2),
                }
            )

    lat_sorted = sorted(latencies_ms)
    p95 = lat_sorted[min(len(lat_sorted) - 1, int(len(lat_sorted) * 0.95))]
    return {
        "frames_tested": len(files),
        "active_season": db.get_active_season().season_id,
        "locked_stage": stage_match.stage.title_zh if stage_match else None,
        "resolutions": dict(sizes),
        "scenes": dict(scenes),
        "active_slots": dict(active_slots),
        "e_ready_frames": e_ready_cnt,
        "q_ready_frames": q_ready_cnt,
        "offfield_q_frames": offfield_q_cnt,
        "boss_hp_detected_frames": boss_hp_hits,
        "avg_ms": round(sum(latencies_ms) / len(latencies_ms), 2),
        "p95_ms": round(p95, 2),
        "samples": samples[:10],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Calibrate 1080p HUD pipeline on real frames")
    parser.add_argument("frames_dir", type=Path)
    parser.add_argument("--act", type=int, default=6)
    parser.add_argument("--limit", type=int, default=80)
    args = parser.parse_args(argv)
    report = run_calibration(args.frames_dir, act=args.act, limit=args.limit)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
