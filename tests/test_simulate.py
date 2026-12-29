import json
from pathlib import Path
import subprocess
import sys
import unittest

from pojun.simulate import generate

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'examples/seasons/fixture-simulator.json'


class SimulatorTests(unittest.TestCase):
    def call(self, seed):
        s_args = ['--fixture', str(FIXTURE), '--seed', str(seed)]
        s_runner = f"import sys, runpy; sys.path.insert(0, {str(ROOT)!r}); sys.argv=['pojun.simulate', *{s_args!r}]; runpy.run_module('pojun.simulate', run_name='__main__')"
        return subprocess.run([sys.executable, '-c', s_runner], cwd=ROOT, capture_output=True, text=True)

    def test_module_cli_deterministic_and_respects_template_constraints(self):
        first, repeat = self.call(42), self.call(42)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, repeat.stdout)
        result = json.loads(first.stdout)
        self.assertIs(result['simulation_only'], True)
        self.assertEqual(result['acts'][0]['template'], 'practice-intro')
        self.assertEqual(result['acts'][2]['template'], 'practice-final')
        self.assertEqual(result['acts'][1]['eligible'], ['practice-guard', 'practice-wave'])
        self.assertIn(result['acts'][1]['template'], result['acts'][1]['eligible'])

    def test_choices_vary_without_violating_pins(self):
        fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
        self.assertEqual({generate(fixture, seed)['acts'][1]['template'] for seed in range(32)}, {'practice-guard', 'practice-wave'})
        fixture['slots'][0]['pinned'] = 'practice-final'
        with self.assertRaisesRegex(ValueError, 'no eligible'):
            generate(fixture, 42)

    def test_invalid_seed_fails_cli(self):
        result = self.call(-1)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(result.stdout)
