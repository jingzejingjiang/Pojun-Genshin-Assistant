"""Headless live-chain self check (no game window required).

Uses a synthetic card screen and mock OCR. The default probe checks the session
and overlay plumbing without any model request. Only --online calls the gateway.

    python scripts\\self_check_live.py
    python scripts\\self_check_live.py --online
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

# Default single-threaded BLAS/OpenMP before importing numpy-backed libraries
# to prevent OpenBLAS memory-allocation crashes on Windows.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.account_store import AccountStore, DEFAULT_CONFIG_PATH
from pojun.games.genshin_theater.card_ocr import LightweightCardOcr
from pojun.games.genshin_theater.deepseek_analyst import DeepSeekTheaterAnalyst, LiveDecisionResult
from pojun.games.genshin_theater.live_session import LiveSessionConfig, LiveTheaterSession
from pojun.games.genshin_theater.runtime_engine import live_step_to_overlay_state
from pojun.games.genshin_theater.theater_decision import RosterCharacter

CARD_TEXTS = ["战斗事件 · 遗迹重机集群", "战斗事件 · 浊水幻灵群落", "战斗事件 · 渊火咏者双人组"]


def run_bettergi_compliance_checks(repo_root: Path = ROOT) -> list[tuple[str, bool, str]]:
    """Verify the 6 BetterGI anti-risk compliance redlines via ci_gate.scan_compliance()."""
    try:
        from scripts import ci_gate
    except ImportError:
        import ci_gate  # type: ignore[no-redef]

    findings, _error_count = ci_gate.scan_compliance(repo_root, strict_warnings=False)
    by_rule: dict[str, list[object]] = {}
    for finding in findings:
        by_rule.setdefault(finding.rule_id, []).append(finding)

    redline_labels: list[tuple[str, str]] = [
        ("BGI-01-MEM-RW", "零内存读写"),
        ("BGI-02-INJECTION", "零进程注入"),
        ("BGI-03-DLL-HOOK", "零DLL挂钩"),
        ("BGI-04-PACKET", "零封包修改"),
        ("BGI-05-GAME-FILES", "零游戏文件修改"),
        ("BGI-06-FULLSCREEN-CAP", "仅外部只读抓帧"),
    ]
    results: list[tuple[str, bool, str]] = []
    in_game_dir = "genshin impact game" in str(repo_root).lower()
    for rule_id, label in redline_labels:
        rule_findings = by_rule.get(rule_id, [])
        blocking = [f for f in rule_findings if getattr(f, "severity", "ERROR") == "ERROR"]
        if rule_id == "BGI-05-GAME-FILES" and in_game_dir:
            results.append((label, False, "部署目录位于游戏本体内"))
            continue
        if blocking:
            hits = ", ".join(f"{Path(f.file).name}:{f.line}" for f in blocking[:3])
            results.append((label, False, f"违规命中: {hits}"))
        elif rule_findings:
            hits = ", ".join(f"{Path(f.file).name}:{f.line}" for f in rule_findings[:3])
            results.append((label, True, f"WARN(非阻断): {hits}"))
        else:
            note = "独立部署目录，未检出违规调用" if rule_id == "BGI-05-GAME-FILES" else "未检出违规调用"
            results.append((label, True, note))
    return results


def build_card_frame() -> Image.Image:
    img = Image.new("RGB", (1920, 1080), (18, 18, 24))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 1919, 70), fill=(12, 12, 18))
    for x1, x2 in ((300, 620), (790, 1110), (1280, 1600)):
        draw.rectangle((x1, 300, x2, 760), fill=(205, 192, 168))
        draw.rectangle((x1 + 12, 312, x2 - 12, 748), fill=(70, 64, 58))
    return img


def build_roster() -> list[RosterCharacter]:
    return [
        RosterCharacter(key="Furina", level=90, constellation=0, power_score=150.0, element="Hydro", is_carry=True),
        RosterCharacter(key="Neuvillette", level=90, constellation=0, power_score=148.0, element="Hydro", is_carry=True),
        RosterCharacter(key="Arlecchino", level=90, constellation=0, power_score=146.0, element="Pyro", is_carry=True),
        RosterCharacter(key="Mavuika", level=90, constellation=0, power_score=145.0, element="Pyro", is_carry=True),
        RosterCharacter(key="Xilonen", level=80, constellation=0, power_score=120.0, element="Geo"),
        RosterCharacter(key="Bennett", level=80, constellation=6, power_score=118.0, element="Pyro"),
        RosterCharacter(key="Xiangling", level=80, constellation=6, power_score=116.0, element="Pyro"),
        RosterCharacter(key="Xingqiu", level=80, constellation=6, power_score=114.0, element="Hydro"),
    ]


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="用合成画面和模拟文字检查会话与浮窗，默认不请求模型。")
    parser.add_argument("--online", action="store_true", help="通过已配置的网关验证在线模型，会消耗额度")
    parser.add_argument("--config", default="")
    parser.add_argument("--cards", type=int, default=3)
    args = parser.parse_args(argv)

    call_count = {"n": 0}

    def fake_ocr(_crop: Image.Image) -> str:
        idx = call_count["n"] % len(CARD_TEXTS)
        call_count["n"] += 1
        return CARD_TEXTS[idx]

    compliance = run_bettergi_compliance_checks(ROOT)
    failed_compliance = [c for c in compliance if not c[1]]
    for label, ok, note in compliance:
        tag = "PASS" if ok else "FAIL"
        print(f"[compliance:{tag}] {label} - {note}")
    if failed_compliance:
        return 4

    with tempfile.TemporaryDirectory() as td:
        store = AccountStore(db_path=Path(td) / "accounts.db")
        store.refresh_account_on_login(uid="100000001", characters=build_roster())
        if args.online:
            analyst = DeepSeekTheaterAnalyst(config_path=args.config or DEFAULT_CONFIG_PATH)
        else:
            from unittest.mock import Mock

            analyst = Mock(spec=DeepSeekTheaterAnalyst)
            analyst.analyze_live_decision.return_value = LiveDecisionResult(
                short_verdict="合成画面自检", detailed_reasoning="未调用模型", source="self-check"
            )
        session = LiveTheaterSession(
            config=LiveSessionConfig(uid="100000001", card_count=args.cards, blocking_analysis=True),
            store=store,
            analyst=analyst,
            ocr=LightweightCardOcr(ocr_fn=fake_ocr),
        )

        frame = build_card_frame()
        first = session.step(frame, now_ms=0.0)
        step = session.step(frame, now_ms=400.0)
        if step is None:
            print(f"[fail] gate did not fire (first={first})")
            return 2

        overlay = live_step_to_overlay_state(step)
        if not call_count["n"] or not step.summary or overlay.summary_line != step.summary:
            print("[fail] 合成画面或浮窗状态异常")
            return 2
        if not args.online:
            if step.source != "self-check" or not analyst.analyze_live_decision.call_args.kwargs.get("card_options"):
                print("[fail] 未收到模拟选卡文字")
                return 2
            print("[pass] 合成画面、模拟选卡文字和浮窗状态验证通过，未调用模型")
            return 0

        print(f"summary={step.summary}")
        print(f"card_index={step.card_index} squad={step.squad}")
        print(step.detail)
        if step.source != "deepseek":
            print("[fail] 网关未返回有效决策")
            return 3
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
