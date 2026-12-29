"""Launch the Pojun Control Hub backend (v0.6.0).

Usage:
    python scripts/run_launcher.py --server-only --port-file <path>
    python scripts/run_launcher.py --open-browser
    python scripts/run_launcher.py --auto-close 0.2
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.core.logging_setup import enable_crash_hooks, setup_app_logging
from pojun.hub_api import HubApiServer


def main(argv: list[str] | None = None) -> int:
    app_log_path = ROOT / "data" / "pojun.log"
    crash_log_path = ROOT / "data" / "crash_fault.log"
    setup_app_logging(app_log_path)
    enable_crash_hooks(crash_log_path)
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Pojun Control Hub Backend")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--port-file", default="")
    parser.add_argument("--server-only", action="store_true")
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--auto-close", type=float, default=0.0)
    args = parser.parse_args(argv)

    server = HubApiServer(host=args.host, port=args.port)
    if args.port_file:
        pf = Path(args.port_file)
        pf.parent.mkdir(parents=True, exist_ok=True)
        pf.write_text(str(server.port), encoding="utf-8")

    print(f"HUB_URL={server.url}", flush=True)

    if args.open_browser and not args.server_only:
        threading.Timer(0.25, lambda: webbrowser.open(server.url)).start()

    if args.auto_close > 0:
        server.start_background()
        time.sleep(args.auto_close)
        server.close()
        return 0

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
