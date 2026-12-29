"""Read-only hints from exact-party BetterGI AutoFight files already on this PC.

Format reference: https://www.bettergi.com/feats/task/domain.html
Public directory: https://github.com/babalae/bettergi-scripts-list/tree/main/repo/combat

Only known combat symbols and bounded durations leave this module. No code,
conditions, keyboard commands, filenames or free-form metadata are passed on.
"""
from __future__ import annotations

import json
import os
import re
from itertools import islice
from pathlib import Path

_MAX_SIZE = 64 * 1024
_MAX_MOVES = 64


def _roots():
    explicit = os.environ.get("BETTERGI_AUTOFIGHT_DIR")
    if explicit:
        path = Path(explicit)
        if path.is_absolute() and not str(path).startswith(("\\\\", "//")):
            yield path
        return
    yield Path(__file__).resolve().parents[3] / "data" / "AutoFight"
    for env in ("LOCALAPPDATA", "APPDATA", "ProgramFiles"):
        base = os.environ.get(env)
        if base:
            yield Path(base) / "BetterGI" / "User" / "AutoFight"


def _link(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _files(root, depth=0, budget=None):
    if budget is None:
        budget = iter(range(512))
    try:
        if _link(root) or not root.is_dir():
            return
        # Prefer JSON over TXT when both have the same base name.
        for path in sorted(islice(root.iterdir(), 256)):
            if next(budget, None) is None:
                return
            if _link(path):
                continue
            if path.is_file() and path.suffix.lower() in {".txt", ".json"}:
                yield path
            elif depth < 3 and path.is_dir():
                yield from _files(path, depth + 1, budget)
    except OSError:
        return


def _moves(text):
    # Hold/wait parameters are part of a single skill, not two commands.
    text = text.lower().replace(" ", "")
    text = text.replace("(hold,wait)", "(hold)").replace("(wait,hold)", "(hold)")
    for part in text.split(","):
        part = part.strip()
        if part in ("q", "burst"):
            yield "Q"
        elif re.fullmatch(r"(?:e|skill)(?:\((?:hold|wait)\))?", part):
            yield "长按E" if "hold" in part else "E"
        elif match := re.fullmatch(r"(attack|charge)(?:\((\d{1,2}(?:\.\d{1,3})?)\))?", part):
            name = "普攻" if match[1] == "attack" else "重击"
            if match[2] is None:
                yield name
            elif 0 < float(match[2]) <= 10:
                yield f"{name}@{match[2]}"


def _rows(raw):
    for line in raw.splitlines():
        for part in line.partition("//")[0].split(";"):
            if part.strip():
                name, moves = part.split(None, 1)
                yield name, moves


def _parse(raw, is_json, team):
    phases = {}
    if is_json:
        doc = json.loads(raw)
        actions = doc["actions"]
        opener = doc.get("info", {}).get("preActions", [])
        if not isinstance(opener, list) or not isinstance(actions, list):
            return {}
        phases["opener"] = _rows("\n".join(opener))
        # This is a priority list, not an unconditional sequence. Do not
        # evaluate expressions or forward any of their text to the planner.
        phases["priority"] = (
            (a["character"], a["action"]) for a in sorted(actions, key=lambda a: int(a["index"]))
            if a.get("character") and a.get("action")
            and str(a.get("condition", {}).get("expression", "")).strip().lower() != "false"
        )
    else:
        phases["sequence"] = _rows(raw)

    result = {"source": "BetterGI"}
    seen = set()
    remaining = _MAX_MOVES
    for phase, entries in phases.items():
        hints = []
        for name, text in entries:
            if name not in team:
                return {}
            moves = list(_moves(text))
            if not moves:
                continue
            remaining -= len(moves)
            if remaining < 0:
                return {}
            seen.add(name)
            hints.append([name, *moves])
        if hints:
            result[phase] = hints
    return result if seen == team else {}


def _conditions(raw, team):
    from .bgi_conditions import compile_condition

    rules = {}
    unguarded = set()
    for row in json.loads(raw)["actions"]:
        name = row.get("character")
        if name not in team:
            continue
        expression = row.get("condition", {}).get("expression", "")
        if str(expression).strip().lower() == "false":
            continue
        actions = list(_moves(row.get("action", "")))
        if not actions:
            continue
        # Conditions belong to a whole row. Never reinterpret a compound
        # action's predicate as a condition on every individual key press.
        key = actions[0].partition("@")[0]
        compiled = compile_condition(expression, team) if len(actions) == 1 else ()
        if not compiled:
            unguarded.add((name, key))
        else:
            rules.setdefault((name, key), []).extend(compiled)
    result = {}
    for (name, key), branches in rules.items():
        if (name, key) not in unguarded:
            result.setdefault(name, {})[key] = tuple(branches)
    return {"team": sorted(team), "rules": result} if result else {}


def _lookup(team, *, conditions=False):
    if not isinstance(team, list) or len(team) != 4 or not all(
        isinstance(n, str) and n and n.strip() == n for n in team
    ) or len(set(team)) != 4:
        return {}
    for root in _roots():
        if str(root).startswith(("\\\\", "//")):
            continue
        for path in islice(_files(root), 128):
            try:
                with path.open("rb") as stream:
                    data = stream.read(_MAX_SIZE + 1)
                if len(data) > _MAX_SIZE:
                    continue
                raw = data.decode("utf-8-sig")
                is_json = path.suffix.lower() == ".json"
                hints = _parse(raw, is_json, set(team))
                if hints:
                    if conditions:
                        return _conditions(raw, set(team)) if is_json else {}
                    return hints
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
                continue
    return {}


def strategy_reference(team: list[str]) -> dict:
    """Return optional normalized hints for one exact party, or an empty dict."""
    return _lookup(team)


def strategy_conditions(team: list[str]) -> dict:
    """Local-only conditions. Load once per party, outside the capture loop."""
    return _lookup(team, conditions=True)
