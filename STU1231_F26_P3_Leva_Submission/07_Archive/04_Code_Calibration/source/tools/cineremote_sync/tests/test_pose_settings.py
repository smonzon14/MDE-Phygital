"""Pose settings (pose_settings.py) and their endpoints: cleaning, saving, live apply, Reprocess all."""
import json
import re
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pose_settings
import session_server
from session_server import Capture, Orchestrator, make_handler

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder


class TestDashboardMarkup(unittest.TestCase):
    def test_elements_the_script_wires_up_come_before_it(self):
        """The page's inline script runs as it is parsed: every $('id') it uses must already be in the markup
        (a dialog placed after the script once left the whole page dead)."""
        page = (Path(session_server.__file__).parent / 'dashboard.html').read_text(encoding='utf-8')
        start = page.index('<script>\n')
        script = page[start:page.index('</script>', start)]
        before = set(re.findall(r'\bid="([^"]+)"', page[:start]))
        used = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", script))
        self.assertIn('psSave', used)
        self.assertEqual(sorted(used - before), [])


class TestSettings(unittest.TestCase):
    def test_clean_clamps_and_defaults(self):
        s = pose_settings.clean({'detection_conf': 5, 'visibility_min': 'x', 'offline_model': 'lite',
                                 'single_view': 'false', 'live_fps': 7.6, 'unknown': 1})
        self.assertEqual(s['detection_conf'], 0.9)                 # clamped
        self.assertEqual(s['visibility_min'], pose_settings.DEFAULTS['visibility_min'])
        self.assertEqual(s['offline_model'], pose_settings.DEFAULTS['offline_model'])   # only full / heavy
        self.assertIs(s['single_view'], False)
        self.assertEqual(s['live_fps'], 8)
        self.assertNotIn('unknown', s)

    def test_save_load_and_smoothing(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(pose_settings.load(td), pose_settings.DEFAULTS)          # no file yet
            pose_settings.save(td, {'smoothing': 'custom', 'smooth_min_cutoff': 0.8, 'smooth_beta': 0.2})
            s = pose_settings.load(td)
            self.assertEqual(pose_settings.smoothing_params(s), (0.8, 0.2))
            self.assertIsNone(pose_settings.smoothing_params({'smoothing': 'off'}))
            self.assertEqual(json.loads((Path(td) / 'pose_settings.json').read_text())['version'], 1)
            (Path(td) / 'pose_settings.json').write_text('{broken')
            self.assertEqual(pose_settings.load(td), pose_settings.DEFAULTS)
        keys = [i['key'] for i in pose_settings.schema()]
        self.assertEqual(keys, list(pose_settings.SCHEMA))


class FakeLive:
    name, prefixes = 'live', ('/api/live_pose',)

    def __init__(self):
        self.applied = []

    def apply_settings(self, s):
        self.applied.append(s)

    def status(self):
        return None

    def close(self):
        pass


class FakePoses:
    available, error = True, None

    def __init__(self):
        self.calls = 0
        self.jobs = {}

    def reprocess_all(self):
        self.calls += 1
        return 3

    def summary_counts(self):
        return []


class TestEndpoints(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        cap = Capture(Path(self.td.name) / 'sessions', demo=True)
        self.orch = Orchestrator(cap, None, poses=FakePoses())
        self.orch.calibration = Path(self.td.name) / 'calibration'
        self.live = FakeLive()
        self.orch.extensions.append(self.live)
        handler = make_handler(cap, self.orch)
        handler.log_message = lambda *a: None
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.srv.server_address[1]}'

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.td.cleanup()

    def post(self, path, body):
        req = Request(self.base + path, data=json.dumps(body).encode(), method='POST',
                      headers={'Content-Type': 'application/json'})
        try:
            with urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_get_save_reset_and_reprocess_all(self):
        with urlopen(self.base + '/api/pose_settings', timeout=5) as r:
            j = json.load(r)
        self.assertEqual(j['settings'], pose_settings.DEFAULTS)
        self.assertFalse(j['saved'])
        self.assertTrue(any(i['key'] == 'single_view' for i in j['schema']))
        code, r = self.post('/api/pose_settings', {'settings': {'visibility_min': 0.3, 'live_fps': 6}})
        self.assertEqual(code, 200, r)
        self.assertEqual(r['settings']['visibility_min'], 0.3)
        self.assertEqual(self.live.applied[-1]['live_fps'], 6)                     # live gets it at once
        self.assertEqual(pose_settings.load(self.orch.calibration)['visibility_min'], 0.3)
        code, r = self.post('/api/pose_settings', {'visibility_min': 0.3})
        self.assertEqual(code, 400)
        code, r = self.post('/api/pose_settings/reset', {})
        self.assertEqual(r['settings'], pose_settings.DEFAULTS)
        code, r = self.post('/api/pose/reprocess_all', {})
        self.assertEqual((code, r['queued']), (200, 3))
        code, r = self.post('/api/pose_settings', {'settings': {}}, )
        self.assertEqual(code, 200)
        code, _ = self.post('/api/pose_settings', {'settings': {'x': 1}})
        self.assertEqual(code, 200)
        req = Request(self.base + '/api/pose_settings', data=b'{"settings": {}}', method='POST',
                      headers={'Content-Type': 'application/json', 'Origin': 'https://example.com'})
        with self.assertRaises(HTTPError) as cm:
            urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 403)
        cm.exception.close()


if __name__ == '__main__':
    unittest.main()
