"""Run once for a season release. Only public character catalog facts are sent."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater.deepseek_analyst import DeepSeekTheaterAnalyst
from pojun.games.genshin_theater.season_db import SeasonDatabase
from pojun.games.genshin_theater.season_library import SHARED, SeasonLibrary


class BuildLog:
    def emit(self, event, **facts):
        print(event, facts, flush=True)


def main():
    analyst = DeepSeekTheaterAnalyst(config_path=ROOT / "data" / "config.json")
    analyst.planning_routes.update(precompute=True)
    notes = SeasonLibrary(analyst, SHARED, BuildLog())
    season = SeasonDatabase().get_active_season()
    notes.observe(season)
    worker = notes.worker
    if worker:
        worker.join()
    return 0 if notes.pairs else 1


if __name__ == "__main__":
    raise SystemExit(main())
