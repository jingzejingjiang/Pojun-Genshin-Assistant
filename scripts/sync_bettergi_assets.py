"""Sync upstream BetterGI combat_avatar.json (GPL-3.0) into local assets/."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

UPSTREAM_URL = (
    "https://raw.githubusercontent.com/babalae/better-genshin-impact/main/"
    "BetterGenshinImpact/GameTask/AutoFight/Assets/combat_avatar.json"
)


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    out_path = root / "assets" / "combat_avatar.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        UPSTREAM_URL,
        headers={"User-Agent": "Pojun-Genshin-Assistant-asset-sync/0.1"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read().decode("utf-8")
    parsed = json.loads(data)
    out_path.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Synced {len(parsed)} characters -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
