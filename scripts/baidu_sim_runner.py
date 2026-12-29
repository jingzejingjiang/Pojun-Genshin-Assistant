"""Continuous Multi-Scene 1080p Simulation Runner for Baidu Cloud (v0.4.0).

Runs continuously on Baidu Cloud (2 vCPU, NO GPU) to stress-test the entire
Pojun-Genshin-Assistant pipeline across real Bilibili native 1920x1080 videos:
- Uses AstrBot's SESSDATA strictly at runtime (0600 temp cookie file deleted in
  `finally`, zero secrets printed or saved).
- Downloads bounded segments (`--download-sections`), extracts native 1920x1080
  frames via `imageio_ffmpeg`, and IMMEDIATELY deletes every `.mp4`.
- Runs `GenshinTheaterAdapter` + `NonCombatEventGate` + `LightweightCardOcr` +
  `SeasonDatabase` + `OverlayV2State` over every frame.
- Writes a rolling JSONL log (`sim_results.jsonl`).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater import GenshinTheaterAdapter, SeasonDatabase
from pojun.games.genshin_theater.card_ocr import (
    LightweightCardOcr,
    detect_card_screen_heuristic,
)
from pojun.games.genshin_theater.event_gate import NonCombatEventGate
from pojun.overlay_v2 import OverlayV2State

DEFAULT_ASTRBOT_BILI_CONFIG = Path("/opt/astrbot/data/config/astrbot_plugin_bili_scroll_config.json")


def _extract_sessdata(config_path: Path) -> str | None:
    if not config_path.exists():
        return None
    raw = json.loads(config_path.read_text(encoding="utf-8-sig"))

    def _walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if "sessdata" in k.lower() and isinstance(v, str) and v.strip():
                    return v.strip()
                hit = _walk(v)
                if hit:
                    return hit
        elif isinstance(obj, list):
            for item in obj:
                hit = _walk(item)
                if hit:
                    return hit
        return None

    return _walk(raw)


def simulate_frames_dir(
    frames_dir: Path,
    *,
    act: int = 6,
    limit: int = 120,
    ocr: LightweightCardOcr | None = None,
    db: SeasonDatabase | None = None,
) -> dict:
    """Run full multi-scene simulation over a directory of frames."""
    adapter = GenshinTheaterAdapter()
    season_db = db or SeasonDatabase()
    card_ocr = ocr or LightweightCardOcr()
    gate = NonCombatEventGate()
    boss_lock = season_db.match_stage("", act=act)

    files = sorted(
        p for p in frames_dir.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
    )[:limit]
    if not files:
        raise FileNotFoundError(f"No frames found in {frames_dir}")

    scenes: Counter[str] = Counter()
    resolutions: Counter[str] = Counter()
    active_slots: Counter[str] = Counter()
    latencies: list[float] = []
    combat_keycap_frames = 0
    card_ocr_triggers = 0
    card_pick_hits = 0

    for frame_idx, fpath in enumerate(files):
        with Image.open(fpath) as im:
            rgb = im.convert("RGB")
            resolutions[f"{rgb.width}x{rgb.height}"] += 1
            t0 = time.perf_counter()
            snap = adapter.analyze_hud(rgb)

            if snap.scene == "combat":
                cmds = adapter.recommend(snap)
                overlay = OverlayV2State.from_combat(
                    snap,
                    cmds,
                    macro_note=boss_lock.stage.title_zh if boss_lock else "",
                )
                if overlay.keycap_steps:
                    combat_keycap_frames += 1
                scenes["combat"] += 1
            else:
                is_card = detect_card_screen_heuristic(rgb)
                scene_label = "card_select" if is_card else "menu_or_prep"
                scenes[scene_label] += 1
                if is_card and gate.should_trigger(rgb, now_ms=frame_idx * 2000.0, in_combat=False):
                    card_ocr_triggers += 1
                    res = card_ocr.read_event_cards(rgb, num_cards=3)
                    non_empty = [t for t in res.texts if t]
                    if len(non_empty) >= 2:
                        rec = season_db.rank_event_cards(non_empty, act=act)
                        if any(r.match is not None for r in rec.ranked):
                            card_pick_hits += 1

            latencies.append((time.perf_counter() - t0) * 1000.0)
            active_slots[str(snap.active_slot)] += 1

    lat_s = sorted(latencies)
    p95 = lat_s[min(len(lat_s) - 1, int(len(lat_s) * 0.95))]
    return {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "frames_dir": str(frames_dir),
        "frames_tested": len(files),
        "active_season": season_db.get_active_season().season_id,
        "ocr_backend": card_ocr.backend_name,
        "resolutions": dict(resolutions),
        "scenes": dict(scenes),
        "active_slots": dict(active_slots),
        "combat_keycap_frames": combat_keycap_frames,
        "card_ocr_triggers": card_ocr_triggers,
        "card_pick_hits": card_pick_hits,
        "avg_ms": round(sum(latencies) / len(latencies), 2),
        "p95_ms": round(p95, 2),
    }


def download_1080p_segment_and_extract(
    url: str,
    *,
    section: str,
    out_dir: Path,
    proxy: str = "http://127.0.0.1:3128",
    astrbot_config: Path = DEFAULT_ASTRBOT_BILI_CONFIG,
    fps: float = 0.5,
) -> int:
    """Download a bounded native 1080p Bilibili clip, extract frames, and auto-delete MP4."""
    import imageio_ffmpeg  # type: ignore

    ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
    sd = _extract_sessdata(astrbot_config)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_vid = out_dir / "_tmp_1080p.mp4"
    if tmp_vid.exists():
        tmp_vid.unlink()

    fd, cpath = tempfile.mkstemp(prefix="bili_sim_", suffix=".txt")
    try:
        os.chmod(cpath, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")
            if sd:
                f.write(f".bilibili.com\tTRUE\t/\tFALSE\t2147483647\tSESSDATA\t{sd}\n")
        env = os.environ.copy()
        if proxy:
            env["HTTP_PROXY"] = proxy
            env["HTTPS_PROXY"] = proxy
        cmd = [
            "/usr/local/bin/yt-dlp",
            "--cookies",
            cpath,
            "--no-playlist",
            "--no-warnings",
            "-f",
            "30080/bestvideo[height=1080][vcodec^=avc1]/bestvideo[height=1080]/bestvideo[height=720]",
            "--download-sections",
            section,
            "-o",
            str(tmp_vid),
            url,
        ]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=240, env=env)
        if p.returncode != 0 or not tmp_vid.exists():
            return 0
        ff = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-i",
                str(tmp_vid),
                "-vf",
                f"fps={fps}",
                "-q:v",
                "2",
                str(out_dir / "frame_%04d.jpg"),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if ff.returncode != 0:
            return 0
        return len(list(out_dir.glob("frame_*.jpg")))
    finally:
        if os.path.exists(cpath):
            os.remove(cpath)
        if tmp_vid.exists():
            tmp_vid.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Continuous 1080p Multi-Scene Simulation Runner")
    parser.add_argument("--frames-dir", type=Path, default=None, help="Run offline simulation on existing frames")
    parser.add_argument("--urls", nargs="*", default=[], help="Bilibili URLs to pull 1080p segments from")
    parser.add_argument("--sections", nargs="*", default=["*0:15-1:35", "*2:30-3:50"], help="Segments per URL")
    parser.add_argument("--work-dir", type=Path, default=Path("sim_run"))
    parser.add_argument("--proxy", type=str, default="http://127.0.0.1:3128")
    parser.add_argument("--act", type=int, default=6)
    parser.add_argument("--fps", type=float, default=0.5)
    parser.add_argument("--limit", type=int, default=120)
    args = parser.parse_args(argv)

    reports: list[dict] = []
    if args.frames_dir is not None:
        reports.append(simulate_frames_dir(args.frames_dir, act=args.act, limit=args.limit))

    for u_idx, url in enumerate(args.urls):
        for s_idx, sec in enumerate(args.sections):
            seg_dir = args.work_dir / f"u{u_idx}_s{s_idx}"
            cnt = download_1080p_segment_and_extract(
                url,
                section=sec,
                out_dir=seg_dir,
                proxy=args.proxy,
                fps=args.fps,
            )
            if cnt > 0:
                reports.append(simulate_frames_dir(seg_dir, act=args.act, limit=args.limit))

    if args.work_dir and reports:
        args.work_dir.mkdir(parents=True, exist_ok=True)
        out_jsonl = args.work_dir / "sim_results.jsonl"
        with out_jsonl.open("a", encoding="utf-8") as f:
            for r in reports:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
