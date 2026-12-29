"""Deterministic local evaluation of recorded vision JSONL against reviewed labels."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import sys

from pojun.stage_match import ALIASES, FIELDS, normalized, values

SCENES = {'node_selection', 'lineup', 'combat', 'reward', 'unknown'}
USABLE = {'model_advice', 'insufficient_evidence', 'unverified_node'}
SKIPPED = {'duplicate_frame', 'request_budget_reached', 'invalid_image'}
ERRORS = {'invalid_model_response', 'model_unavailable', 'response_too_large'}
THRESHOLDS = (0.5, 0.7, 0.9)
MAX_BYTES = 4 * 1024 * 1024
MAX_ROWS = 5000
HASH = re.compile(r'[a-f0-9]{64}')
FIELD_NAMES = ('act', *FIELDS)


def bounded_read(path):
    with path.open('rb') as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('input exceeds 4 MiB')
    return data


def strict_json(source):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON property')
            result[key] = value
        return result

    def bad_constant(_):
        raise ValueError('invalid JSON constant')

    return json.loads(source, object_pairs_hook=unique, parse_constant=bad_constant)


def string(record, key):
    value = record.get(key)
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 120:
        raise ValueError(f'invalid {key}')
    return value


def digest(record, key):
    value = string(record, key)
    if not HASH.fullmatch(value):
        raise ValueError(f'invalid {key}')
    return value


def read_labels(manifest):
    if not isinstance(manifest, dict) or type(manifest.get('schema_version')) is not int or manifest['schema_version'] != 1:
        raise ValueError('invalid manifest version')
    string(manifest, 'evaluation_id')
    if type(manifest.get('synthetic')) is not bool:
        raise ValueError('manifest must explicitly label synthetic status')
    labels = manifest.get('labels')
    if not isinstance(labels, list) or not 0 < len(labels) <= MAX_ROWS:
        raise ValueError('expected 1–5000 manifest labels')
    seen, sessions = set(), {}
    for row in labels:
        if not isinstance(row, dict):
            raise ValueError('label is not an object')
        h = digest(row, 'sha256')
        if h in seen:
            raise ValueError('an image hash cannot appear twice in the manifest')
        seen.add(h)
        session, split = string(row, 'session_id'), string(row, 'split')
        if sessions.setdefault(session, split) != split:
            raise ValueError('one recording/session cannot span multiple splits')
        for name in ('season_id', 'season_revision'):
            string(row, name)
        if 'season_sha256' in row:
            digest(row, 'season_sha256')
        if string(row, 'scene') not in SCENES:
            raise ValueError('unknown scene in ground truth')
        expected = row.get('expected_fields', {})
        if not isinstance(expected, dict) or not set(expected) <= set(FIELD_NAMES):
            raise ValueError('unknown expected field')
        if any(not values(v) for v in expected.values()):
            raise ValueError('expected field cannot be empty or unknown')
    return labels


def read_predictions(data):
    rows = []
    for line in data.decode('utf-8-sig').splitlines():
        if not line.strip():
            continue
        row = strict_json(line)
        if not isinstance(row, dict):
            raise ValueError('prediction is not an object')
        rows.append(row)
        if len(rows) > MAX_ROWS:
            raise ValueError('too many prediction rows')
    return rows


def valid_number(value, lower, upper):
    return type(value) in (int, float) and lower <= value <= upper


def fields(row):
    actual = {key: set() for key in FIELD_NAMES}
    observations = row.get('observations')
    if not isinstance(observations, list) or len(observations) > 40:
        raise ValueError('invalid observations')
    for item in observations:
        if not isinstance(item, dict):
            raise ValueError('invalid observation')
        key = ALIASES.get(normalized(item.get('field')))
        if key in actual:
            actual[key].update(values(item.get('value')))
    return actual


def rate(count, total):
    return round(count / total, 6) if total else None


def nearest_rank(sorted_numbers, quantile):
    if not sorted_numbers:
        return None
    return round(sorted_numbers[math.ceil(quantile * len(sorted_numbers)) - 1], 3)


def evaluate(manifest, predictions, split='test'):
    labels = [x for x in read_labels(manifest) if x['split'] == split]
    if not labels:
        raise ValueError('selected split has no labeled images')
    selected = {x['sha256'] for x in labels}
    expected_mode = 'mock' if manifest['synthetic'] else 'vision'
    grouped = {}
    extras = unkeyed = 0
    for row in predictions:
        h = row.get('sha256')
        if not isinstance(h, str) or not HASH.fullmatch(h):
            unkeyed += 1
        elif h not in selected:
            extras += 1
        else:
            grouped.setdefault(h, []).append(row)
    counts, issue, bins = Counter(), Counter(), {}
    latency, calibration = [], []
    field_stats = {key: Counter() for key in FIELD_NAMES}
    for label in labels:
        expected_fields = label.get('expected_fields', {})
        for name in expected_fields:
            field_stats[name]['labeled'] += 1
        rows = grouped.get(label['sha256'], [])
        # Generated v0 JSONL emits duplicate skip events that cannot override a scored result.
        active = [r for r in rows if r.get('status') != 'duplicate_frame']
        if len(active) != 1:
            issue['ambiguous_prediction' if len(active) > 1 else 'only_duplicate_rows' if rows else 'missing_prediction'] += 1
            continue
        row = active[0]
        if row.get('mode') != expected_mode:
            issue['unexpected_mode'] += 1
            continue
        if (row.get('season_id'), row.get('season_revision')) != (label['season_id'], label['season_revision']) or (
            'season_sha256' in label and row.get('season_sha256') != label['season_sha256']
        ):
            issue['season_pin_mismatch'] += 1
            continue
        status = row.get('status')
        if not isinstance(status, str) or status not in USABLE | SKIPPED | ERRORS:
            issue['invalid_prediction'] += 1
            continue
        if status in SKIPPED | ERRORS:
            issue[status] += 1
            continue
        scene, confidence, abstain = row.get('scene'), row.get('confidence'), row.get('abstain')
        try:
            actual_fields = fields(row)
        except ValueError:
            issue['invalid_prediction'] += 1
            continue
        if not isinstance(scene, str) or scene not in SCENES or not valid_number(confidence, 0, 1) or type(abstain) is not bool:
            issue['invalid_prediction'] += 1
            continue
        if abstain != (status != 'model_advice') or (scene == 'unknown' and not abstain):
            issue['invalid_prediction'] += 1
            continue
        correct = scene == label['scene']
        counts['usable'] += 1
        counts['raw_scene_correct'] += correct
        counts['abstained'] += abstain
        counts['served'] += not abstain
        counts['served_scene_correct'] += correct and not abstain
        if valid_number(row.get('latency_ms'), 0, 600000):
            latency.append(row['latency_ms'])
        for name, expected in expected_fields.items():
            if actual_fields[name]:
                field_stats[name]['observed'] += 1
                field_stats[name]['exact'] += actual_fields[name] == values(expected)
        calibration.append((confidence, bool(correct)))
        bin_id = min(int(confidence * 5), 4)
        bucket = bins.setdefault(bin_id, {'samples': 0, 'correct': 0, 'confidence_sum': 0.0})
        bucket['samples'] += 1
        bucket['correct'] += correct
        bucket['confidence_sum'] += confidence

    latency.sort()
    size = len(labels)
    threshold_data = []
    for threshold in THRESHOLDS:
        # Diagnostic counterfactual filters only raw scene confidence; does not override v0 safety gates.
        chosen = [ok for confidence, ok in calibration if confidence >= threshold]
        threshold_data.append({'threshold': threshold, 'samples': len(chosen),
                               'coverage': rate(len(chosen), size),
                               'scene_accuracy': rate(sum(chosen), len(chosen))})
    calibration_bins = []
    for bid, bucket in sorted(bins.items()):
        n = bucket['samples']
        calibration_bins.append({'lower': bid / 5, 'upper': (bid + 1) / 5, 'samples': n,
                                 'mean_confidence': round(bucket['confidence_sum'] / n, 6),
                                 'scene_accuracy': rate(bucket['correct'], n)})
    return {
        'schema_version': 1, 'evaluation_id': manifest['evaluation_id'], 'split': split,
        'synthetic': manifest['synthetic'], 'expected_mode': expected_mode, 'labeled_frames': size,
        'usable': counts['usable'], 'missing_or_unusable': size - counts['usable'],
        'abstained': counts['abstained'], 'abstention_rate_among_usable': rate(counts['abstained'], counts['usable']),
        'served': counts['served'], 'coverage': rate(counts['served'], size),
        'raw_scene_accuracy_among_usable': rate(counts['raw_scene_correct'], counts['usable']),
        'served_scene_accuracy': rate(counts['served_scene_correct'], counts['served']),
        'fields': {key: {'labeled': c['labeled'], 'observed': c['observed'], 'exact': c['exact'],
                         'exact_rate': rate(c['exact'], c['labeled'])}
                   for key, c in field_stats.items() if c['labeled']},
        'issues': dict(sorted(issue.items())), 'unkeyed_rows': unkeyed, 'out_of_split_rows': extras,
        'latency_ms': {'samples': len(latency), 'p50': nearest_rank(latency, .5), 'p95': nearest_rank(latency, .95)},
        'raw_scene_calibration_bins': calibration_bins, 'raw_scene_threshold_sweep': threshold_data,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description='Offline vision replay evaluation; no image or model communication')
    parser.add_argument('--labels', type=Path, required=True)
    parser.add_argument('--predictions', type=Path, required=True)
    parser.add_argument('--split', default='test')
    args = parser.parse_args(argv)
    try:
        labels_bytes = bounded_read(args.labels)
        prediction_bytes = bounded_read(args.predictions)
        report = evaluate(strict_json(labels_bytes), read_predictions(prediction_bytes), args.split)
        report['labels_sha256'] = hashlib.sha256(labels_bytes).hexdigest()
        report['predictions_sha256'] = hashlib.sha256(prediction_bytes).hexdigest()
        print(json.dumps(report, ensure_ascii=True, allow_nan=False, indent=2, sort_keys=True))
        return 0
    except (OSError, ValueError, OverflowError, RecursionError):
        print('Invalid replay inputs: check JSON/JSONL, labels, split/session isolation and file sizes.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
