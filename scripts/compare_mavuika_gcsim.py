"""Offline, single-window reference benchmark. No account or game access."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

VERSION = "v2.52.1"
COMMIT = "f562f01bdb2e4caadcf0ce70faf0a0a03aa79a3b"
WIN64_SHA256 = "527c42d45b77d367e90916748138a5f742a96b3261296fd796833b6e55a4c44d"
WINDOW = 24
TEAM = """target lvl=100 resist=0.1 pos=0,2.4 radius=1;
mavuika char lvl=80/90 cons=0 talent=6,8,8 +params=[start_energy={spirit}];
mavuika add weapon="prototypearchaic" refine=1 lvl=90/90;
mavuika add set="obsidiancodex" count=4;
mavuika add stats hp=4780 atk=311 em=187 pyro%=0.466 cr=0.311 cd=0.4 atk%=0.1;
furina char lvl=80/90 cons=0 talent=6,8,8;
furina add weapon="fleuvecendreferryman" refine=1 lvl=90/90;
furina add set="goldentroupe" count=4;
furina add stats hp=4780 atk=311 er=0.518 hp%=0.566 cr=0.311 cd=0.4;
xilonen char lvl=80/90 cons=0 talent=6,8,8;
xilonen add weapon="favoniussword" refine=1 lvl=90/90;
xilonen add set="scrolloftheheroofcindercity" count=4;
xilonen add stats hp=4780 atk=311 def%=1.266 heal=0.359 cr=0.2;
bennett char lvl=80/90 cons=0 talent=6,8,8;
bennett add weapon="sapwoodblade" refine=1 lvl=90/90;
bennett add set="noblesseoblige" count=4;
bennett add stats hp=4780 atk=311 er=0.68 hp%=0.566 heal=0.359;"""
# Time-based mouse holds are approximated by action counts calibrated on the
# simulator's frame log. The final wait keeps off-field hits in the same window.
ORIGINAL_1 = """active furina;
furina charge, skill, burst;
xilonen skill, attack:4;
bennett skill, burst;
mavuika skill, burst, attack:11;"""
ORIGINAL_2 = """active xilonen;
xilonen skill, attack:2, burst;
bennett burst, skill;
furina burst, skill;
mavuika skill, attack:4, burst, attack:11;"""
GUIDE = """active mavuika;
mavuika skill;
xilonen skill, attack:2, burst;
furina skill, dash, burst;
bennett skill, burst;
xilonen skill, attack:2;
mavuika burst, charge:8;"""
CASES = {
    "original_1": ORIGINAL_1,
    "original_2": ORIGINAL_2,
    "guide": GUIDE,
    "original_1_no_toggle": ORIGINAL_1.replace("furina charge, skill", "furina skill"),
    "guide_normals": GUIDE.replace("charge:8", "attack:11"),
    "guide_extra_n1": GUIDE.replace("furina skill, dash, burst", "furina skill, dash, burst, attack"),
}


def config(case: str, iterations: int, spirit: int) -> str:
    if not 1 <= iterations <= 10000 or not 0 <= spirit <= 200:
        raise ValueError("iterations must be 1..10000 and spirit 0..200")
    return "\n".join([f"options iteration={iterations} duration={WINDOW} swap_delay=12 workers=2;",
                      TEAM.format(spirit=spirit), CASES[case], "wait(3000);", ""])


def summarize(result: dict, sample: dict, case: str, iterations: int) -> dict:
    stats = result["statistics"]
    if result["sim_version"] != COMMIT or stats["iterations"] != iterations:
        raise ValueError("gcsim build or iteration count mismatch")
    if stats["duration"]["min"] != WINDOW or stats["duration"]["max"] != WINDOW or stats["warnings"]:
        raise ValueError(f"invalid duration or gcsim warnings: {stats['warnings']}")
    names = [p["name"] for p in result["character_details"]]
    mav, fur, xil = (names.index(k) for k in ("mavuika", "furina", "xilonen"))
    acts = stats["character_actions"]
    if acts[mav]["sources"].get("burst", {}).get("min") != 1:
        raise ValueError(f"{case}: burst not executed in every trial")
    sources = stats["source_damage_instances"]
    def hits(index, name):
        return sum(v["mean"] for k, v in sources[index]["sources"].items() if k.startswith(name))
    cyclic = hits(mav, "Flamestrider Charged Attack (Cyclic)")
    final = hits(mav, "Flamestrider Charged Attack (Final)")
    if "charge:8" in CASES[case] and (cyclic != 8 or final != 1):
        raise ValueError(f"{case}: charged combo incomplete")
    events = sample["logs"]
    if not any(x["msg"] == "executed wait" for x in events):
        raise ValueError(f"{case}: sample did not finish within the window")
    spirit = next(x for x in events if x["msg"] == "fighting spirit consumed")
    dps = stats["dps"]
    return {
        "case": case,
        "mean_damage": round(stats["total_damage"]["mean"]),
        "mean_window_dps": round(dps["mean"]),
        "sd_window_dps": round(dps["sd"]),
        "mean_mavuika_vapes": stats["source_reactions"][mav].get("sources", {}).get("vaporize", {}).get("mean", 0),
        "mean_salon_hits": hits(fur, "Salon Member:"),
        "mean_cyclic_hits": cyclic,
        "mean_final_hits": final,
        "mean_xilonen_skill_wait_s": round(stats["failed_actions"][xil]["skill_cd"]["mean"], 3),
        "sample_q_s": round(spirit["frame"] / 60, 3),
        "sample_spirit": spirit["logs"]["amount"],
        "sample_last_mavuika_hit_s": round(max(e["frame"] for e in events
            if e["event"] == "damage" and e["char_index"] == mav) / 60, 3),
    }


def compare(exe: Path, out: Path, iterations: int, spirit: int) -> dict:
    exe = exe.resolve(strict=True)
    if hashlib.sha256(exe.read_bytes()).hexdigest() != WIN64_SHA256:
        raise ValueError("Use the official gcsim v2.52.1 windows_amd64 binary")
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    for case in CASES:
        base = out / case
        base.with_suffix(".txt").write_text(config(case, iterations, spirit), encoding="utf-8")
        subprocess.run([str(exe), "-nb", "-c", case + ".txt", "-out", case + ".json",
                        "-sample", case + ".sample.json"], cwd=out, check=True, timeout=180,
                       stdout=subprocess.DEVNULL)
        result = json.loads(base.with_suffix(".json").read_bytes())
        sample = json.loads(base.with_suffix(".sample.json").read_bytes())
        row = summarize(result, sample, case, iterations)
        rows.append(row)
        print(case, row["mean_damage"], row["mean_window_dps"], flush=True)
    report = dict(gcsim=VERSION, commit=COMMIT, iterations_per_case=iterations,
                  window_seconds=WINDOW, start_spirit=spirit, cases=rows)
    (out / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="new run directory")
    parser.add_argument("--iterations", type=int, default=1000)
    parser.add_argument("--spirit", type=int, default=0)
    args = parser.parse_args()
    compare(args.exe, args.out, args.iterations, args.spirit)
