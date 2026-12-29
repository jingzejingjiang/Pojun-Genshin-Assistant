"""Background season notes. No UI actions, account data, or executable moves."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import time

from ...core.storage import atomic_write_text
from .ai_presets import validate_online_gateway
from .request_time import compact_request, route_model, routes, RequestTime

SHARED = Path(__file__).resolve().parents[3] / 'assets' / 'season_pairs'
_PROMPT = '原神剧诗当期可用角色内推荐最多16对技能互补的角色组合，排除争抢站场。只返回JSON，如{"pairs":[["甲","乙"]]}，不写理由。名单：'


def _stamp(season, model):
    root = Path(__file__).resolve().parent
    files = (root / 'strategy_guides.json', *(root.parents[2] / 'models' / 'skills' / f
             for f in ('catalog.json','mechanics.json','strategy_notes.json')))
    h = hashlib.sha256(json.dumps([_PROMPT,season,model],sort_keys=True).encode())
    for path in files:
        if path.is_file():
            h.update(path.read_bytes())
    return h.hexdigest()


class SeasonLibrary:
    """Read a release bundle or optionally build a public season pool once."""
    def __init__(self, analyst, directory, log):
        self.analyst, self.log = analyst, log
        self.directory = Path(directory)
        self.lock = threading.Lock()
        self.scope = None
        self.pending = self.worker = None
        self.pairs = []
        self.retry_at = 0

    def observe(self, season, names=None):
        # Player observations never determine the generation scope or the prompt.
        if not getattr(season, "season_id", None) or not season.elements:
            return
        from .online_choice import _catalog
        allowed = set(season.opening_characters or ()) | set(season.special_guests or ())
        pool = tuple(sorted({x.name for x in _catalog().specs
                             if x.element in season.elements or x.name in allowed}))
        scope = (season.season_id, tuple(sorted(season.elements)), pool,
                 route_model(self.analyst, "guide"))
        with self.lock:
            if scope == self.scope and (self.pairs or self.worker or time.time() < self.retry_at):
                return
            self.scope = scope
            self.pairs = []
            self.retry_at = 0
            self.pending = None
            stamp = _stamp(scope, scope[-1])
            for directory in (SHARED, self.directory):
                path = directory / (stamp + ".json")
                try:
                    if path.stat().st_size > 65536:
                        continue
                    obj = json.loads(path.read_text(encoding="utf8"))
                except (OSError, ValueError, RecursionError):
                    continue
                if (isinstance(obj, dict) and obj.get("stamp") == stamp
                        and obj.get("season") == scope[0] and obj.get("model") == scope[-1]
                        and obj.get("names") == list(pool)):
                    from .season_notes import nominations
                    self.pairs = nominations({"pairs": obj.get("pairs")}, pool)
                    if self.pairs:
                        self.log.emit("season_notes_hit", season=scope[0], pairs=len(self.pairs))
                        return
            if (not routes(self.analyst).get("precompute") or
                    not getattr(self.analyst, "api_key", "") or len(pool) < 4):
                self.retry_at = float("inf")
                return
            self.pending = (scope, pool)
            if self.worker is None:
                self.worker = threading.Thread(target=self._work, name='season-notes', daemon=True)
                self.worker.start()

    def relevant(self, season_id, names):
        pool = set(names)
        with self.lock:
            if not self.scope or season_id != self.scope[0]:
                return []
            return [list(row) for row in self.pairs if row[0] in pool and row[1] in pool][:8]

    def _work(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.worker = None
                    return
                scope, names = self.pending
                self.pending = None
            try:
                self._refresh(scope, names)
            except Exception as exc:
                with self.lock:
                    if scope == self.scope:
                        self.retry_at = time.time()+60
                        self.pending = None
                self.log.emit("season_notes_error",reason=type(exc).__name__)

    def _refresh(self, scope, names):
        from .season_notes import prepare, nominations
        model = scope[-1]
        if validate_online_gateway(self.analyst.base_url,model,self.analyst.provider):
            raise ValueError("invalid guide route")
        stamp = _stamp(scope, model)
        path = self.directory / (stamp + ".json")
        data = {"roles": {}}
        for start in range(0, len(names), 40):
            data["roles"].update(prepare(names[start:start+40])["roles"])
        if len(data["roles"])<4:
            raise ValueError("insufficient season data")
        timer = RequestTime("赛季攻略")
        self.log.emit("season_notes_request",season=scope[0],roles=len(data["roles"]),model=model,trace=timer.trace)
        content = _PROMPT + "、".join(sorted(data["roles"]))
        result = timer.run(lambda:compact_request(self.analyst,content,60,2000,stage="guide"))
        choice = result['choices'][0]
        if choice.get("finish_reason")=="length":
            raise ValueError("truncated season notes")
        pairs = nominations(self.analyst._parse_json_content(choice["message"]["content"]),names)
        if not pairs:
            raise ValueError("no scoped notes")
        created = time.time()
        packet = dict(stamp=stamp,created=created,season=scope[0],model=model,
                      names=names,pairs=pairs,source="online_synthesis")
        with self.lock:
            if self.scope!=scope:
                return
            self.pairs = pairs
        self.directory.mkdir(parents=True,exist_ok=True)
        atomic_write_text(path,json.dumps(packet,ensure_ascii=False))
        self.log.emit("season_notes_ready",season=scope[0],pairs=len(pairs),trace=timer.trace)
