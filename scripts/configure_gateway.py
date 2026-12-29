"""One-shot DeepSeek gateway setup for Pojun-Genshin-Assistant.

Reads the API key/base URL already configured for ZCode's OpenAI-compatible provider
(`new-provider` by default) and writes the gitignored `data/config.json`. The key is
never printed; only its length is reported.

Examples:
    python scripts\\configure_gateway.py --from-zcode
    python scripts\\configure_gateway.py --from-zcode --check
    python scripts\\configure_gateway.py --api-key sk-xxx --base-url https://.../v1 --model auto/deepseek-v4.1-flash
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater.account_store import (
    DEFAULT_CONFIG_PATH,
    load_local_config,
    save_local_api_key,
)
from pojun.games.genshin_theater.deepseek_analyst import DeepSeekTheaterAnalyst

DEFAULT_ZCODE_PROVIDER_CONFIG = (
    Path(os.environ.get("USERPROFILE") or Path.home()) / ".zcode" / "v2" / "provider_config.json"
)
GATEWAY_MODEL = "auto/deepseek-v4.1-flash"


def _read_zcode_provider(path: Path, provider: str) -> tuple[str, str]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    rules = data.get("config", {}).get("providerConfigRules", {}).get("providerRules", [])
    for rule in rules:
        if provider not in (rule.get("providerId"), rule.get("providerName")):
            continue
        cfg = rule.get("config", {})
        base_url = str(cfg.get("api", {}).get("baseUrl", "")).rstrip("/")
        api_key = str(cfg.get("access", {}).get("apiKey", "")).strip()
        if not (base_url and api_key):
            raise ValueError(f"provider {provider!r} has no api.baseUrl/apiKey")
        return base_url, api_key
    raise KeyError(f"provider {provider!r} not found in {path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Configure the DeepSeek/OpenAI-compatible gateway")
    parser.add_argument("--from-zcode", action="store_true", help="Reuse ZCode's new-provider key/base URL")
    parser.add_argument("--zcode-config", default=str(DEFAULT_ZCODE_PROVIDER_CONFIG))
    parser.add_argument("--provider", default="new-provider")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--model", default=GATEWAY_MODEL)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--check", action="store_true", help="Send one tiny request to verify the gateway")
    args = parser.parse_args(argv)

    base_url = args.base_url.strip().rstrip("/")
    api_key = args.api_key.strip()
    if args.from_zcode:
        base_url, api_key = _read_zcode_provider(Path(args.zcode_config), args.provider)
    if not api_key:
        parser.error("provide --from-zcode, --api-key, or set DEEPSEEK_API_KEY")
    if not base_url:
        base_url = "https://api.deepseek.com/v1"

    path = save_local_api_key(
        api_key,
        base_url=base_url,
        model=args.model,
        reasoning_effort=("low" if args.model.startswith("auto/") else ""),
        config_path=args.config,
    )
    print(f"[ok] config saved: {path}")
    print(f"[ok] base_url={base_url}")
    print(f"[ok] model={args.model}")
    print(f"[ok] api_key=*** (len={len(api_key)})")

    if args.check:
        cfg = load_local_config(args.config)
        analyst = DeepSeekTheaterAnalyst(config_path=args.config)
        try:
            parsed = analyst._post_chat_completions(
                [
                    {"role": "system", "content": "你必须只输出一个 JSON 对象。"},
                    {"role": "user", "content": '输出 {"ok": true, "model": "' + args.model + '"}'},
                ]
            )
        except Exception as exc:
            print(f"[fail] gateway check: {type(exc).__name__}: {exc}")
            return 1
        print(f"[ok] gateway check: {json.dumps(parsed, ensure_ascii=False)[:200]}")
        print(f"[ok] json_mode={analyst._json_mode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
