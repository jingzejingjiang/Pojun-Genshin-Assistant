import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from pojun.__main__ import NoRedirect, InputError, Remote, parse_model, load_season

ROOT = Path(__file__).resolve().parents[1]
SEASON = ROOT / 'examples' / 'seasons' / 'demo.json'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jZn0AAAAASUVORK5CYII=')


def output(node='demo-battle', confidence=0.91):
    return {'choices': [{'message': {'content': json.dumps({
        'scene': 'node_selection', 'confidence': confidence,
        'observations': [{'field': 'act', 'value': '1'}],
        'recommendations': [{'text': 'Choose the battle', 'why': 'Synthetic evidence', 'node_id': node}],
        'abstain': False,
    })}}]}


class ModelTests(unittest.TestCase):
    def test_valid(self):
        season, digest = load_season(SEASON)
        self.assertEqual(len(digest), 64)
        self.assertEqual(parse_model(output(), season, 0.7)['status'], 'model_advice')

    def test_unknown_node_and_low_confidence_abstain(self):
        season, _ = load_season(SEASON)
        self.assertEqual(parse_model(output('invented'), season, 0.7)['status'], 'unverified_node')
        self.assertEqual(parse_model(output(confidence=0.3), season, 0.7)['recommendations'], [])
        self.assertEqual(parse_model(output(confidence=float('nan')), season, 0.7)['status'], 'invalid_model_response')
        self.assertEqual(parse_model(output(confidence=True), season, 0.7)['status'], 'invalid_model_response')

    def test_duplicate_or_unknown_model_fields_rejected(self):
        season, _ = load_season(SEASON)
        response = output()
        message = response['choices'][0]['message']
        message['content'] = message['content'].replace('{"scene":', '{"scene":"unknown","scene":', 1)
        self.assertEqual(parse_model(response, season, 0.7)['status'], 'invalid_model_response')
        message['content'] = '{"unexpected":true,' + output()['choices'][0]['message']['content'][1:]
        self.assertEqual(parse_model(response, season, 0.7)['status'], 'invalid_model_response')

    def test_config_enforces_revision(self):
        season, _ = load_season(SEASON)
        season['schema_version'] = 7
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'season.json'
            path.write_text(json.dumps(season))
            with self.assertRaises(InputError):
                load_season(path)

    def test_http_remote_refused(self):
        options = {'THEATER_MODEL_BASE_URL': 'http://example.com/v1', 'THEATER_MODEL': 'demo'}
        with patch.dict(os.environ, options), self.assertRaises(InputError):
            Remote(1)
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, '', {}, 'https://example.com'))


class CLITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.frame = self.directory / 'a.png'
        self.frame.write_bytes(PNG)

    def run_cli(self, *args, env=None):
        mod_args = ['analyze', '--season', str(SEASON), *map(str, args)]
        runner = f"import sys, runpy; sys.path.insert(0, {str(ROOT)!r}); sys.argv=['pojun', *{mod_args!r}]; runpy.run_module('pojun', run_name='__main__')"
        return subprocess.run([sys.executable, '-c', runner],
                              cwd=ROOT, text=True, capture_output=True, timeout=8, env=env)

    def test_consent_required(self):
        process = self.run_cli(self.frame)
        self.assertEqual(process.returncode, 2)
        self.assertFalse(process.stdout)

    def test_default_mock_replay_never_suggests(self):
        (self.directory / 'b.png').write_bytes(PNG)
        process = self.run_cli('--mock', self.directory)
        self.assertEqual(process.returncode, 0, process.stderr)
        first, second = map(json.loads, process.stdout.splitlines())
        self.assertTrue(first['abstain'])
        self.assertEqual(first['mode'], 'mock')
        self.assertNotIn('latency_ms', first)
        self.assertEqual(first['sha256'], second['sha256'])
        self.assertEqual(second['status'], 'duplicate_frame')

    def test_invalid_file_is_rejected(self):
        self.frame.write_bytes(b'not an image')
        process = self.run_cli('--mock', self.frame)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(json.loads(process.stdout)['status'], 'invalid_image')

    def serve(self, redirect=False, response=None):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                requests.append((self.path, self.headers.get('Authorization'),
                                 json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                if redirect:
                    self.send_response(307)
                    self.send_header('Location', '/not-accepted')
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(output() if response is None else response).encode())

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = {**os.environ, 'THEATER_MODEL_BASE_URL': f'http://127.0.0.1:{server.server_port}/v1',
               'THEATER_MODEL': 'test-vision', 'THEATER_MODEL_API_KEY': 'mock-secret'}
        return requests, env

    def test_external_vision_is_called_from_the_real_cli(self):
        requests, env = self.serve()
        (self.directory / 'b.png').write_bytes(PNG)
        process = self.run_cli('--allow-image-upload', self.directory, env=env)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0][:2], ('/v1/chat/completions', 'Bearer mock-secret'))
        text = requests[0][2]['messages'][1]['content']
        self.assertEqual(text[1]['image_url']['url'], 'data:image/png;base64,' + base64.b64encode(PNG).decode())
        first, second = map(json.loads, process.stdout.splitlines())
        self.assertEqual(first['recommendations'][0]['node_id'], 'demo-battle')
        self.assertGreaterEqual(first['latency_ms'], 0.0)
        self.assertNotIn('latency_ms', second)
        self.assertEqual(second['status'], 'duplicate_frame')
        self.assertNotIn('mock-secret', process.stdout + process.stderr)

    def test_external_vision_to_stage_match_pipeline(self):
        response = output()
        value = json.loads(response['choices'][0]['message']['content'])
        value.update(scene='combat', observations=[
            {'field': 'act', 'value': '1'},
            {'field': 'objective', 'value': '守护纸灯'},
            {'field': 'enemies', 'value': '纸偶巡卫'},
            {'field': 'arena', 'value': '水镜回廊'},
        ], recommendations=[{'text': 'Synthetic advice', 'why': 'Synthetic evidence', 'node_id': None}])
        response['choices'][0]['message']['content'] = json.dumps(value)
        calls, env = self.serve(response=response)
        season, _ = load_season(SEASON)
        season.update(season_id='synthetic-demo', revision='1')
        config = self.directory / 'season.json'
        config.write_text(json.dumps(season))
        observed = self.run_cli('--season', config, '--allow-image-upload', self.frame, env=env)
        self.assertEqual(observed.returncode, 0, observed.stderr)
        self.assertEqual(len(calls), 1)
        frame_output = self.directory / 'observed.jsonl'
        frame_output.write_text(observed.stdout)
        m_args = ['--catalog', str(ROOT / 'examples/seasons/fixture-stage-matcher.json'), '--input', str(frame_output)]
        m_runner = f"import sys, runpy; sys.path.insert(0, {str(ROOT)!r}); sys.argv=['pojun.stage_match', *{m_args!r}]; runpy.run_module('pojun.stage_match', run_name='__main__')"
        match = subprocess.run([sys.executable, '-c', m_runner], cwd=ROOT, capture_output=True, text=True, timeout=8)
        self.assertEqual(match.returncode, 0, match.stderr)
        self.assertEqual(json.loads(match.stdout)['reference'], 'fixture-a')

    def test_max_requests_budget_counts_attempts(self):
        requests, env = self.serve(redirect=True)
        (self.directory / 'b.png').write_bytes(PNG)
        process = self.run_cli('--allow-image-upload', '--max-requests', 1, self.directory, env=env)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(len(requests), 1)
        rows = list(map(json.loads, process.stdout.splitlines()))
        self.assertEqual([x['status'] for x in rows], ['model_unavailable', 'request_budget_reached'])
        self.assertEqual(requests[0][2]['max_tokens'], 768)

    def test_http_redirect_does_not_send_image_twice(self):
        requests, env = self.serve(redirect=True)
        process = self.run_cli('--allow-image-upload', self.frame, env=env)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(len(requests), 1)
        self.assertEqual(json.loads(process.stdout)['status'], 'model_unavailable')


if __name__ == '__main__':
    unittest.main()
