"""Opt-in, bounded local replay samples for a single control center session."""
import json
import os
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from PIL import ImageDraw


class FieldRecorder:
    def __init__(self, folder, expires):
        self.folder = folder
        self.expires = expires
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="field-record")
        self.pending = None
        self.last = 0
        self.count = 0
        self.signature = None
        self._last_thumb = None
        self._last_check = 0.0

    @classmethod
    def for_session(cls):
        base = Path(__file__).resolve().parents[3] / "data" / "field_tests"
        try:
            opt = json.loads((base / "capture-session.json").read_text(encoding="utf-8-sig"))
            if opt.get("parent") != os.getppid() or not time.time() < opt.get("expires", 0):
                return None
            folder = base / time.strftime("%Y%m%d")
            folder.mkdir(exist_ok=True)
            return cls(folder, opt["expires"])
        except (OSError, ValueError, TypeError):
            return None

    def observe(self, frame, step, session):
        now = time.monotonic()
        if time.time() >= self.expires or self.count >= 900 or now - self._last_check < 0.4 or (self.pending and not self.pending.done()):
            return
        self._last_check = now
        actual = step or session._last_step
        snap = actual.snapshot if step else None
        roster = list(session._visible_roster.copy().values())
        summary = actual.summary if actual.in_combat else actual.stage_label
        events = session._event_data if actual.stage_label == "选卡" else None
        partner = getattr(actual, "partner", None)
        signature = (summary, repr(roster), tuple(actual.squad), repr(events), actual.card_index, repr(partner))
        thumb = frame.resize((24, 16), 0).convert("L").tobytes()
        changed = self._last_thumb and sum(abs(a-b) > 32 for a,b in zip(thumb, self._last_thumb)) > 45
        if signature == self.signature and now - self.last < (1.2 if changed else 5 if snap else 20):
            return
        self._last_thumb = thumb
        self.signature = signature
        self.last = now
        self.count += 1
        record = dict(time=time.time(), stage=actual.stage_label, steps=actual.rotation_steps,
                      progress=actual.combat_progress_text, automation=actual.automation_status,
                      squad=actual.squad, slot=snap.active_slot if snap else None,
                      skill=snap.skill_ready if snap else None, burst=snap.burst_ready if snap else None,
                      roster=roster, confirmation=session._last_confirm, card_index=actual.card_index,
                      source=actual.source, published=bool(step), events=events, partner=partner,
                      act=session.progress.current_act if session.progress else None)
        self.pending = self.pool.submit(self._write, frame, record)

    def _write(self, frame, record):
        im = frame.copy()
        w, h = im.size
        ImageDraw.Draw(im).rectangle((int(w*.78), int(h*.94), w, h), fill="black")
        name = f"game-{time.time_ns()}.jpg"
        im.save(self.folder / name, quality=92, subsampling=0)
        with (self.folder / "observations.jsonl").open("a", encoding="utf-8") as f:
            print(json.dumps(dict(record, image=name), ensure_ascii=False), file=f)
