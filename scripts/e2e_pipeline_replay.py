"""End-to-end production-pipeline replay & audit runner (no fake/proxy bypasses).

Exercises real modules:
1. Vision: monster_gallery, event_reader (real field screenshots when present), battle_meter
2. Planning: online_choice.ask_team (Act 4 06:11:12 Pyro replay + hard immunity gate + vigor)
3. Caching: online_choice._same_battle (partial enemy icon retention + conflict rejection)
4. Rotation: online_choice.ask_rotation + _valid_rotation + _review_rotation
5. Combat/Replan: rotation_memory.RotationMemory.observe_defense on replay-074156/results.json

Usage:
    python scripts/e2e_pipeline_replay.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.core.resolution_adapter import ResolutionAdapter
from pojun.games.genshin_theater import (
    event_reader,
    monster_gallery as mg,
    online_choice as oc,
)
from pojun.games.genshin_theater.rotation_memory import RotationMemory


class _ReplayAnalyst:
    """Deterministic replay transport feeding recorded/scripted JSON payloads through real ask_team/ask_rotation."""

    def __init__(self, payloads: list[dict]):
        self.base_url = "https://example.invalid/v1"
        self.model = "auto/deepseek-v4.1-flash"
        self.provider = "deepseek"
        self.api_key = "replay-only-not-sent"
        self._payloads = list(payloads)
        self.calls: list[dict] = []

    def _parse_json_content(self, text: str) -> dict:
        return json.loads(text)

    def next_payload(self, prompt: str, data: dict) -> dict:
        self.calls.append({"prompt": prompt, "data": data})
        if not self._payloads:
            raise RuntimeError("Replay payload queue exhausted")
        return self._payloads.pop(0)


def _run_vision_stage() -> dict:
    t0 = time.perf_counter()
    idx_path = ROOT / "models/monsters/index.json"
    mech_path = ROOT / "models/monsters/mechanics.json"
    index = json.loads(idx_path.read_text(encoding="utf-8-sig"))
    mechanics = json.loads(mech_path.read_text(encoding="utf-8"))

    slime_keys = sorted(k for k in index if k.startswith("UI_MonsterIcon_Slime_"))
    slime_covered = [k for k in slime_keys if k in mechanics and mechanics[k].get("immune")]
    slime_recognized = {}
    slime_missed = []
    for k in slime_keys:
        icon_path = ROOT / "models/monsters" / f"{k}.png"
        if not icon_path.is_file():
            slime_missed.append((k, "missing_png"))
            continue
        with Image.open(icon_path) as im:
            rgb = im.convert("RGBA").convert("RGB")
            pred = mg.identify_monster(rgb)
        slime_recognized[k] = pred
        if pred != index[k][0]:
            slime_missed.append((k, f"expected={index[k][0]} got={pred!r}"))

    # Check real Act 4 screenshot via event_reader if present locally
    event_checks = []
    live_root = Path(os.environ.get("THEATER_LIVE_SAMPLES_DIR") or (ROOT / "data" / "field_tests" / "live"))
    act4_img = live_root / "act4-fields.png"
    if act4_img.is_file():
        from pojun.games.genshin_theater.card_ocr import LightweightCardOcr
        with Image.open(act4_img) as im:
            rgb = im.convert("RGB")
            layout = ResolutionAdapter(*rgb.size)
            # Use the live entry, including windowed layout recovery and local OCR.
            cache = {}
            reader = LightweightCardOcr()
            event = event_reader.visible_events(rgb, layout, reader, cache)
            assert event and event.get("act") == 4 and event.get("flowers") == 310
            assert event["costs"] == [90,90,-60,-40] and len(event["options"]) == 4
            assert event_reader.visible_events(rgb, layout, reader, cache) == event
            event_checks.append({
                "file": act4_img.name,
                "size": list(rgb.size),
                "card_centers": len(cache["centers"]),
                "act": event["act"], "flowers": event["flowers"],
                "costs": event["costs"], "options": event["options"],
            })

    # Check real hud-samples frames exist and load cleanly
    hud_dir = ROOT / "data/field_tests/20261229/hud-samples"
    hud_frames = sorted(hud_dir.glob("*.jpg"))[:10] if hud_dir.is_dir() else []
    hud_loaded = 0
    for fp in hud_frames:
        with Image.open(fp) as im:
            if im.width > 0 and im.height > 0:
                hud_loaded += 1

    return {
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        "mechanics_total": len(mechanics),
        "index_total": len(index),
        "slime_total": len(slime_keys),
        "slime_mechanics_covered": len(slime_covered),
        "slime_icon_recall": f"{len(slime_keys) - len(slime_missed)}/{len(slime_keys)}",
        "slime_missed": slime_missed,
        "event_checks": event_checks,
        "hud_samples_loaded": hud_loaded,
    }


def _run_planning_stage() -> dict:
    # Real Act 4 06:11:12 scenario from data/diagnostics/2026-12-29.jsonl
    available = {
        "阿蕾奇诺": {"level": 90, "vigor": 2, "element": "Pyro"},
        "行秋": {"level": 90, "vigor": 2, "element": "Hydro"},
        "希格雯": {"level": 90, "vigor": 2, "element": "Hydro"},
        "娜维娅": {"level": 90, "vigor": 2, "element": "Geo"},
        "哥伦比娅": {"level": 90, "vigor": 2, "element": "Hydro"},
        "叶洛亚": {"level": 90, "vigor": 2, "element": "Geo"},
        "兹白": {"level": 90, "vigor": 2, "element": "Geo"},
        "班尼特": {"level": 90, "vigor": 0, "element": "Pyro"},  # exhausted vigor must be excluded
    }
    facts_slime = {
        "act": 4,
        "title": "战斗·守护桥段",
        "advantage": "水元素角色优势",
        "enemies": ["熔岩游像·流燃体", "火史莱姆"],
        "available": available,
    }
    analyst = _ReplayAnalyst([
        {"team": ["阿蕾奇诺", "行秋", "希格雯", "娜维娅"], "reason": "火水蒸发配岩结晶抗火敌"},
        {"team": ["哥伦比娅", "行秋", "叶洛亚", "兹白"], "reason": "水岩主力避开火免疫"},
    ])
    metrics: dict = {}

    def _fake_ask_json(a, prompt, data, m=None, *, timeout=None):
        return a.next_payload(prompt, data)

    with patch.object(oc, "_ask_json", side_effect=_fake_ask_json):
        team, reason, _ = oc.ask_team(analyst, facts_slime, metrics)

    assert team == ["哥伦比娅", "行秋", "叶洛亚", "兹白"], f"Unexpected team: {team}"
    assert "immunity_rejected" in metrics, "Hard immunity gate did not record rejection"
    assert len(analyst.calls) == 2, "Expected 1 rejection + 1 retry"
    assert "班尼特" not in analyst.calls[0]["data"]["available"], "Exhausted vigor character leaked into prompt"
    assert "火史莱姆" in analyst.calls[1]["data"].get("correction", ""), "Structured rejection missing in retry"

    # Partial recognition preload reuse check
    detail = {
        "act": 4, "enemies": ["熔岩游像·流燃体", ""], "star_seconds": 180,
        "objective": "守护镇石", "star_challenge": "35%", "advantage": "水元素角色优势",
        "available": {"阿蕾奇诺": {"vigor": 2}, "行秋": {"vigor": 2}},
    }
    team_view_same = dict(detail)
    team_view_filled = dict(detail, enemies=["熔岩游像·流燃体", "火史莱姆"])
    team_view_conflict = dict(detail, enemies=["冰史莱姆", ""])
    assert oc._same_battle(detail, team_view_same) is True
    # Identifying a missing icon can add an immunity and invalidate the old team.
    assert oc._same_battle(detail, team_view_filled) is False
    assert oc._same_battle(detail, team_view_conflict) is False

    # Slot-4 high-RES carry check (real Act 4 05:26:09 case: 阿蕾奇诺 in slot 4 vs 流燃体)
    slot4_analyst = _ReplayAnalyst([
        {"team": ["哥伦比娅", "希格雯", "娜维娅", "阿蕾奇诺"], "reason": "水岩火混搭"},
        {"team": ["哥伦比娅", "行秋", "希格雯", "娜维娅"], "reason": "水岩避开高火抗"},
    ])
    slot4_metrics: dict = {}
    with patch.object(oc, "_ask_json", side_effect=_fake_ask_json):
        slot4_team, _, _ = oc.ask_team(
            slot4_analyst,
            {"act": 4, "title": "战斗·守护桥段", "enemies": ["熔岩游像·流燃体", ""], "available": available},
            slot4_metrics,
        )
    assert slot4_team == ["哥伦比娅", "行秋", "希格雯", "娜维娅"], f"Unexpected slot4 team: {slot4_team}"
    assert "阿蕾奇诺" in slot4_metrics.get("immunity_rejected", ""), "Slot-4 high-RES carry was not rejected"

    # Defensive hazard summary check (shield + optional future flying/mechanic fields)
    hazard_summary = oc._enemy_facts({"enemies": ["熔岩游像·流燃体", "魔像禁卫", "火史莱姆"]})["enemy_hazards"]
    assert "Pyro" in hazard_summary["immune"] and "Pyro" in hazard_summary["high_res"]
    assert "Geo" in hazard_summary["shield"]

    return {
        "pyro_slime_blocked": True,
        "slot4_high_res_carry_blocked": True,
        "rejection_reason": metrics["immunity_rejected"],
        "selected_team": team,
        "vigor_zero_excluded": True,
        "unchanged_partial_reused": True,
        "new_enemy_invalidated_preload": True,
        "same_battle_conflict_rejected": True,
        "hazard_summary_keys": sorted(k for k, v in hazard_summary.items() if v),
    }


def _run_rotation_stage() -> dict:
    team = ["哥伦比娅", "行秋", "叶洛亚", "兹白"]
    valid_payload = {
        "guide": ["行秋起手挂水", "哥伦比娅与兹白轮转", "低血切人补技能"],
        "blocks": [
            ["行秋", "E", "Q"],
            ["叶洛亚", "E", "Q"],
            ["哥伦比娅", "E", "Q"],
            ["兹白", "E", "普攻@2.5", "Q"],
        ],
    }
    analyst = _ReplayAnalyst([valid_payload])
    with patch.object(oc, "_ask_json", side_effect=lambda a, p, d, m=None, *, timeout=None: a.next_payload(p, d)):
        keys = oc.ask_rotation(analyst, team, {"act": 4, "enemies": ["熔岩游像·流燃体", "火史莱姆"], "star_seconds": 180})
    assert oc._valid_rotation(team, keys), f"Invalid rotation: {keys}"
    assert len(keys) == 9
    # Duplicate consecutive timed attack from Act 3 04:31:49 log must be rejected
    dup_bad = ["行秋 E", "行秋 普攻@1", "行秋 普攻@1", "叶洛亚 E", "哥伦比娅 Q", "兹白 E"]
    assert oc._valid_rotation(team, dup_bad) is False, "Duplicate consecutive timed attack was accepted"
    return {"team": team, "steps": len(keys), "schema_valid": True, "dup_timed_attack_rejected": True}


def _run_defense_replay_stage() -> dict:
    live_root = Path(os.environ.get("THEATER_LIVE_SAMPLES_DIR") or (ROOT / "data" / "field_tests" / "live"))
    replay_path = live_root / "replay-074156" / "results.json"
    if not replay_path.is_file():
        return {"skipped": True, "reason": "replay-074156/results.json not found"}
    rows = json.loads(replay_path.read_text(encoding="utf-8"))
    report = SimpleNamespace(summary=lambda now: {"interrupted": 0})
    triggers = []
    with tempfile.TemporaryDirectory() as tmp:
        mem = RotationMemory(Path(tmp) / "rot.json", parent=99999)
        now = 10000.0
        for row in rows:
            mem.reset_attempt()
            ctx = {"act": 4, "enemies": row["enemies"], "title": "战斗·守护桥段", "star_seconds": 180}
            if "trigger" not in row:
                # 5th replay: above goal (58% vs 35%) must NOT trigger
                obj = {"monolith_percent": 58, "monolith_target": 35, "defense_remaining_s": 175, "monolith_age_ms": 100}
                ev = mem.observe_defense(ctx, row["team"], obj, now, report)
                assert ev is None, f"Unexpected false trigger on row 5: {ev}"
                triggers.append({"team": row["team"], "triggered": False})
                now += 5000
                continue
            obj1 = {"monolith_percent": row["hp"], "monolith_target": row["target"],
                    "defense_remaining_s": row["left"], "monolith_age_ms": 100}
            obj2 = {"monolith_percent": row["hp"], "monolith_target": row["target"],
                    "defense_remaining_s": max(1, row["left"] - 1), "monolith_age_ms": 100}
            assert mem.observe_defense(ctx, row["team"], obj1, now, report) is None
            ev = mem.observe_defense(ctx, row["team"], obj2, now + 500, report)
            assert ev is not None, f"Expected defense_pressure trigger for {row}"
            triggers.append({"team": row["team"], "hp": row["hp"], "triggered": True})
            now += 5000
    assert sum(1 for t in triggers if t["triggered"]) == 4
    assert triggers[-1]["triggered"] is False
    return {"replayed": len(rows), "triggered": 4, "false_triggers": 0, "triggers": triggers}


def main() -> int:
    summary = {
        "vision": _run_vision_stage(),
        "planning": _run_planning_stage(),
        "rotation": _run_rotation_stage(),
        "defense_replay": _run_defense_replay_stage(),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
