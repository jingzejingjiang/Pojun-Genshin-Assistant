import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from pojun.stage_match import match_stage

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'examples' / 'seasons' / 'fixture-stage-matcher.json'


class StageMatchTests(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads(FIXTURE.read_text(encoding='utf-8'))
        self.observation = {
            'season_id': 'synthetic-demo', 'season_revision': '1',
            'act': '１', 'scene': 'combat', 'confidence': 0.88,
            'features': {'enemies': ['纸偶巡卫'], 'objective': '守护纸灯'},
        }

    def test_tie_then_resolve_with_visible_arena(self):
        tied = match_stage(self.catalog, self.observation)
        self.assertEqual(tied['reason'], 'tied_candidates')
        self.assertIsNone(tied['reference'])
        self.observation['features']['arena'] = '水镜回廊'
        matched = match_stage(self.catalog, self.observation)
        self.assertEqual(matched['reference'], 'fixture-a')
        self.assertEqual(matched['candidates'][0]['score'], 3)
        self.assertEqual(matched['candidates'][0]['missing'], ['text'])
        self.assertNotIn('fixture-c', [x['reference'] for x in matched['candidates']])

    def test_contradictory_cross_stage_values_abstain(self):
        self.observation['features'].update(arena='水镜回廊', text='演练：松木回声')
        result = match_stage(self.catalog, self.observation)
        self.assertEqual(result['reason'], 'conflicting_evidence')
        self.assertEqual({c['reference']: c['conflicting'] for c in result['candidates']},
                         {'fixture-a': ['text'], 'fixture-b': ['arena']})

    def test_does_not_treat_substrings_or_repeat_counts_as_evidence(self):
        self.observation['features'] = {'enemies': ['纸偶'] * 5, 'objective': '守护纸灯'}
        result = match_stage(self.catalog, self.observation)
        self.assertIsNone(result['reference'])
        self.assertEqual(result['candidates'][0]['score'], 1)

    def test_stale_rules_and_mixed_act_block(self):
        result = match_stage(self.catalog, {**self.observation, 'season_revision': 'stale'})
        self.assertEqual(result['reason'], 'season_revision_mismatch')
        self.observation['observations'] = [{'field': '幕次', 'value': '2'}]
        result = match_stage(self.catalog, self.observation)
        self.assertEqual(result['reason'], 'act_missing_or_conflicting')
        result = match_stage(self.catalog, {**self.observation, 'mode': 'mock'})
        self.assertEqual(result['reason'], 'observation_not_reliable')

    def test_cli_accepts_v0_jsonl_observations(self):
        del self.observation['features'], self.observation['act']
        self.observation['observations'] = [
            {'field': '幕次', 'value': '１'}, {'field': '敌人', 'value': '纸偶巡卫'},
            {'field': '挑战目标', 'value': '守护纸灯'}, {'field': '场地', 'value': '水镜回廊'},
        ]
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / 'input.jsonl'
            row = json.dumps(self.observation, ensure_ascii=False)
            data.write_text(row + '\n' + row + '\n', encoding='utf-8')
            sm_args = ['--catalog', str(FIXTURE), '--input', str(data)]
            sm_runner = f"import sys, runpy; sys.path.insert(0, {str(ROOT)!r}); sys.argv=['pojun.stage_match', *{sm_args!r}]; runpy.run_module('pojun.stage_match', run_name='__main__')"
            process = subprocess.run([sys.executable, '-c', sm_runner], cwd=ROOT,
                                     capture_output=True, text=True, timeout=7)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertEqual([json.loads(x)['reference'] for x in process.stdout.splitlines()],
                             ['fixture-a', 'fixture-a'])


if __name__ == '__main__':
    unittest.main()
