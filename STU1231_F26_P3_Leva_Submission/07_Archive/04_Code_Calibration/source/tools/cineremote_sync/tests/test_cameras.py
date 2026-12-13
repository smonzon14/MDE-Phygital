"""Record all / Stop all with simulated phones (cameras.FakeCameraSession): no network, no hardware.

Covers fail-closed starts, the order of operations, take.json's camera slots, events.csv, slot
config, a missing CineRemote clone, clean shutdown, the HTTP endpoints and preview stream, and the
CineRemote session subclass (extra data channels, debug logging).
"""
import csv
import http.client
import json
import logging
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import cameras
import session_server
from cameras import CameraManager, FakeCameraSession, MemoryPasswords, SlotConfig
from session_server import Capture, Orchestrator, make_handler

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder
logging.getLogger('mde.cameras').setLevel(logging.CRITICAL)
HERE = Path(__file__).resolve().parent.parent

try:
    import av  # noqa: F401
    import numpy  # noqa: F401
    HAVE_AV = True
except ImportError:
    HAVE_AV = False


def wait_for(pred, timeout=4.0, step=0.02):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if pred():
            return True
        time.sleep(step)
    return pred()


def cam(rig, key):
    return next((c for c in rig.cams.snapshot()['list'] if c['key'] == key), None)


def events(folder):
    with open(Path(folder) / 'events.csv', newline='') as f:
        return list(csv.DictReader(f))


class Rig:
    """Capture (demo mat) + CameraManager with fake phones demo-a (camA) and demo-b (camB)."""

    def __init__(self, td, kw=None, mat=True, frames=False, config_path=None, stop_delay=0.25):
        self.kw = kw or {}
        self.sessions = {}
        self.cap = Capture(td, demo=True)
        if mat:
            self.cap.run_serial()
            assert wait_for(lambda: self.cap.status()['pressure_live'], 3)

        def factory(h, password):
            opts = dict(connect_delay=0.01, start_latency=0.15, stop_latency=0.1, frames=frames)
            opts.update(self.kw.get(h.key, {}))
            s = FakeCameraSession(h.host, h.port, password, name=h.name, **opts)
            self.sessions.setdefault(h.key, []).append(s)
            return s

        profiles = [('demo-a', 'Phone A', {}), ('demo-b', 'Phone B', {})]
        self.cams = CameraManager(demo=True, passwords=MemoryPasswords(), session_factory=factory,
                                  config_path=config_path, demo_profiles_=profiles)
        self.orch = Orchestrator(self.cap, self.cams, stop_delay_s=stop_delay)
        self.cams.start()

    def s(self, key):
        return self.sessions[key][-1]

    def wait_ready(self, *slots):
        return wait_for(lambda: all(self.cams.readiness()[s][0] for s in slots))

    def close(self):
        self.orch.shutdown()


class TestRecordAll(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.rig.close()
        self.td.cleanup()

    def test_order_of_operations_and_take_json(self):
        self.rig = rig = Rig(self.td.name)
        self.assertTrue(rig.wait_ready('camA', 'camB'))
        code, reply = rig.orch.record_all('dashboard')
        self.assertEqual(code, 200, reply)
        self.assertEqual(reply['warnings'], [])
        folder = Path(reply['folder'])
        take_id = reply['take_id']
        a, b = rig.s('demo-a'), rig.s('demo-b')
        # slate (scene = take id) before start, on both phones
        for s in (a, b):
            names = [c[0] for c in s.calls]
            self.assertLess(names.index('set_slate'), names.index('start_recording'))
            self.assertEqual(next(c[2] for c in s.calls if c[0] == 'set_slate'), take_id)
            self.assertEqual(s.props['slate'].scene, take_id)
        # both starts went out before either was answered (concurrent)
        sent = [next(t for n, t, _ in s.calls if n == 'start_recording') for s in (a, b)]
        self.assertLess(abs(sent[0] - sent[1]), 100_000_000)
        self.assertLess(max(sent), min(sent) + 150_000_000)
        ev = events(folder)
        kinds = [e['event'] for e in ev]
        self.assertEqual(kinds[0], 'start')
        self.assertLess(max(i for i, k in enumerate(kinds) if k == 'camera_slate'),
                        min(i for i, k in enumerate(kinds) if k == 'camera_start'))
        starts = {e['source']: e['label'] for e in ev if e['event'] == 'camera_start'}
        self.assertEqual(set(starts), {'camA', 'camB'})
        self.assertTrue(all(v.startswith('START_RECORDING_STATUS_OKAY') and v.endswith(' ms') for v in starts.values()))
        self.assertEqual({e['source'] for e in ev if e['event'] == 'camera_recording'}, {'camA', 'camB'})
        m = json.loads((folder / 'take.json').read_text())
        cam = m['cameras']
        self.assertEqual(cam['control'], 'session_server.py')
        for slot, name in (('camA', 'Phone A'), ('camB', 'Phone B')):
            c = cam[slot]
            self.assertEqual(c['file'], f'{take_id}_{slot}.mov')
            self.assertEqual(c['device']['name'], name)
            self.assertEqual(c['status'], 'recording')
            self.assertEqual(c['start']['status'], 'START_RECORDING_STATUS_OKAY')
            self.assertTrue(c['start']['confirmed'])
            self.assertGreater(c['start']['latency_ms'], 100)
            self.assertGreaterEqual(c['start']['sent_t_ns'], 0)
            self.assertEqual(c['slate']['status'], 'WRITE_PROPERTY_STATUS_OK')
            self.assertEqual(c['recording_format']['label'], '4K 16:9')
            self.assertEqual(c['frame_rate']['fps'], 30.0)
            self.assertIn('system_timecode', c['phone_start'])
            self.assertLess(abs(c['phone_start']['minus_start_command_s']), 2)

        time.sleep(0.3)
        code, reply = rig.orch.stop_all('dashboard')
        self.assertEqual(code, 200, reply)
        ev = events(folder)
        stop_t = next(int(e['t_ns']) for e in ev if e['event'] == 'stop')
        stop_sent = [next(t for n, t, _ in s.calls if n == 'stop_recording') for s in (a, b)]
        anchor = json.loads((folder / 'take.json').read_text())['clock']['anchor_monotonic_ns']
        # phones first, the take about stop_delay later
        self.assertGreaterEqual(stop_t, max(stop_sent) - anchor + 0.2e9)
        self.assertIn('camera_stop', [e['event'] for e in ev])
        m = json.loads((folder / 'take.json').read_text())
        for slot in ('camA', 'camB'):
            c = m['cameras'][slot]
            self.assertEqual(c['status'], 'recorded')
            self.assertEqual(c['stop']['status'], 'STOP_RECORDING_STATUS_OKAY')
            self.assertGreater(c['recorded_duration_s'], 0.3)
            self.assertEqual(c['slate_scene_at_stop'], take_id)
        self.assertIsNotNone(m['stopped_at'])
        self.assertFalse(rig.cams.recording_slots())

    def test_refuses_when_a_phone_is_not_connected(self):
        self.rig = rig = Rig(self.td.name, kw={'demo-b': {'expected_password': 'other'}})
        self.assertTrue(rig.wait_ready('camA'))
        self.assertTrue(wait_for(lambda: (cam(rig, 'demo-b') or {}).get('state') == 'needs_password'))
        code, reply = rig.orch.record_all('dashboard')
        self.assertEqual(code, 409)
        self.assertIn('camB', reply['message'])
        self.assertTrue(reply['reasons'])
        self.assertFalse(any(Path(self.td.name).iterdir()), 'no take folder may be created')
        self.assertNotIn('start_recording', [c[0] for c in rig.s('demo-a').calls])
        self.assertFalse(rig.cap.active)

    def test_refuses_when_the_mat_is_offline(self):
        self.rig = rig = Rig(self.td.name, mat=False)
        self.assertTrue(rig.wait_ready('camA', 'camB'))
        code, reply = rig.orch.record_all('dashboard')
        self.assertEqual(code, 409)
        self.assertIn('Mat offline', reply['message'])
        for key in ('demo-a', 'demo-b'):
            self.assertNotIn('start_recording', [c[0] for c in rig.s(key).calls])

    def test_unassigned_slot_blocks_and_disabled_slot_allows(self):
        self.rig = rig = Rig(self.td.name)
        self.assertTrue(rig.wait_ready('camA', 'camB'))
        self.assertTrue(rig.cams.assign('camB', None)[0])
        code, reply = rig.orch.record_all('dashboard')
        self.assertEqual(code, 409)
        self.assertIn('camB: no phone assigned', reply['message'])
        rig.cams.set_enabled('camB', False)
        code, reply = rig.orch.record_all('dashboard')
        self.assertEqual(code, 200, reply)
        m = json.loads((Path(reply['folder']) / 'take.json').read_text())
        self.assertEqual(m['cameras']['camB']['status'], 'disabled')
        self.assertFalse(m['cameras']['camB']['enabled'])
        self.assertEqual(m['cameras']['camA']['status'], 'recording')
        self.assertNotIn('start_recording', [c[0] for c in rig.s('demo-b').calls])
        self.assertEqual(rig.orch.stop_all('dashboard')[0], 200)

    def test_mat_only_take_with_both_slots_disabled(self):
        self.rig = rig = Rig(self.td.name)
        for slot in ('camA', 'camB'):
            rig.cams.set_enabled(slot, False)
        code, reply = rig.orch.record_all('dashboard')
        self.assertEqual(code, 200, reply)
        self.assertIn('mat only', reply['message'])
        code, reply = rig.orch.stop_all('dashboard')
        self.assertEqual(code, 200, reply)

    def test_failed_camera_start_warns_and_the_take_goes_on(self):
        self.rig = rig = Rig(self.td.name, kw={'demo-b': {'start_status': 'START_RECORDING_STATUS_FAILED'}})
        self.assertTrue(rig.wait_ready('camA', 'camB'))
        code, reply = rig.orch.record_all('dashboard')
        self.assertEqual(code, 200, reply)
        self.assertTrue(any('camB did not start recording' in w for w in reply['warnings']))
        self.assertTrue(rig.cap.active)
        folder = Path(reply['folder'])
        m = json.loads((folder / 'take.json').read_text())
        self.assertEqual(m['cameras']['camB']['status'], 'start_failed')
        self.assertTrue(any('camB' in w for w in m['warnings']))
        code, reply = rig.orch.stop_all('dashboard')
        self.assertEqual(code, 200)
        m = json.loads((folder / 'take.json').read_text())
        self.assertEqual(m['cameras']['camA']['status'], 'recorded')
        self.assertEqual(m['cameras']['camB']['status'], 'not_recorded')
        self.assertNotIn('recorded_duration_s', m['cameras']['camB'])

    def test_busy_and_double_start(self):
        self.rig = rig = Rig(self.td.name)
        self.assertTrue(rig.wait_ready('camA', 'camB'))
        self.assertEqual(rig.orch.record_all('dashboard')[0], 200)
        code, reply = rig.orch.record_all('dashboard')
        self.assertEqual(code, 409)
        self.assertIn('Already recording', reply['message'])
        self.assertEqual([c[0] for c in rig.s('demo-a').calls].count('start_recording'), 1)
        self.assertEqual(rig.orch.stop_all('dashboard')[0], 200)
        self.assertEqual(rig.orch.stop_all('dashboard')[0], 409)

    def test_shutdown_stops_the_take_then_closes_every_session_cleanly(self):
        self.rig = rig = Rig(self.td.name)
        self.assertTrue(rig.wait_ready('camA', 'camB'))
        code, reply = rig.orch.record_all('dashboard')
        self.assertEqual(code, 200)
        rig.orch.shutdown()
        for key in ('demo-a', 'demo-b'):
            s = rig.s(key)
            names = [c[0] for c in s.calls]
            self.assertIn('stop_recording', names)
            self.assertLess(names.index('stop_recording'), names.index('close'))
            self.assertTrue(s.closed_clean)
        m = json.loads((Path(reply['folder']) / 'take.json').read_text())
        self.assertEqual(m['stop_source'], 'server_exit')
        self.assertEqual(m['cameras']['camA']['status'], 'recorded')

    def test_reconnects_after_a_drop(self):
        self.rig = rig = Rig(self.td.name)
        self.assertTrue(rig.wait_ready('camA', 'camB'))
        first = rig.s('demo-a')
        first.drop()
        self.assertTrue(wait_for(lambda: len(rig.sessions['demo-a']) == 2, 5))
        self.assertTrue(rig.wait_ready('camA'))
        self.assertTrue(first._closing)


class TestCameraManager(unittest.TestCase):
    def test_slots_saved_without_passwords(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'cameras.local.json'
            rig = Rig(td, config_path=path, mat=False)
            try:
                self.assertTrue(rig.wait_ready('camA', 'camB'))
                self.assertTrue(rig.cams.assign('camA', 'demo-b')[0])   # moves B to camA, empties camB
                rig.cams.set_enabled('camB', False)
                ok, _, key = rig.cams.add_manual('192.0.2.7:2222')
                self.assertTrue(ok)
                self.assertEqual(key, 'manual-192.0.2.7:2222')
            finally:
                rig.close()
            text = path.read_text()
            self.assertNotIn('demo"', text.replace('"demo-', ''))   # the demo password never lands in the file
            cfg = SlotConfig(path)
            self.assertEqual(cfg.slots['camA']['name'], 'Phone B')
            self.assertIsNone(cfg.slots['camB']['key'])
            self.assertFalse(cfg.slots['camB']['enabled'])
            self.assertEqual(cfg.manual, [{'host': '192.0.2.7', 'port': 2222}])

    def test_wrong_stored_password_is_forgotten(self):
        with tempfile.TemporaryDirectory() as td:
            rig = Rig(td, kw={'demo-a': {'expected_password': 'right'}}, mat=False)
            try:
                self.assertTrue(wait_for(lambda: (cam(rig, 'demo-a') or {}).get('state') == 'needs_password'))
                c = cam(rig, 'demo-a')
                self.assertEqual(c['error'], 'wrong password')
                self.assertFalse(c['has_password'])
                self.assertIsNone(rig.cams.passwords.get('demo-a', 'Phone A'))
                ok, msg, needs = rig.cams.connect('demo-a')
                self.assertEqual((ok, needs), (False, True))
                ok, msg, needs = rig.cams.connect('demo-a', 'right', remember=True)
                self.assertTrue(ok)
                self.assertTrue(rig.wait_ready('camA'))
                self.assertEqual(rig.cams.passwords.get('demo-a'), 'right')
            finally:
                rig.close()

    def test_missing_cineremote_keeps_the_mat_working(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True)
            cap.run_serial()
            cams = CameraManager(cineremote_root=Path(td) / 'missing', passwords=MemoryPasswords(), discovery=False)
            orch = Orchestrator(cap, cams, stop_delay_s=0.1)
            cams.start()
            try:
                self.assertTrue(wait_for(lambda: not cams.loading and cap.status()['pressure_live']))
                snap = cams.snapshot()
                self.assertFalse(snap['available'])
                self.assertIn('CineRemote not found', snap['error'])
                st = orch.status()
                self.assertIn('cameras_unavailable', [w['code'] for w in st['warnings']])
                code, reply = orch.record_all('dashboard')
                self.assertEqual(code, 409)
                for slot in ('camA', 'camB'):
                    cams.set_enabled(slot, False)
                code, reply = orch.record_all('dashboard')
                self.assertEqual(code, 200, reply)
                self.assertEqual(orch.stop_all('dashboard')[0], 200)
            finally:
                orch.shutdown()

    def test_parse_host(self):
        self.assertEqual(cameras.parse_host('192.168.1.5'), ('192.168.1.5', 2222))
        self.assertEqual(cameras.parse_host(' 10.0.0.2:2300 '), ('10.0.0.2', 2300))
        for bad in ('', 'a b', '1.2.3.4:x', '1.2.3.4:70000'):
            with self.assertRaises(ValueError):
                cameras.parse_host(bad)

    def test_camera_key(self):
        self.assertEqual(cameras.camera_key('ABC-123 (2)._bmd-cam-control._tcp.local.'), 'abc-123')


class TestHTTP(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.rig = Rig(self.td.name, frames=HAVE_AV)
        handler = make_handler(self.rig.cap, self.rig.orch)
        handler.log_message = lambda *a: None
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]
        self.base = f'http://127.0.0.1:{self.port}'

    def tearDown(self):
        self.rig.orch.stopping.set()
        self.srv.shutdown()
        self.srv.server_close()
        self.rig.close()
        self.td.cleanup()

    def post(self, path, body=None, headers=None):
        req = Request(self.base + path, data=json.dumps(body or {}).encode(), method='POST',
                      headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            with urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def get(self, path):
        with urlopen(self.base + path, timeout=5) as r:
            return json.load(r)

    def test_dashboard_api(self):
        self.assertTrue(self.rig.wait_ready('camA', 'camB'))
        st = self.get('/api/latest')
        for key in ('cameras', 'warnings', 'ready', 'server', 'op', 'hr_seq', 'latest_frame', 'pressure_live'):
            self.assertIn(key, st)
        self.assertTrue(st['ready']['ok'], st['ready'])
        self.assertEqual(st['cameras']['slots']['camA']['key'], 'demo-a')
        code, reply = self.post('/api/record_all', {'source': 'dashboard'})
        self.assertEqual(code, 200, reply)
        code, again = self.post('/api/record_all', {'source': 'dashboard'})
        self.assertEqual(code, 409)
        code, mark = self.post('/api/mark', {'label': 'tap', 'source': 'dashboard'})
        self.assertTrue(mark['ok'])
        takes = self.get('/api/takes?limit=5')['takes']
        self.assertTrue(takes[0]['active'])
        self.assertEqual(takes[0]['cameras']['camA']['status'], 'recording')
        code, reply = self.post('/api/stop_all', {'source': 'dashboard'})
        self.assertEqual(code, 200, reply)
        self.assertTrue(reply['message'].startswith('Saved '))
        takes = self.get('/api/takes')['takes']
        self.assertTrue(takes[0]['complete'])
        self.assertIsInstance(self.get('/api/hr_history?since=0')['items'], list)
        code, reply = self.post('/api/cameras/connect', {'key': 'nope'})
        self.assertEqual(code, 409)
        code, reply = self.post('/api/cameras/add', {'host': 'not valid'})
        self.assertEqual(code, 409)
        with urlopen(self.base + '/', timeout=5) as r:
            self.assertIn(b'MDE Capture', r.read())

    def test_foreign_origin_and_host_are_refused(self):
        code, reply = self.post('/api/record_all', {}, {'Origin': 'https://example.com'})
        self.assertEqual(code, 403)
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('GET', '/api/latest', headers={'Host': 'attacker.example'})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()
        self.assertFalse(self.rig.cap.active)

    @unittest.skipUnless(HAVE_AV, 'needs av + numpy for preview frames')
    def test_preview_stream(self):
        self.assertTrue(self.rig.wait_ready('camA', 'camB'))
        self.assertTrue(wait_for(lambda: self.rig.cams.preview('camA').latest()[1] is not None))
        with urlopen(self.base + '/preview/camA.jpg', timeout=5) as r:
            self.assertEqual(r.headers['Content-Type'], 'image/jpeg')
            self.assertEqual(r.read(2), b'\xff\xd8')
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('GET', '/preview/camB.mjpg')
        r = conn.getresponse()
        self.assertTrue(r.getheader('Content-Type').startswith('multipart/x-mixed-replace'))
        data = b''
        while data.count(b'--mdeframe') < 2:
            data += r.read1(65536)
        self.assertIn(b'Content-Type: image/jpeg', data)
        self.assertIn(b'\xff\xd8', data)
        conn.close()


@unittest.skipUnless(HAVE_AV, 'needs av + numpy')
class TestPreviewEncoder(unittest.TestCase):
    """Frames like a real phone's: aiortc stamps decoded RTP frames with the 90 kHz clock, and H.265 Main 10
    decodes to yuv420p10le. Before the fix, 1 frame in 90 encoded (EINVAL from a repeated pts)."""

    @staticmethod
    def frame(fmt, w, h, pts):
        import av
        from fractions import Fraction
        f = av.VideoFrame(w, h, fmt)
        for plane in f.planes:
            plane.update(bytes(plane.buffer_size))
        f.pts, f.time_base = pts, Fraction(1, 90000)
        return f

    def test_rtp_frames_of_any_format_and_size_encode(self):
        enc = cameras.PreviewEncoder('t', fps=1000, max_side=640)
        enc.stop()                                  # call _encode directly
        for fmt, w, h, out in (('yuv420p10le', 1080, 1920, (360, 640)), ('yuv420p', 1920, 1080, (640, 360)),
                               ('nv12', 1280, 720, (640, 360)), ('yuv420p10le', 3840, 2160, (640, 360))):
            for i in range(40):
                jpeg, ow, oh = enc._encode(self.frame(fmt, w, h, i * 3000))
                self.assertEqual(jpeg[:2], b'\xff\xd8')
                self.assertEqual((ow, oh), out)

    def test_threaded_rate_and_errors_logged_once(self):
        enc = cameras.PreviewEncoder('t', fps=12, max_side=640)
        real, calls = enc._encode, {'n': 0}

        def flaky(frame):
            calls['n'] += 1
            if calls['n'] <= 5:
                raise ValueError('simulated encoder failure')
            return real(frame)
        enc._encode = flaky
        try:
            with self.assertLogs('mde.cameras', logging.WARNING) as cm:
                t0, i = time.monotonic(), 0
                while time.monotonic() - t0 < 2.5:
                    portrait = time.monotonic() - t0 < 1.2
                    enc.submit(self.frame('yuv420p10le', 1080 if portrait else 1920, 1920 if portrait else 1080,
                                          i * 3000))
                    i += 1
                    time.sleep(1 / 30)
            st = enc.stats()
        finally:
            enc.stop()
        self.assertEqual(st['errors'], 5)
        self.assertEqual(len([r for r in cm.output if 'simulated encoder failure' in r]), 1)
        self.assertGreater(st['fps'], 9)
        self.assertEqual((st['width'], st['height']), (640, 360))


class TestConnectErrors(unittest.TestCase):
    def test_refused_busy_and_unreachable_are_told_apart(self):
        kind = lambda t: cameras.explain_connect_error(t, '192.0.2.1')[0]
        self.assertEqual(kind("camera unavailable: [Errno 61] Connect call failed ('192.0.2.1', 2222)"), 'refused')
        self.assertEqual(kind('ConnectionRefusedError'), 'refused')
        self.assertEqual(kind('camera unavailable: camera is already being controlled'), 'busy')
        self.assertEqual(kind('BusyError'), 'busy')
        self.assertEqual(kind("camera unavailable: camera said bye: {'reason': 'app_suspended'}"), 'bye')
        self.assertEqual(kind('camera unavailable: camera closed the connection (still releasing a previous '
                              'session?)'), 'releasing')
        self.assertEqual(kind('camera unavailable: '), 'unreachable')
        self.assertEqual(kind('TimeoutError'), 'unreachable')
        self.assertEqual(kind('wrong password'), 'password')
        refused = cameras.explain_connect_error('ConnectionRefusedError')[1]
        self.assertIn('open the app on the phone', refused)
        self.assertNotIn('controller', refused)


@unittest.skipUnless((HERE / 'cineremote_onebutton_source' / 'cineremote' / 'session.py').is_file(),
                     'needs the CineRemote clone (setup.sh)')
class TestRealSessionConnectProblems(unittest.TestCase):
    """CineRemote's real CameraSession against 127.0.0.1 only: a closed port, and a fake phone that says busy."""

    def manager(self, port):
        mgr = CameraManager(cineremote_root=HERE / 'cineremote_onebutton_source', discovery=False,
                            passwords=MemoryPasswords({f'manual-127.0.0.1:{port}': 'pw'}))
        mgr.start()
        self.assertTrue(wait_for(lambda: not mgr.loading, 10))
        ok, _, key = mgr.add_manual(f'127.0.0.1:{port}')
        self.assertTrue(ok)
        self.assertEqual(mgr.connect(key)[0], True)
        return mgr, key

    def test_connection_refused(self):
        import socket
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]           # closed again below: connecting is refused
        mgr, key = self.manager(port)
        try:
            self.assertTrue(wait_for(lambda: mgr.handles[key].problem == 'refused', 8))
            c = next(c for c in mgr.snapshot()['list'] if c['key'] == key)
            self.assertIn("isn't accepting connections", c['error'])
            self.assertNotIn('controller', c['error'])
        finally:
            mgr.close()

    def test_busy_phone(self):
        import asyncio
        from websockets.asyncio.server import serve
        ready, stop, box = threading.Event(), threading.Event(), {}

        async def handler(ws):
            await ws.recv()                                     # hello_request
            await ws.send(json.dumps({'type': 'hello_response',
                                      'data': {'status': 'busy', 'info': {}, 'nonce': '00' * 64}}))
            await asyncio.sleep(0.5)

        async def main():
            async with serve(handler, '127.0.0.1', 0) as server:
                box['port'] = server.sockets[0].getsockname()[1]
                ready.set()
                while not stop.is_set():
                    await asyncio.sleep(0.05)

        t = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
        t.start()
        self.assertTrue(ready.wait(5))
        mgr, key = self.manager(box['port'])
        try:
            self.assertTrue(wait_for(lambda: mgr.handles[key].problem == 'busy', 8))
            c = next(c for c in mgr.snapshot()['list'] if c['key'] == key)
            self.assertIn('another controller', c['error'])
        finally:
            mgr.close()
            stop.set()
            t.join(3)


class TestReveal(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name) / 'sessions'
        (self.root / 'T0001_20261124_170145').mkdir(parents=True)
        (self.root / 'notes.txt').write_text('x')
        self.outside = Path(self.td.name) / 'elsewhere'
        self.outside.mkdir()
        (self.root / 'LINKED').symlink_to(self.outside, target_is_directory=True)
        self.opened = []
        cap = Capture(self.root, demo=True)
        self.orch = Orchestrator(cap, None, opener=self.opened.append)
        handler = make_handler(cap, self.orch)
        handler.log_message = lambda *a: None
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.srv.server_address[1]}'

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.td.cleanup()

    def post(self, path, headers=None):
        req = Request(self.base + path, data=b'{}', method='POST',
                      headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            with urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_opens_only_take_folders_inside_sessions(self):
        code, reply = self.post('/api/takes/T0001_20261124_170145/reveal')
        self.assertEqual(code, 200, reply)
        self.assertEqual(self.opened, [str(self.root.resolve() / 'T0001_20261124_170145')])
        code, _ = self.post('/api/sessions/reveal')
        self.assertEqual(code, 200)
        self.assertEqual(self.opened[-1], str(self.root.resolve()))
        self.opened.clear()
        for bad in ('..', '%2E%2E', '..%2F..%2Fetc', 'notes.txt', 'LINKED', 'T9999_missing', 'a%20b', '.'):
            code, reply = self.post(f'/api/takes/{bad}/reveal')
            self.assertIn(code, (400, 404), (bad, code, reply))
        code, _ = self.post('/api/takes/T0001_20261124_170145/reveal', {'Origin': 'https://example.com'})
        self.assertEqual(code, 403)
        self.assertEqual(self.opened, [])

    def test_opener_failure_is_reported(self):
        def broken(path):
            raise OSError('no Finder here')
        self.orch.opener = broken
        code, reply = self.post('/api/sessions/reveal')
        self.assertEqual(code, 500)
        self.assertIn('no Finder here', reply['message'])


@unittest.skipUnless((HERE / 'cineremote_onebutton_source' / 'cineremote' / 'session.py').is_file(),
                     'needs the CineRemote clone (setup.sh)')
class TestSessionSubclass(unittest.TestCase):
    """The CameraSession subclass, without a network: fake data channels and raw messages."""

    class DC:
        def __init__(self, label, cid):
            self.label, self.id, self.protocol, self.readyState = label, cid, '', 'open'
            self.handlers, self.sent = {}, []

        def on(self, event, handler=None):
            if handler is not None:
                self.handlers[event] = handler
                return handler
            return lambda f: self.handlers.setdefault(event, f)

        def send(self, data):
            self.sent.append(data)

    def setUp(self):
        lib, err = cameras.load_cineremote(HERE / 'cineremote_onebutton_source')
        if lib is None:
            self.skipTest(err)
        self.lib = lib
        logging.getLogger('cineremote').setLevel(logging.ERROR)   # its own 'bad SubordinateMessages' warning
        self.debug = logging.getLogger('mde.cameras.debug.test')
        self.debug.setLevel(logging.DEBUG)
        self.s = lib.CameraSession('192.0.2.1', 2222, 'pw', debug_log=self.debug)

    def test_second_data_channel_never_replaces_control(self):
        control, extra = self.DC('signaling-channel', 1), self.DC('media-sync', 3)
        self.s._on_datachannel(control)
        with self.assertLogs('mde.cameras', logging.INFO) as cm:
            self.s._on_datachannel(extra)
        self.assertIs(self.s._dc, control)
        self.assertIn('media-sync', cm.output[0])
        with self.assertLogs(self.debug, logging.DEBUG) as dm:
            extra.handlers['message'](b'\x01\x02\x03\x04')
        self.assertEqual(self.s.extra_channels[0]['messages'], 1)
        self.assertEqual(self.s.extra_channels[0]['bytes'], 4)
        self.assertIn('01020304', dm.output[0])

    def test_unhandled_and_undecodable_messages_are_logged(self):
        pm = self.lib.pm
        self.s._on_datachannel(self.DC('signaling-channel', 1))
        msgs = pm.SubordinateMessages()
        m = msgs.messages.add(message_id=7)
        m.frames_dropped_event.SetInParent()
        msgs.messages.add(message_id=8).property_changed_event.SetInParent()   # handled: not logged
        raw = pm.SubordinateMessage(message_id=9).SerializeToString() + bytes([0x9a, 0x06, 0x02, 0x01, 0x02])
        unknown = bytes([0x0a, len(raw)]) + raw          # a message kind this schema doesn't know
        with self.assertLogs(self.debug, logging.DEBUG) as dm:
            self.s._on_dc_message(msgs.SerializeToString())
            self.s._on_dc_message(unknown)
            self.s._on_dc_message(b'\xff\xff\xff\xff')
        text = '\n'.join(dm.output)
        self.assertIn('unhandled frames_dropped_event', text)
        self.assertNotIn('property_changed_event', text)
        self.assertIn('unknown payload', text)
        self.assertIn('undecodable', text)


if __name__ == '__main__':
    unittest.main()
