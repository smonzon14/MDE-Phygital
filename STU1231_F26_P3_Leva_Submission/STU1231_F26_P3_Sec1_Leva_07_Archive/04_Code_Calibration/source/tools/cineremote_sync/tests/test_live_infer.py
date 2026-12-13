"""The Live page's recorder side (live_infer.py) with a fake model worker: which mat registration it uses, frames
going to the worker only while a page looks, the worker's predictions becoming the page's posture, timeline and
events (with the mat frame each one is for), the camera skeleton moved into the mat tag's frame, model choice, and
the page route. The worker itself (ml/mat2pose/stream.py) is tested in ml/tests/test_stream.py."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

import numpy as np

import live_infer
from live_infer import LiveInference, find_registration

CORNERS = {'r1c1': [0, 0, 0], 'r1c64': [1.6, 0, 0], 'r18c64': [1.6, 0.45, 0], 'r18c1': [0, 0.45, 0]}


def write_mat(folder, dx=0.0, source='fit'):
    folder.mkdir(parents=True, exist_ok=True)
    c = {k: [v[0] + dx, v[1], v[2]] for k, v in CORNERS.items()}
    (folder / 'mat.json').write_text(json.dumps({'tag_id': 1, 'rows': 18, 'cols': 64, 'corners_m': c,
                                                 'source': source}))


class FakeCapture:
    def __init__(self, output):
        self.output = Path(output)
        self.frame_listeners = []
        self.latest_mono = None
        self.lock = threading.RLock()

    def _rx_fps_locked(self, mono):
        return 15.0

    def frame(self, values=None, seq=1):
        f = {'rows': 18, 'cols': 64, 'values': values or [0] * 1152, 'units': 'mV', 'saturation_mv': 3165,
             'board': (seq, 0, 66000)}
        self.latest_mono = time.monotonic_ns()
        for fn in self.frame_listeners:
            fn(f, self.latest_mono)
        return f


class FakeWorker:
    def __init__(self, on_message):
        self.on_message, self.sent, self.ready, self.alive, self.tail = on_message, [], False, True, []

    def start(self):
        pass

    def send(self, header, data=b''):
        self.sent.append((header, data))

    def close(self):
        self.alive = False


class FakeHandler:
    def __init__(self):
        self.replies = []

    def _reply(self, code, obj, content_type='application/json'):
        self.replies.append((code, obj, content_type))


class Registration(unittest.TestCase):
    def test_newest_take_wins_then_calibration(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            self.assertEqual(find_registration(d / 'sessions', d / 'calibration'), (None, None))
            write_mat(d / 'calibration', source='measured')
            reg, take = find_registration(d / 'sessions', d / 'calibration')
            self.assertIsNone(take)
            self.assertEqual(reg['source'], 'measured')
            write_mat(d / 'sessions' / 'T0003_20261130_120000', dx=0.3)
            write_mat(d / 'sessions' / 'T0012_20261129_090000', dx=0.1)
            reg, take = find_registration(d / 'sessions', d / 'calibration')
            self.assertEqual(take.name, 'T0003_20261130_120000')          # by date, not take number
            self.assertAlmostEqual(reg['corners_tag_m'][0][0], 0.3)


class Manager(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        write_mat(self.d / 'sessions' / 'T0001_20261201_100000')
        (self.d / 'ml' / 'runs' / 'r1_all_takes_x').mkdir(parents=True)
        (self.d / 'ml' / 'runs' / 'r1_all_takes_x' / 'model.pt').write_bytes(b'x')
        (self.d / 'ml' / 'runs' / 'r2_pb_holdout').mkdir(parents=True)
        (self.d / 'ml' / 'runs' / 'r2_pb_holdout' / 'model.pt').write_bytes(b'x')
        self.cap = FakeCapture(self.d / 'sessions')
        self.workers = []

        def factory(on_message):
            w = FakeWorker(on_message)
            self.workers.append(w)
            return w
        self.m = LiveInference(self.cap, here=self.d, ml_dir=self.d / 'ml', python=self.d / 'python',
                               worker_factory=factory)

    def start_worker(self):
        self.m.view()                                   # a page looked
        self.m._tick()
        w = self.workers[-1]
        w.ready = True
        w.on_message({'op': 'ready', 'model': {'run': 'r1_all_takes_x', 'joints': ['nose', 'left_hip'],
                                               'window': 13, 'ahead': 4}})
        self.m._tick()
        return w

    def test_nothing_runs_until_a_page_looks(self):
        self.cap.frame()
        self.m._tick()
        self.assertEqual(self.workers, [])
        self.assertEqual(self.m.state, 'idle')
        self.assertEqual(len(self.m._queue), 0)

    def test_frames_go_to_the_worker_with_the_mat_first(self):
        w = self.start_worker()
        self.assertEqual(w.sent[0][0]['op'], 'mat')
        self.assertEqual(w.sent[0][0]['tag_id'], 1)
        values = list(range(1152))
        self.cap.frame(values, seq=41)
        self.m._tick()
        hdr, data = w.sent[-1]
        self.assertEqual((hdr['op'], hdr['seq'], hdr['rows'], hdr['cols']), ('frame', 41, 18, 64))
        self.assertEqual(np.frombuffer(data, '<u2').tolist(), values)
        self.assertEqual(self.m.state, 'running')
        self.assertEqual(self.m.scene['mat']['corners'][1], [1.6, 0, 0])

    def test_predictions_become_posture_timeline_and_events(self):
        w = self.start_worker()
        keys = []
        for s in range(3):
            self.cap.frame([s] * 1152, seq=s)
            keys.append(self.m._key)
        self.m._tick()
        now = time.time()
        w.on_message({'op': 'mat', 'ok': True, 'up': [0, 0, 1]})
        for k, (t, name) in enumerate([(now - 3, 'back'), (now - 2, 'back'), (now - 1, 'sitting at edge')]):
            w.on_message({'op': 'pred', 'key': keys[k], 't': t, 'contact': True, 'xyz': [[0, 0, 0.1], [0.5, 0, 0.1]],
                          'posture': name, 'signals': {'trunk_deg': 80}, 'posture_cam': None, 'ms': 1.2})
        w.on_message({'op': 'event', 'event': {'type': 'sit_up', 't': now - 1.5}})
        v = self.m.view()
        self.assertEqual(v['current']['posture'], 'sitting at edge')
        self.assertAlmostEqual(v['current']['since'], now - 1, places=1)
        self.assertEqual(v['current']['points'][0], [0, 0, 0.1])              # nose: landmark 0
        self.assertEqual(v['current']['points'][23], [0.5, 0, 0.1])           # left_hip: landmark 23
        self.assertEqual(v['frame']['values'][0], 2)                          # the frame that prediction is for
        self.assertEqual([s[2] for s in v['timeline']], ['back', 'sitting at edge'])
        self.assertEqual(v['events'][0]['type'], 'sit_up')
        self.assertEqual(v['scene']['up'], [0, 0, 1])
        self.assertEqual(self.m.status()['posture'], 'sitting at edge')

    def test_an_event_replays_its_frames_skeleton_and_trace(self):
        w = self.start_worker()
        w.on_message({'op': 'mat', 'ok': True, 'up': [0, 0, 1]})
        self.cap.frame()
        self.m._tick()
        now = time.time()
        # 10 s of frames a tenth of a second apart, ending now, each with the model's prediction
        with self.m.lock:
            self.m._hist.clear()
            self.m._hist_key.clear()
        for k in range(100):
            t = now - 10 + k * 0.1
            key = 1000 + k
            h = [key, t, np.full(1152, k, dtype='<u2'), None, 18, 64, 3165]
            self.m._hist.append(h)
            self.m._hist_key[key] = h
            w.on_message({'op': 'pred', 'key': key, 't': t, 'contact': k < 80, 'load': 9000 if k < 80 else 0,
                          'xyz': [[0, 0, 0.1], [0.5, 0, 0.1]] if k < 80 else None,
                          'posture': 'sitting at edge' if k < 80 else 'off the mat',
                          'signals': {'trunk_deg': 85, 'hip_m': 0.02} if k < 80 else {}})
        ev = {'type': 'stand_up', 't': now - 2.0, 'onset': now - 3.0, 'end': None, 'lean_phase_s': 1.0}
        w.on_message({'op': 'event', 'event': ev})
        e = self.m.view()['events'][-1]
        self.assertEqual((e['type'], e['replay']), ('stand_up', 'recording'))   # 4 s after seat-off still to come
        code, r = self.m.replay(e['id'])
        self.assertEqual((code, r['complete']), (200, False))
        self.assertAlmostEqual(r['t0'], now - 6.0, places=2)                   # 3 s before the lean's onset
        self.assertAlmostEqual(r['t1'], now + 2.0, places=2)                   # 4 s after seat-off
        with self.m.lock:                                                       # the rest arrives
            for k in range(100, 125):
                self.m._hist.append([1000 + k, now - 10 + k * 0.1, np.full(1152, k, dtype='<u2'), None, 18, 64, 3165])
        self.m._tick()
        trace = [h for h, _ in w.sent if h['op'] == 'trace']
        self.assertEqual(trace[-1]['id'], e['id'])
        self.assertAlmostEqual(trace[-1]['t0'], now - 6.0, places=2)
        w.on_message({'op': 'trace', 'id': e['id'], 't': [1.0], 'trunk_deg': [85.0], 'hip_cm': [2.0], 'load': [9000],
                      'hands': [3], 'forearms': [0]})
        self.assertEqual(self.m.view()['events'][-1]['replay'], 'ready')
        h = FakeHandler()
        self.assertTrue(self.m.handle(h, 'GET', '/api/live_infer/event', {'id': [str(e['id'])]}, None))
        code, r, _ = h.replies[-1]
        self.assertEqual((code, r['complete']), (200, True))
        self.assertIn(r['n'], (80, 81, 82))                                    # now-6 .. now+2: 8 s at 10 fps
        mat = np.frombuffer(__import__('base64').b64decode(r['mat_b64']), '<u2').reshape(r['n'], 18, 64)
        self.assertIn(int(mat[0, 0, 0]), (40, 41))                             # frame k carries k
        self.assertEqual(len(r['t']), r['n'])
        self.assertEqual(r['points'][0][23], [0.5, 0, 0.1])                    # left_hip: landmark 23
        self.assertIsNone(r['points'][-1])                                     # off the mat: no skeleton
        self.assertEqual(r['trunk_deg'][0], 85)
        self.assertEqual(r['hip_cm'][0], 2.0)
        self.assertEqual(r['trace']['hands'], [3])
        self.assertEqual(r['event']['lean_phase_s'], 1.0)
        self.assertEqual(self.m.handle(h, 'GET', '/api/live_infer/event', {'id': ['x']}, None), True)
        self.assertEqual(h.replies[-1][0], 400)
        self.assertEqual(self.m.replay(9999)[0], 404)

    def test_an_update_keeps_the_event_and_widens_its_replay(self):
        w = self.start_worker()
        now = time.time()
        w.on_message({'op': 'event', 'event': {'type': 'sit_up', 't': now - 20, 'end': now - 19, 'to_edge_s': None}})
        e = self.m.events[-1]
        eid, (a, b) = e['id'], (self.m._clips[e['id']]['a'], self.m._clips[e['id']]['b'])
        self.m._clips[eid]['frames'] = ['cut']                                 # already cut
        w.on_message({'op': 'event', 'update': True, 'event': {'type': 'sit_up', 't': now - 19.9, 'end': now - 19,
                                                                'to_edge_s': 4.0}})
        self.assertEqual(len(self.m.events), 1)
        e = self.m.events[-1]
        self.assertEqual((e['id'], e['to_edge_s']), (eid, 4.0))
        self.assertEqual(self.m._clips[eid]['frames'], ['cut'])                # the same window: kept
        w.on_message({'op': 'event', 'update': True, 'event': {'type': 'sit_up', 't': now - 19.9, 'end': now - 12}})
        c = self.m._clips[eid]
        self.assertIsNone(c['frames'])                                          # longer: cut again
        self.assertEqual((c['a'], c['b']), (a, now - 12 + 3))
        w.on_message({'op': 'event', 'update': True, 'event': {'type': 'turn', 't': now - 19.9}})   # nothing like it
        self.assertEqual(len(self.m.events), 1)

    def test_an_event_sent_twice_is_kept_once(self):
        w = self.start_worker()
        now = time.time()
        for _ in range(3):
            w.on_message({'op': 'event', 'event': {'type': 'exit', 't': now - 300, 'away_s': 3.0}})
        w.on_message({'op': 'event', 'event': {'type': 'exit', 't': now - 299.5, 'away_s': 9.0}})
        self.assertEqual([(e['type'], e['away_s']) for e in self.m.events], [('exit', 9.0)])

    def test_old_events_drop_their_replays(self):
        w = self.start_worker()
        for k in range(live_infer.EVENTS_MAX + 3):
            w.on_message({'op': 'event', 'event': {'type': 'turn', 't': time.time() - 200 + 3 * k}})
        ids = [e['id'] for e in self.m.events]
        self.assertEqual(sorted(self.m._clips), ids)
        self.assertEqual(self.m.replay(1)[0], 404)

    def test_replay_windows(self):
        self.assertEqual(live_infer.replay_window({'type': 'sit_down', 't': 100.0}), (97.0, 105.0))
        self.assertEqual(live_infer.replay_window({'type': 'sit_up', 't': 100.0, 'end': 104.0}), (97.0, 107.0))
        self.assertEqual(live_infer.replay_window({'type': 'edge_sit', 't': 100.0, 'end': 900.0}), (96.0, 105.0))
        a, b = live_infer.replay_window({'type': 'lie_down', 't': 100.0, 'end': 500.0})
        self.assertEqual(b - a, live_infer.REPLAY_MAX_S)

    def test_camera_skeleton_moves_into_the_tag_frame(self):
        w = self.start_worker()

        class FakeLive:
            name, enabled, last_poll = 'live', True, 0.0

            def view(self):
                pts = [None] * 33
                pts[0], pts[23] = [2.0, 1.0, 0.5], [3.0, 1.0, 0.5]
                return {'pose3d': {'points': pts, 'conf': None, 'src': None, 'age_ms': 40, 't_ms': 1},
                        'scene': {'tags': [{'id': 1, 'R': [[0, -1, 0], [1, 0, 0], [0, 0, 1]], 'centre': [2, 1, 0]}]}}
        fake = FakeLive()
        self.m.orch = type('O', (), {'extensions': [fake]})()
        self.m.view(cam=True)
        self.m._tick()
        self.assertGreater(fake.last_poll, 0)                                # keeps live 3D running
        cam = self.m.view(cam=True)['camera']
        self.assertEqual(cam['points'][0], [0.0, 0.0, 0.5])
        np.testing.assert_allclose(cam['points'][23], [0.0, -1.0, 0.5], atol=1e-9)
        hdr = [h for h, _ in w.sent if h['op'] == 'camera'][-1]
        self.assertEqual(hdr['xyz'], [[0.0, 0.0, 0.5], cam['points'][23]])  # the model's joints, in order

    def test_model_choice(self):
        self.assertEqual(self.m.current_model_id(), 'r1_all_takes_x')         # an all-takes model by default
        code, _ = self.m.choose_model('nope')
        self.assertEqual(code, 404)
        code, reply = self.m.choose_model('r2_pb_holdout')
        self.assertEqual((code, reply['ok']), (200, True))
        self.assertEqual(self.m.model_path(), self.d / 'ml' / 'runs' / 'r2_pb_holdout' / 'model.pt')
        self.assertEqual(json.loads((self.d / 'live_model.local.json').read_text()), {'model': 'r2_pb_holdout'})

    def test_page_route(self):
        h = FakeHandler()
        self.assertFalse(self.m.handle(h, 'GET', '/live', {}, None))           # no live.html here
        (self.d / 'live.html').write_text('<!doctype html><title>Leva Live</title>')
        self.assertTrue(self.m.handle(h, 'GET', '/live', {}, None))
        self.assertEqual(h.replies[-1][2], 'text/html')
        self.assertTrue(self.m.handle(h, 'GET', '/api/live_infer', {'cam': ['1']}, None))
        self.assertIn('timeline', h.replies[-1][1])
        self.assertFalse(self.m.handle(h, 'GET', '/livestuff', {}, None))


class RealPage(unittest.TestCase):
    def test_the_page_ships_with_the_recorder(self):
        page = (Path(live_infer.__file__).parent / 'live.html').read_text()
        self.assertIn('/api/live_infer', page)
        self.assertNotIn('%%', page)


if __name__ == '__main__':
    unittest.main()
