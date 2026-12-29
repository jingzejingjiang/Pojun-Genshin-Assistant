"""Generate synthetic stage fixtures; never predicts the live game."""
import argparse
import hashlib
import json
from pathlib import Path


def label(value):
    return isinstance(value, str) and 0 < len(value) <= 64 and all(
        c.isascii() and (c.isalnum() or c in '-_.') for c in value
    )


def generate(config, seed):
    if (not isinstance(config, dict) or config.get('simulation_only') is not True
            or not label(config.get('fixture_id')) or type(seed) is not int or not 0 <= seed < 2**64):
        raise ValueError('invalid synthetic fixture or seed')
    templates = config.get('templates')
    slots = config.get('slots')
    if not isinstance(templates, dict) or not 1 <= len(templates) <= 100 or not isinstance(slots, list) or not 1 <= len(slots) <= 100:
        raise ValueError('invalid template or act slots list')
    for name, tags in templates.items():
        if not label(name) or not isinstance(tags, list) or len(tags) > 32 or not all(map(label, tags)) or len(set(tags)) != len(tags):
            raise ValueError('invalid template tags')
    acts, seen = [], set()
    for slot in slots:
        if not isinstance(slot, dict) or set(slot) not in ({'name','requires','pinned'}, {'name','requires','choices'}):
            raise ValueError('act slot needs exactly one pin or choice list')
        name, tags = slot['name'], slot['requires']
        if not label(name) or name in seen or not isinstance(tags, list) or len(tags) > 32 or not all(map(label, tags)):
            raise ValueError('invalid or duplicate act slot')
        seen.add(name)
        choices = [slot['pinned']] if 'pinned' in slot else slot['choices']
        if not isinstance(choices, list) or not 1 <= len(choices) <= 100 or not all(map(label, choices)) or len(set(choices)) != len(choices) or any(c not in templates for c in choices):
            raise ValueError('invalid choice list')
        eligible = sorted(c for c in choices if set(tags).issubset(templates[c]))
        if not eligible:
            raise ValueError('no eligible template in act slot')
        # Stable pseudo-random ordering, not empirical game odds.
        chosen = min(eligible, key=lambda item: hashlib.sha256(f'{seed}:{config["fixture_id"]}:{name}:{item}'.encode('ascii')).digest())
        acts.append({'slot': name, 'template': chosen, 'selection': 'pinned' if 'pinned' in slot else 'sampled', 'eligible': eligible})
    return {'simulation_only': True, 'fixture_id': config['fixture_id'], 'seed': seed, 'acts': acts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', required=True, type=Path)
    parser.add_argument('--seed', required=True, type=int)
    args = parser.parse_args()
    try:
        with args.fixture.open('rb') as fh:
            data = fh.read(65537)
        if len(data) > 65536:
            raise ValueError('fixture too large')
        out = generate(json.loads(data), args.seed)
    except (OSError, ValueError, RecursionError) as exc:
        parser.error('could not generate synthetic fixture: ' + (str(exc) if isinstance(exc, ValueError) and not isinstance(exc, (json.JSONDecodeError, UnicodeError)) else 'invalid input'))
    print(json.dumps(out, ensure_ascii=True))


if __name__ == '__main__':
    main()
