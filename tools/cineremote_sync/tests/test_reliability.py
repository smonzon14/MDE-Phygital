import csv
import json
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen, Request
from http.server import ThreadingHTTPServer
from pathlib import Path

import session_server
from session_server import Capture, SimulatedHRSource, make_handler

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder


class TestReliability(unittest.TestCase):
    def _wait(self, cap, seconds=3):
        until = time.monotonic() + seconds
        while cap.latest is None and time.monotonic() < until:
            time.sleep(0.03)
        self.assertIsNotNone(cap.latest)

    def test_pressure_can_stop_if_serial_connection_fails(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True)
            cap.run_serial()
            try:
                self._wait(cap)
                ok, _ = cap.start()
                self.assertTrue(ok)
                with cap.lock:
                    cap.serial_error = 'fake unplug'
                status = cap.status()
                self.assertTrue(status['active'])
                self.assertFalse(status['pressure_live'])
                ok, folder = cap.stop()
                self.assertTrue(ok)
                m = json.loads((Path(folder) / 'take.json').read_text())
                self.assertIsNotNone(m['stopped_at'])
            finally:
                cap.close()

    def test_take_start_and_stop_flash_the_board_led(self):
        class FakePort:
            def __init__(self):
                self.lines = []

            def write(self, data):
                self.lines.append(data)

        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True)
            cap.run_serial()
            try:
                self._wait(cap)
                port = FakePort()
                with cap.lock:
                    cap._serial = port
                self.assertTrue(cap.start()[0])
                self.assertTrue(cap.stop()[0])
                self.assertEqual([x for x in port.lines if not x.startswith(b'K,')],   # (clock pings)
                                 [b'L,start\n', b'L,stop\n'])
                with cap.lock:
                    cap._serial = None
                self.assertFalse(cap.send_board('L,start'))   # no port: nothing sent, no error
            finally:
                cap.close()

    def test_refuses_without_live_pressure(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True)
            ok, msg = cap.start()
            self.assertFalse(ok)
            self.assertIn('No pressure frames', msg)
            self.assertFalse(any(Path(td).iterdir()))

    def test_http_start_mark_stop(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True, hr_name='WHOOP TEST')
            cap.run_serial()
            self._wait(cap)
            srv = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(cap))
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            base = f'http://127.0.0.1:{srv.server_address[1]}'

            def call(name, body=None):
                data = json.dumps(body or {}).encode()
                req = Request(base + '/api/' + name, data=data, headers={'Content-Type': 'application/json'},
                              method='POST')
                try:
                    with urlopen(req, timeout=3) as f:
                        return f.status, json.load(f)
                except HTTPError as e:
                    with e:
                        return e.code, json.loads(e.read())
            try:
                with urlopen(base + '/api/latest') as r:
                    status = json.load(r)
                self.assertTrue(status['pressure_live'])
                self.assertEqual(status['matrix_shape'], [18, 64])
                self.assertEqual(len(status['latest_frame']['values']), 18 * 64)
                for key in ('hr_enabled', 'hr_live', 'hr_bpm', 'hr_age_ms', 'hr_name', 'hr_battery_pct', 'hr_state'):
                    self.assertIn(key, status)
                # The HR strap isn't up yet: the take starts anyway, with a warning.
                code, start = call('start', {'source': 'CineRemote one-button'})
                self.assertEqual(code, 200)
                self.assertTrue(start['ok'])
                self.assertIn('WARNING', start['message'])
                self.assertTrue(start['warnings'])
                self.assertEqual(start['take_id'], Path(start['folder']).name)
                code, again = call('start', {'source': 'CineRemote one-button'})
                self.assertEqual((code, again['ok']), (409, False))
                cap.run_hr(SimulatedHRSource(cap, 'WHOOP TEST', period_s=0.02, connect_delay_s=0))
                code, mark = call('mark', {'label': 'mat_press', 'source': 'test'})
                self.assertTrue(mark['ok'])
                time.sleep(0.3)
                with urlopen(base + '/api/status') as r:
                    status = json.load(r)
                self.assertTrue(status['hr_live'])
                self.assertGreater(status['hr_count'], 0)
                code, end = call('stop', {'source': 'CineRemote one-button'})
                self.assertEqual(code, 200)
                self.assertTrue(end['ok'])
                folder = Path(end['message'])
                self.assertTrue((folder / 'take.json').exists())
                with open(folder / 'events.csv', newline='') as f:
                    events = list(csv.DictReader(f))
                self.assertEqual(events[0]['source'], 'CineRemote one-button')
                self.assertIn(('marker', 'test', 'mat_press'), [(e['event'], e['source'], e['label']) for e in events])
                self.assertIn('hr_connected', [e['event'] for e in events])
                code, end = call('stop')
                self.assertEqual((code, end['ok']), (409, False))
            finally:
                srv.shutdown()
                srv.server_close()
                cap.close()


if __name__ == '__main__':
    unittest.main()
