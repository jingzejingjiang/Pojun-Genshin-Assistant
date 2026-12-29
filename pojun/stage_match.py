"""Offline match of visible VLM fields against a reviewed stage index."""
import argparse
import json
import math
from pathlib import Path
import sys
import unicodedata

FIELDS = ('enemies', 'objective', 'arena', 'text')
ALIASES = {
    'act': 'act', '幕次': 'act', '幕': 'act',
    'enemies': 'enemies', 'enemy': 'enemies', '敌人': 'enemies', '敌方': 'enemies', '敌人名称': 'enemies',
    'objective': 'objective', '目标': 'objective', '挑战目标': 'objective',
    'arena': 'arena', '场地': 'arena', '场景': 'arena',
    'text': 'text', '界面文本': 'text', '画面文字': 'text',
}
UNKNOWN = {'unknown', '不清楚', '未知', '无法辨认', '看不清'}
MAX_FILE_BYTES = 1024 * 1024


def normalized(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 240:
        raise ValueError('evidence values must be nonempty strings of at most 240 characters')
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def values(raw):
    raw = [raw] if isinstance(raw, str) else raw
    if not isinstance(raw, list) or len(raw) > 32:
        raise ValueError('evidence must be a string or a bounded list of strings')
    return {value for item in raw if (value := normalized(item)) not in UNKNOWN}


def require_string(record, key):
    val = record.get(key)
    if not isinstance(val, str) or not val.strip() or len(val) > 100:
        raise ValueError(f'missing or invalid {key}')
    return val


def reviewed_catalog(catalog):
    if not isinstance(catalog, dict) or type(catalog.get('schema_version')) is not int or catalog['schema_version'] != 1:
        raise ValueError('expected catalog schema_version=1')
    require_string(catalog, 'season_id')
    require_string(catalog, 'season_revision')
    if type(catalog.get('demo')) is not bool:
        raise ValueError('catalog must declare whether it is synthetic')
    sources = catalog.get('sources', [])
    if not isinstance(sources, list) or not all(isinstance(item, str) and item.startswith('https://') for item in sources) or (not catalog['demo'] and not sources):
        raise ValueError('non-demo catalogs require reviewed HTTPS sources')
    raw_stages = catalog.get('stages')
    if not isinstance(raw_stages, list) or not raw_stages or len(raw_stages) > 500:
        raise ValueError('catalog must have 1–500 reviewed stage signatures')
    seen, stages = set(), []
    for item in raw_stages:
        if not isinstance(item, dict):
            raise ValueError('each stage must be an object')
        label = require_string(item, 'reference')
        if label in seen:
            raise ValueError('duplicate catalog reference')
        seen.add(label)
        act = normalized(require_string(item, 'act'))
        raw_features = item.get('features')
        if not isinstance(raw_features, dict) or not set(raw_features) <= set(FIELDS):
            raise ValueError('unknown catalog evidence field')
        feat = {name: values(options) for name, options in raw_features.items()}
        if sum(bool(content) for content in feat.values()) < 2:
            raise ValueError('catalog stage needs at least two nonempty evidence fields')
        stages.append((label, act, feat))
    return stages


def observed(record):
    evidence, act = {name: set() for name in FIELDS}, set()
    if 'act' in record:
        act.update(values(record['act']))
    raw_features = record.get('features', {})
    if not isinstance(raw_features, dict):
        raise ValueError('features must be an object')
    raw_obs = record.get('observations', [])
    if not isinstance(raw_obs, list) or len(raw_obs) > 40:
        raise ValueError('observations must be a bounded list')
    items = list(raw_features.items())
    for item in raw_obs:
        if not isinstance(item, dict) or not isinstance(item.get('field'), str):
            raise ValueError('invalid observation')
        items.append((item['field'], item.get('value')))
    for field, value in items:
        key = ALIASES.get(normalized(field))
        if key == 'act':
            act.update(values(value))
        elif key in evidence:
            evidence[key].update(values(value))
    return evidence, act


def match_stage(catalog, record, minimum=2):
    if type(minimum) is not int or not 2 <= minimum <= len(FIELDS):
        raise ValueError('minimum must be 2, 3 or 4 distinct fields')
    stages = reviewed_catalog(catalog)
    result = {'season_id': catalog['season_id'], 'season_revision': catalog['season_revision'],
              'demo': catalog['demo'], 'act': None, 'reference': None,
              'status': 'abstain', 'reason': None, 'candidates': []}
    if not isinstance(record, dict):
        return {**result, 'reason': 'invalid_observation'}
    if (record.get('season_id'), record.get('season_revision')) != (catalog['season_id'], catalog['season_revision']):
        return {**result, 'reason': 'season_revision_mismatch'}
    conf = record.get('confidence', 1)
    if record.get('mode') == 'mock' or record.get('scene') == 'unknown' or type(conf) not in (int, float) or not math.isfinite(conf) or not 0.70 <= conf <= 1:
        return {**result, 'reason': 'observation_not_reliable'}
    try:
        evidence, act = observed(record)
    except (ValueError, TypeError, OverflowError):
        return {**result, 'reason': 'invalid_observation'}
    if len(act) != 1:
        return {**result, 'reason': 'act_missing_or_conflicting'}
    result['act'] = next(iter(act))
    scores = []
    for ref, stage_act, signatures in stages:
        if stage_act != result['act']:
            continue
        matched, conflicting, missing = [], [], []
        for name in FIELDS:
            seen, known = evidence[name], signatures.get(name, set())
            if not seen or not known:
                missing.append(name)
            elif seen <= known:
                matched.append(name)
            else:
                conflicting.append(name)
        scores.append({'reference': ref, 'score': len(matched), 'matched': matched,
                       'missing': missing, 'conflicting': conflicting})
    scores.sort(key=lambda x: (bool(x['conflicting']), -x['score'], x['reference']))
    result['candidates'] = scores
    if not scores:
        return {**result, 'reason': 'act_not_in_catalog'}
    eligible = [x for x in scores if not x['conflicting'] and x['score'] >= minimum]
    if not eligible:
        reason = 'conflicting_evidence' if any(x['conflicting'] for x in scores) else 'too_few_fields'
        return {**result, 'reason': reason}
    if len(eligible) > 1 and eligible[0]['score'] == eligible[1]['score']:
        return {**result, 'reason': 'tied_candidates'}
    return {**result, 'status': 'matched', 'reason': 'unique_best_visible_match', 'reference': eligible[0]['reference']}


def read_file(path):
    with path.open('rb') as handle:
        data = handle.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError('input exceeds 1 MiB')
    return data.decode('utf-8-sig')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Offline matching of VLM visible features to reviewed stage signatures')
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--minimum-fields', type=int, choices=(2, 3, 4), default=2)
    args = parser.parse_args(argv)
    try:
        catalog = json.loads(read_file(args.catalog))
        reviewed_catalog(catalog)
        raw = read_file(args.input)
        try:
            records = json.loads(raw)
            records = records if isinstance(records, list) else [records]
        except json.JSONDecodeError:
            records = [json.loads(line) for line in raw.splitlines() if line.strip()]
        if not records or len(records) > 200:
            raise ValueError('input must have 1–200 records')
        for index, record in enumerate(records, 1):
            result = match_stage(catalog, record, args.minimum_fields)
            print(json.dumps({'record': index, **result}, ensure_ascii=True, allow_nan=False))
        return 0
    except (OSError, ValueError, RecursionError, OverflowError):
        print('Invalid stage catalog or observations; check schema, sizes and UTF-8.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
