from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from pojun.evaluate import evaluate, read_predictions, strict_json

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'examples' / 'evaluation'
LABELS = FIXTURES / 'labels.json'
PREDICTIONS = FIXTURES / 'predictions.mock.jsonl'


class EvaluateTests(unittest.TestCase):
    def setUp(self):
        self.labels = json.loads(LABELS.read_text(encoding='utf-8'))
        self.rows = read_predictions(PREDICTIONS.read_bytes())

    def test_metrics_distinguish_abstention_and_missing(self):
        report = evaluate(self.labels, self.rows)
        self.assertEqual(report['labeled_frames'], 3)
        self.assertEqual((report['usable'], report['abstained'], report['served']), (2, 1, 1))
        self.assertEqual(report['issues'], {'missing_prediction': 1})
        self.assertEqual(report['coverage'], .333333)
        self.assertEqual(report['served_scene_accuracy'], 1.0)
        self.assertEqual(report['raw_scene_accuracy_among_usable'], .5)
        self.assertEqual(report['fields']['act']['exact'], 1)
        self.assertEqual(report['latency_ms'], {'samples': 0, 'p50': None, 'p95': None})

    def test_manifest_split_leak_and_reused_hash_refused(self):
        self.labels['labels'][1]['session_id'] = self.labels['labels'][0]['session_id']
        self.labels['labels'][1]['split'] = 'development'
        with self.assertRaisesRegex(ValueError, 'span multiple splits'):
            evaluate(self.labels, self.rows)
        label = deepcopy(self.labels['labels'][1])
        self.labels['labels'].append(label)
        self.labels['labels'][1]['split'] = 'test'
        with self.assertRaisesRegex(ValueError, 'appear twice'):
            evaluate(self.labels, self.rows)

    def test_duplicates_mismatch_mode_and_timing_evidence(self):
        self.rows[0]['latency_ms'] = 123.45
        self.rows[1]['latency_ms'] = 456.78
        skip = {**self.rows[0], 'status': 'duplicate_frame'}
        report = evaluate(self.labels, [skip, *self.rows])
        self.assertEqual(report['latency_ms'], {'samples': 2, 'p50': 123.45, 'p95': 456.78})
        report = evaluate(self.labels, [self.rows[0], *self.rows])
        self.assertEqual(report['issues']['ambiguous_prediction'], 1)
        self.rows[0]['mode'] = 'vision'
        self.rows[1]['season_revision'] = 'stale'
        report = evaluate(self.labels, self.rows)
        self.assertIsNone(report['served_scene_accuracy'])
        self.assertEqual(report['issues'], {'missing_prediction': 1, 'season_pin_mismatch': 1, 'unexpected_mode': 1})

    def test_version_content_hash_pin_prevents_mixed_rules(self):
        self.labels['labels'][0]['season_sha256'] = 'f' * 64
        self.rows[0]['season_sha256'] = 'e' * 64
        self.assertEqual(evaluate(self.labels, self.rows)['issues']['season_pin_mismatch'], 1)

    def test_strict_json_disallows_duplicate_properties(self):
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            strict_json('{"frame":1,"frame":2}')

    def test_cli_outputs_repeatable_report_with_provenance(self):
        ev_args = ['--labels', str(LABELS), '--predictions', str(PREDICTIONS), '--split', 'test']
        ev_runner = f"import sys, runpy; sys.path.insert(0, {str(ROOT)!r}); sys.argv=['pojun.evaluate', *{ev_args!r}]; runpy.run_module('pojun.evaluate', run_name='__main__')"
        command = [sys.executable, '-c', ev_runner]
        first = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=8, check=True)
        second = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=8, check=True)
        self.assertEqual(first.stdout, second.stdout)
        report = json.loads(first.stdout)
        self.assertTrue(report['synthetic'])
        self.assertEqual(len(report['predictions_sha256']), 64)


if __name__ == '__main__':
    unittest.main()
