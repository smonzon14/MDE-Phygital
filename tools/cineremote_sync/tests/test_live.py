"""Live 3D (live.py): intrinsics scaling, pairing by receive time, triangulation, single-view completion,
calibration choice, the tag check, the Pose settings, and LiveManager's state machine with a fake worker and fake
previews (no mediapipe). The real worker (live_pose_worker.py) runs in .venv-pose through a subprocess:
tests/livecv_cases.py."""
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest

import numpy as np

import live
import posekit as pk
from live import Calibration, LiveManager, find_calibration, nearest, scale_intrinsics, triangulate_pair

HERE = Path(__file__).resolve().parent.parent
POSE_PY = HERE / '.venv-pose' / 'bin' / 'python'
TRUTH = live.demo_skeleton(0.0) - [0.8, -0.6, 0.0]          # a person standing in cameras_json()'s scene
SIZE = (358, 640)                                            # the previews (portrait)
LEFT_ARM = [pk.IDX['left_elbow'], pk.IDX['left_wrist']]


def truth_lengths():
    """Exact (pk.bone_lengths rounds to 1 mm, which a ray grazing the bone's sphere turns into centimetres)."""
    return {n: float(np.linalg.norm(TRUTH[pk.IDX[a]] - TRUTH[pk.IDX[b]])) for n, (a, b, _) in pk.BONES.items()}


def mp_world(cal, slot, X=TRUTH):
    """What MediaPipe's world landmarks would be for this view: hip-centred, in a camera looking at the hips."""
    c = cal.cams[slot]
    Xc = X @ c['R'].T + c['t']
    hip = Xc[[pk.IDX['left_hip'], pk.IDX['right_hip']]].mean(axis=0)
    return (live.rot_z_to(hip).T @ (Xc - hip).T).T


def view_of(cal, slot, X=TRUTH, hide=()):
    K = cal.K(slot, SIZE)
    c = cal.cams[slot]
    uv, _ = pk.project(K, c['R'], c['t'], X)
    pts = np.column_stack([uv, np.full(len(X), 0.95), np.full(len(X), 0.95)])
    pts[list(hide), 2] = 0.1
    return {'K': K, 'R': c['R'], 't': c['t'], 'pts': pts, 'world': mp_world(cal, slot, X), 'size': SIZE}


def wait_for(pred, timeout=5.0, step=0.02):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if pred():
            return True
        time.sleep(step)
    return pred()


def cameras_json(names=('Phone A', 'Phone B'), size=(1214, 2160), f=1500.0):
    """A cameras.json like pose_worker writes: two cameras looking at the origin, tags 0 and 1."""
    cj = {'tag': {'size_m': 0.1}, 'cameras': {}, 'tags_world': {
        '0': {'R': np.eye(3).tolist(), 'centre_m': [0, 0, 0]},
        '1': {'R': pk.rodrigues([0, 0, 0.5]).tolist(), 'centre_m': [0.8, 0.4, 0.0]}}}
    for slot, name, centre in (('camA', names[0], (2.5, -1.5, 1.4)), ('camB', names[1], (-1.3, -2.8, 1.6))):
        R, t = live._look_at(centre, (0.3, 0.2, 0.6))
        cj['cameras'][slot] = {'device_name': name, 'width': size[0], 'height': size[1],
                               'intrinsics': {'fx': f, 'fy': f, 'cx': (size[0] - 1) / 2, 'cy': (size[1] - 1) / 2},
                               'extrinsics': {'R_world_to_cam': R.tolist(), 't_world_to_cam_m': t.tolist()}}
    return cj


def write_take(root, take_id, cj, anchor_s, bone_lengths=None):
    d = Path(root) / take_id
    d.mkdir(parents=True)
    (d / 'cameras.json').write_text(json.dumps(cj))
    tj = {'take_id': take_id, 'clock': {'anchor_unix_ns': int(anchor_s * 1e9)}}
    if bone_lengths:
        tj['pose'] = {'stages': {'triangulation': {'bone_lengths_m': bone_lengths}}}
    (d / 'take.json').write_text(json.dumps(tj))
    return d


class TestGeometry(unittest.TestCase):
    def test_scale_intrinsics(self):
        K = np.array([[1471.0, 0, 606.5], [0, 1471.0, 1079.5], [0, 0, 1]])
        Kp = scale_intrinsics(K, (1214, 2160), (358, 640))
        self.assertAlmostEqual(Kp[0, 0], 1471.0 * 358 / 1214, places=6)
        self.assertAlmostEqual(Kp[1, 1], 1471.0 * 640 / 2160, places=6)
        self.assertAlmostEqual(Kp[0, 2], (358 - 1) / 2, places=6)          # centre stays the centre
        self.assertAlmostEqual(Kp[1, 2], (640 - 1) / 2, places=6)
        np.testing.assert_allclose(scale_intrinsics(Kp, (358, 640), (1214, 2160)), K, atol=1e-9)

    def test_nearest_pairs_within_tolerance(self):
        hist = [(1000.0, 'a'), (1083.0, 'b'), (1167.0, 'c')]
        self.assertEqual(nearest(hist, 1090, 42)[1], 'b')
        self.assertEqual(nearest(hist, 1130, 42)[1], 'c')
        self.assertIsNone(nearest(hist, 1250, 42))

    def test_triangulate_pair(self):
        cal = Calibration('T1', cameras_json(), time.time())
        X = demo = live.demo_skeleton(1.0) - [0.8, -0.6, 0.0]
        size = (358, 640)
        pts = {}
        for slot in ('camA', 'camB'):
            c = cal.cams[slot]
            uv, z = pk.project(cal.K(slot, size), c['R'], c['t'], X)
            pts[slot] = np.column_stack([uv, np.full(len(X), 0.9), np.full(len(X), 0.9)])
        pts['camB'][5, 2] = 0.2                                   # poorly visible in one view: dropped
        pts['camA'][7, :2] += 60                                  # a wrong 2D point: fails the reprojection gate
        ca, cb = cal.cams['camA'], cal.cams['camB']
        Xr, conf, err = triangulate_pair(cal.K('camA', size), ca['R'], ca['t'], pts['camA'],
                                         cal.K('camB', size), cb['R'], cb['t'], pts['camB'], 19.2, 0.5)
        ok = ~np.isnan(Xr).any(1)
        self.assertFalse(ok[5])
        self.assertFalse(ok[7])
        self.assertEqual(ok.sum(), 31)
        np.testing.assert_allclose(Xr[ok], demo[ok], atol=1e-6)
        self.assertTrue((conf[ok] > 0.8).all())


class TestSingleView(unittest.TestCase):
    def setUp(self):
        self.cal = Calibration('T1', cameras_json(), time.time())

    def test_ray_sphere(self):
        C, d = np.zeros(3), np.array([0.0, 0.0, 1.0])
        two = live.ray_sphere(C, d, np.array([0.1, 0, 2.0]), 0.5)
        self.assertEqual(len(two), 2)
        for P in two:
            self.assertAlmostEqual(np.linalg.norm(P - [0.1, 0, 2.0]), 0.5)
        near = live.ray_sphere(C, d, np.array([0.55, 0, 2.0]), 0.5)        # misses by 10%: nearest point
        np.testing.assert_allclose(near, [[0, 0, 2.0]])
        self.assertEqual(live.ray_sphere(C, d, np.array([1.0, 0, 2.0]), 0.5), [])
        self.assertEqual(live.ray_sphere(C, d, np.array([0, 0, -2.0]), 0.5), [])  # behind the camera

    def test_rot_z_to(self):
        for v in ([0, 0, 1], [0.3, -0.2, 1], [-1, 0.5, 0.2]):
            R = live.rot_z_to(v)
            np.testing.assert_allclose(R @ [0, 0, 1], np.asarray(v) / np.linalg.norm(v), atol=1e-12)
            np.testing.assert_allclose(R @ R.T, np.eye(3), atol=1e-12)

    def test_body_edges(self):
        lengths = truth_lengths()
        del lengths['left_forearm']
        edges, scale = live.body_edges(lengths)
        e = {(i, j): L for i, j, L, _ in edges}
        self.assertAlmostEqual(e[(pk.IDX['left_elbow'], pk.IDX['left_wrist'])], lengths['right_forearm'])
        self.assertAlmostEqual(scale, pk.body_scale_ratio(dict(lengths, left_forearm=lengths['right_forearm'])))
        typical, s1 = live.body_edges({})
        self.assertEqual(s1, 1.0)
        self.assertAlmostEqual(dict(((i, j), L) for i, j, L, _ in typical)[(pk.IDX['left_elbow'], pk.IDX['left_wrist'])],
                               sum(pk.BONES['left_forearm'][2]) / 2)

    def test_take_bone_lengths(self):
        with tempfile.TemporaryDirectory() as td:
            d = write_take(td, 'T1', cameras_json(), time.time(), {'left_thigh': 0.47, 'nonsense': 3})
            self.assertEqual(live.take_bone_lengths(d), {'left_thigh': 0.47})
            d2 = write_take(td, 'T2', cameras_json(), time.time())                  # no stage: pose3d.csv
            head = ['t_ns', 'frame_camA', 'frame_camB'] + [f'{n}_{k}' for n in pk.LANDMARKS
                                                             for k in ('x', 'y', 'z', 'err_px')]
            rows = [head]
            for f in range(3):
                X = TRUTH + [0.01 * f, 0, 0]
                rows.append([str(f * 33_000_000), str(f), str(f)] + [v for p in X for v in
                                                                     (f'{p[0]:.5f}', f'{p[1]:.5f}', f'{p[2]:.5f}', '1.0')])
            (d2 / 'pose3d.csv').write_text('\n'.join(','.join(r) for r in rows) + '\n')
            got = live.take_bone_lengths(d2)
            for k, v in truth_lengths().items():
                self.assertAlmostEqual(got[k], v, delta=6e-4)
            self.assertEqual(live.take_bone_lengths(Path(td) / 'missing'), {})

    def test_whole_person_from_one_camera(self):
        v = view_of(self.cal, 'camA')
        X, hip = live.place_from_one_view(v['K'], v['R'], v['t'], v['pts'], v['world'], 0.5, truth_lengths())
        np.testing.assert_allclose(X, TRUTH, atol=2e-3)
        np.testing.assert_allclose(hip, TRUTH[[23, 24]].mean(axis=0), atol=2e-3)
        X, _ = live.place_from_one_view(v['K'], v['R'], v['t'], v['pts'], v['world'] * 0.8, 0.5, truth_lengths())
        np.testing.assert_allclose(X, TRUTH, atol=2e-3)                     # MediaPipe's size doesn't matter
        v = view_of(self.cal, 'camA', hide=range(11, 33))                    # only the head: no depth from it
        self.assertIsNone(live.place_from_one_view(v['K'], v['R'], v['t'], v['pts'], v['world'], 0.5, {}))
        X, _ = live.place_from_one_view(v['K'], v['R'], v['t'], v['pts'], v['world'], 0.5, truth_lengths(),
                                        prev_hip=TRUTH[[23, 24]].mean(axis=0))   # ... but continuity
        np.testing.assert_allclose(X[:11], TRUTH[:11], atol=2e-3)
        self.assertTrue(np.isnan(X[11:]).all())

    def test_depth_correction(self):
        v = view_of(self.cal, 'camB')
        hip = TRUTH[[23, 24]].mean(axis=0)
        self.assertAlmostEqual(live.depth_correction(v, hip, truth_lengths(), 0.5), 1.0, places=3)
        v['world'] = v['world'] * [0.6, 1.0, 1.0]                          # MediaPipe's shape is off
        r = live.depth_correction(v, hip, truth_lengths(), 0.5)
        self.assertGreater(abs(r - 1), 0.01)
        _, h0 = live.place_from_one_view(v['K'], v['R'], v['t'], v['pts'], v['world'], 0.5, truth_lengths())
        _, h1 = live.place_from_one_view(v['K'], v['R'], v['t'], v['pts'], v['world'], 0.5, truth_lengths(),
                                         depth_ratio=r)
        self.assertLess(np.linalg.norm(h1 - hip), 0.01)
        self.assertLess(np.linalg.norm(h1 - hip), np.linalg.norm(h0 - hip))

    def test_joints_seen_by_one_camera(self):
        a, b = view_of(self.cal, 'camA'), view_of(self.cal, 'camB', hide=LEFT_ARM)
        X, conf, err = triangulate_pair(a['K'], a['R'], a['t'], a['pts'], b['K'], b['R'], b['t'], b['pts'], 12, 0.5)
        self.assertTrue(np.isnan(X[LEFT_ARM]).all())
        src = np.where(np.isnan(X).any(axis=1), -1, 2)
        edges, _ = live.body_edges(truth_lengths())
        live.complete_joints(X, src, conf, {'camA': a, 'camB': b}, edges, 0.5)
        np.testing.assert_allclose(X[LEFT_ARM], TRUTH[LEFT_ARM], atol=1e-6)
        self.assertEqual(src[LEFT_ARM].tolist(), [1, 1])
        self.assertEqual(int((src == 2).sum()), 31)
        # no MediaPipe 3D to choose between the ray's two points: the previous position decides
        a['world'] = None
        X2 = X.copy()
        X2[LEFT_ARM] = np.nan
        live.complete_joints(X2, src, conf, {'camA': a, 'camB': b}, edges, 0.5,
                             prev={i: (0.0, TRUTH[i] + 0.01, 0.9) for i in LEFT_ARM})
        np.testing.assert_allclose(X2[LEFT_ARM], TRUTH[LEFT_ARM], atol=1e-6)


class TestCalibration(unittest.TestCase):
    def test_find_the_most_recently_recorded_take_of_these_phones(self):
        with tempfile.TemporaryDirectory() as td:
            now = time.time()
            write_take(td, 'T0001', cameras_json(), now - 7200)
            write_take(td, 'T0002', cameras_json(), now - 3600)
            write_take(td, 'T0003', cameras_json(('Phone A', 'Other phone')), now - 60)   # another pair
            os.utime(Path(td) / 'T0001' / 'cameras.json', (now, now))                   # reprocessed just now
            found = find_calibration(td, {'camA': 'Phone A', 'camB': 'Phone B'})
            self.assertEqual(found[0], 'T0002')
            self.assertAlmostEqual(found[2], now - 3600, delta=1)
            self.assertIsNone(find_calibration(td, {'camA': 'Phone A', 'camB': 'Nobody'}))
            self.assertIsNone(find_calibration(td, {'camA': None, 'camB': None}))

    def test_tag_check(self):
        cal = Calibration('T1', cameras_json(), time.time())
        c = cal.cams['camA']
        fits = {'w': 1080, 'h': 1920, 'tags': {'0': [[0, 0]] * 4, '1': [[0, 0]] * 4}, 'err0_px': 3.0, 'pnp': None}
        cal.apply_tag_check('camA', fits)
        self.assertEqual((c['fov'], c['source']), ('ok', 'take'))
        R2, t2 = live._look_at((2.5, -1.1, 1.4), (0.3, 0.2, 0.6))                     # 40 cm to the side
        moved = {'w': 1080, 'h': 1920, 'tags': {'0': [], '1': []}, 'err0_px': 90.0,
                 'pnp': {'R': R2.tolist(), 't': t2.tolist(), 'err_px': 2.0, 'n_tags': 2}}
        cal.apply_tag_check('camA', moved)
        self.assertEqual(c['source'], 'live_tags')
        self.assertIn('moved since T1', cal.warning())
        np.testing.assert_allclose(c['R'], R2)
        self.assertIn('re-solved', cal.label())
        cal.apply_tag_check('camB', {'w': 1080, 'h': 1920, 'tags': {'0': []}, 'err0_px': 120.0, 'pnp': None})
        self.assertEqual(cal.cams['camB']['fov'], 'mismatch')
        cal.apply_tag_check('camB', {'w': 1080, 'h': 1920, 'tags': {}, 'err0_px': None, 'pnp': None})
        self.assertEqual(cal.cams['camB']['fov'], 'unknown')

    def test_scene_and_mat(self):
        cj = cameras_json()
        reg = {'tag_id': 1, 'rows': 18, 'cols': 64, 'corners_tag_m': [[0, 0, 0], [1.9, 0, 0], [1.9, 0.6, 0], [0, 0.6, 0]]}
        cal = Calibration('T1', cj, time.time(), reg)
        sc = cal.scene({'camA': (358, 640)})
        self.assertEqual([c['name'] for c in sc['cameras']], ['camA', 'camB'])
        self.assertEqual(sc['cameras'][0]['size'], [358, 640])
        self.assertAlmostEqual(sc['cameras'][0]['K']['fx'], 1500 * 358 / 1214, places=1)
        self.assertEqual(sc['cameras'][1]['size'], [1214, 2160])
        self.assertEqual([t['id'] for t in sc['tags']], [0, 1])
        np.testing.assert_allclose(sc['mat']['corners'][0], [0.8, 0.4, 0.0], atol=1e-6)        # tag 1's centre


class FakeEncoder:
    def __init__(self, lag_ms=0):
        self.n = 0
        self.mono = None
        self.lag_ns = int(lag_ms * 1e6)

    def latest(self):
        self.n += 1
        self.mono = time.monotonic_ns() - self.lag_ns
        return self.n, b'jpeg'

    def snapshot(self, max_side=1920):
        return b'big jpeg'


class FakeCameras:
    def __init__(self, names=('Phone A', 'Phone B')):
        self.enc = {'camA': FakeEncoder(), 'camB': FakeEncoder()}
        self.names = names

    def preview(self, slot):
        return self.enc.get(slot)

    def snapshot(self):
        return {'slots': {'camA': {'key': 'a'}, 'camB': {'key': 'b'}},
                'list': [{'key': 'a', 'name': self.names[0]}, {'key': 'b', 'name': self.names[1]}]}


class FakeWorker:
    """Answers frames after `delay` with the skeleton projected through `cal` (preview size 358 x 640)."""

    def __init__(self, on_message, cal, delay=0.02):
        self.on_message, self.cal, self.delay = on_message, cal, delay
        self.ready, self.alive_flag, self.sent, self.inflight, self.max_inflight = False, True, [], {}, 0
        self.cpu, self.tail = 0.0, ['fake worker stopped']
        self.lock = threading.Lock()
        self.hide = {'camA': (), 'camB': ()}          # joints this camera rates 0.1 visible
        self.absent = set()                           # cameras that see nobody
        self.config, self.reloads = {}, 0

    @property
    def alive(self):
        return self.alive_flag

    def start(self):
        self.ready = True
        self.on_message({'op': 'ready'})

    def send(self, header, data=b''):
        if not self.alive_flag:
            raise BrokenPipeError
        self.sent.append(dict(header))
        if header['op'] == 'config':
            keys = ('model', 'detection_conf', 'presence_conf', 'tracking_conf')
            reload = any(header.get(k) != self.config.get(k) for k in keys)
            self.reloads += reload
            self.config = dict(header)
            self.on_message({'op': 'config', 'model': f"pose_landmarker_{header['model']}", 'reload': reload,
                             'contrast': header['contrast_strength'] if header['contrast_boost'] else None})
            return
        cam = header.get('cam')
        with self.lock:
            self.inflight[cam] = self.inflight.get(cam, 0) + 1
            self.max_inflight = max(self.max_inflight, self.inflight[cam])
        threading.Timer(self.delay, self._reply, args=(dict(header),)).start()

    def _reply(self, h):
        cam = h.get('cam')
        with self.lock:
            self.inflight[cam] -= 1
        self.cpu += 0.005
        if h['op'] == 'frame':
            if cam in self.absent:
                pts = world = None
            else:
                v = view_of(self.cal, cam, hide=self.hide[cam])
                pts, world = v['pts'].tolist(), v['world'].tolist()
            self.on_message({'op': 'pose', 'cam': cam, 'id': h['id'], 't_ms': h['t_ms'], 'w': 358, 'h': 640,
                             'points': pts, 'world': world, 'ms': 6.0, 'cpu_s': self.cpu})
        elif h['op'] == 'tags':
            self.on_message({'op': 'tags', 'cam': cam, 'id': h['id'], 'w': 1080, 'h': 1920, 'tags': {'0': []},
                             'err0_px': 2.0, 'pnp': None, 'cpu_s': self.cpu})

    def close(self):
        self.alive_flag = False


class FakeHandler:
    def __init__(self):
        self.replies = []

    def _reply(self, code, obj, content_type='application/json'):
        self.replies.append((code, obj))


class TestLiveManager(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.cj = cameras_json()
        write_take(self.td.name, 'T0009', self.cj, time.time() - 300, truth_lengths())
        self.cal = Calibration('T0009', self.cj, time.time())
        self.workers = []
        self.cap = type('Cap', (), {'output': Path(self.td.name), 'active': False})()
        self.lm = None

    def tearDown(self):
        if self.lm is not None:
            self.lm.close()
        self.td.cleanup()

    def make(self, **kw):
        def factory(on_message):
            w = FakeWorker(on_message, self.cal)
            self.workers.append(w)
            return w
        self.lm = LiveManager(self.cap, FakeCameras(), here=HERE, worker_factory=factory, tick_s=0.005,
                              calibration_dir=Path(self.td.name) / 'nocal', **kw)
        self.lm.start()
        return self.lm

    def poll(self):
        h = FakeHandler()
        self.assertTrue(self.lm.handle(h, 'GET', '/api/live_pose', {}, None))
        return h.replies[-1][1]

    def test_runs_only_while_a_dashboard_polls_and_triangulates(self):
        lm = self.make()
        time.sleep(0.2)
        self.assertEqual(lm.state, 'idle')
        self.assertEqual(self.workers, [])                          # nothing started without a viewer
        self.poll()
        self.assertTrue(wait_for(lambda: self.poll()['state'] == 'running'))
        self.assertTrue(wait_for(lambda: (self.poll()['pose3d'] or {}).get('points')
                                 and all(p is not None for p in self.poll()['pose3d']['points'])))
        v = self.poll()
        truth = live.demo_skeleton(0.0) - [0.8, -0.6, 0.0]
        np.testing.assert_allclose(np.array(v['pose3d']['points']), truth, atol=1e-3)
        self.assertEqual(v['pose3d']['src'], [2] * 33)
        self.assertEqual((v['settings']['model'], v['settings']['visibility_min']), ('full', 0.5))
        self.assertEqual(v['calibration']['take_id'], 'T0009')
        self.assertEqual(v['frames']['camA']['w'], 358)
        self.assertEqual(len(v['frames']['camB']['points']), 33)
        self.assertEqual(len(v['scene']['cameras']), 2)
        self.assertLessEqual(self.workers[0].max_inflight, 2)       # one frame + at most one tag check
        sent = self.workers[0].sent
        self.assertEqual(sent[0]['op'], 'config')                     # the settings go before the first frame
        self.assertEqual(sent[0]['model'], 'full')
        self.assertTrue([s for s in sent if s['op'] == 'frame'])

    def test_pauses_without_polls_and_when_off(self):
        lm = self.make()
        old = live.POLL_IDLE_S
        live.POLL_IDLE_S = 0.3
        try:
            self.poll()
            self.assertTrue(wait_for(lambda: self.poll() and lm.state == 'running'))
            time.sleep(0.5)                                          # nobody polls
            self.assertEqual(lm.state, 'idle')
            n = len(self.workers[0].sent)
            time.sleep(0.2)
            self.assertEqual(len(self.workers[0].sent), n)
            h = FakeHandler()
            lm.handle(h, 'POST', '/api/live_pose/settings', {}, {'enabled': False})
            self.assertFalse(h.replies[-1][1]['enabled'])
            self.poll()
            time.sleep(0.1)
            self.assertEqual(lm.state, 'off')
            self.assertEqual(lm.status()['state'], 'off')
            lm.handle(h, 'POST', '/api/live_pose/settings', {}, {'enabled': True})
            self.assertTrue(wait_for(lambda: self.poll() and lm.state == 'running'))
        finally:
            live.POLL_IDLE_S = old

    def test_recording_caps_the_rate(self):
        lm = self.make(max_fps=14, rec_fps=4, settings={'live_fps': 15})
        self.assertEqual(lm._target_fps(), 14)                     # --live-fps limits the settings' rate
        lm.apply_settings({'live_fps': 9})
        self.assertEqual(lm._target_fps(), 9)
        self.cap.active = True
        self.assertEqual(lm._target_fps(), 4)
        self.poll()
        self.assertTrue(wait_for(lambda: self.poll()['state'] == 'running'))
        t0, n0 = time.monotonic(), len([s for s in self.workers[0].sent if s['op'] == 'frame' and s['cam'] == 'camA'])
        while time.monotonic() - t0 < 1.0:
            self.poll()
            time.sleep(0.05)
        n1 = len([s for s in self.workers[0].sent if s['op'] == 'frame' and s['cam'] == 'camA'])
        self.assertLessEqual(n1 - n0, 6)
        self.assertTrue(self.poll()['recording_capped'])

    def test_no_calibration_is_2d_only(self):
        self.cj['cameras']['camB']['device_name'] = 'Someone else'
        (Path(self.td.name) / 'T0009' / 'cameras.json').write_text(json.dumps(self.cj))
        self.make()
        self.poll()
        self.assertTrue(wait_for(lambda: self.poll()['state'] == 'no_calibration'))
        self.assertTrue(wait_for(lambda: self.poll()['frames']['camA'] is not None))
        v = self.poll()
        self.assertIsNone(v['pose3d'])
        self.assertIsNone(v['scene'])
        self.assertIn('3D needs one processed take', v['detail'])

    def test_worker_death_restarts(self):
        lm = self.make()
        self.poll()
        self.assertTrue(wait_for(lambda: self.poll()['state'] == 'running'))
        old = live.RESTART_BACKOFF_S
        live.RESTART_BACKOFF_S = (0.05,)
        try:
            self.workers[0].alive_flag = False
            self.assertTrue(wait_for(lambda: self.poll() and len(self.workers) == 2))
            self.assertTrue(wait_for(lambda: self.poll()['state'] == 'running'))
        finally:
            live.RESTART_BACKOFF_S = old

    def test_missing_environment_is_unavailable(self):
        self.lm = LiveManager(self.cap, FakeCameras(), here=Path(self.td.name), python='/nonexistent/python',
                              tick_s=0.005)
        self.lm.start()
        self.poll()
        self.assertTrue(wait_for(lambda: self.poll()['state'] == 'unavailable'))
        self.assertIn('setup.sh', self.poll()['detail'])

    def test_demo_needs_no_worker(self):
        self.lm = LiveManager(self.cap, FakeCameras(), here=HERE, demo=True, tick_s=0.005)
        self.lm.start()
        self.poll()
        self.assertTrue(wait_for(lambda: self.poll()['state'] == 'running' and self.poll()['pose3d'] is not None))
        v = self.poll()
        self.assertTrue(v['demo'])
        self.assertEqual(sum(p is not None for p in v['pose3d']['points']), 33)
        self.assertIsNotNone(v['scene']['mat'])
        self.assertEqual(len(v['frames']['camA']['points']), 33)


class TestLiveSettings(TestLiveManager):
    def running(self, **kw):
        lm = self.make(**kw)
        self.poll()
        self.assertTrue(wait_for(lambda: self.poll()['state'] == 'running'
                                 and (self.poll()['pose3d'] or {}).get('src')))
        return lm

    def wait_src(self, pred, timeout=3.0):
        return wait_for(lambda: pred(self.poll()['pose3d']), timeout)

    def test_apply_settings_restarts_only_what_it_must(self):
        lm = self.running()
        w = self.workers[0]
        self.assertTrue(wait_for(lambda: not self.poll()['settings']['pending']))
        configs = lambda: [s for s in w.sent if s['op'] == 'config']            # noqa: E731
        self.assertEqual(len(configs()), 1)
        filt = lm._filter
        lm.apply_settings({'visibility_min': 0.3, 'reproj_gate_pct': 0.5, 'max_gap_s': 1.0, 'live_fps': 8,
                           'single_view': False})
        time.sleep(0.1)
        self.assertEqual(len(configs()), 1)                                    # nothing for the worker
        st = self.poll()['settings']
        self.assertEqual((st['visibility_min'], st['live_fps'], st['fps_target'], st['reproj_gate_px']),
                         (0.3, 8, 8.0, 12.0))                                   # 0.5% of 640 px: the floor
        self.assertIs(lm._filter, filt)
        lm.apply_settings({'smoothing': 'off'})
        self.assertIsNone(lm._filter)
        lm.apply_settings({'smoothing': 'custom', 'smooth_min_cutoff': 0.4, 'smooth_beta': 0.1})
        self.assertEqual((lm._filter.min_cutoff, lm._filter.beta), (0.4, 0.1))
        lm.apply_settings({'contrast_boost': True})                            # worker: no new landmarkers
        self.assertTrue(wait_for(lambda: len(configs()) == 2))
        self.assertEqual((configs()[-1]['contrast_boost'], w.reloads), (True, 1))
        lm.apply_settings({'contrast_boost': True, 'live_model': 'heavy', 'detection_conf': 0.3})
        self.assertTrue(wait_for(lambda: len(configs()) == 3))
        self.assertEqual((configs()[-1]['model'], configs()[-1]['detection_conf'], w.reloads), ('heavy', 0.3, 2))
        self.assertTrue(wait_for(lambda: self.poll()['settings']['model'] == 'heavy'))
        self.assertEqual(lm.status()['model'], 'heavy')
        self.assertEqual(len(self.workers), 1)                                  # never a restart

    def test_a_joint_only_one_camera_sees(self):
        self.running()
        self.workers[0].hide['camB'] = LEFT_ARM
        self.assertTrue(self.wait_src(lambda p: [p['src'][i] for i in LEFT_ARM] == [1, 1]))
        p = self.poll()['pose3d']
        self.assertEqual(sum(v == 2 for v in p['src']), 31)
        np.testing.assert_allclose(np.array([p['points'][i] for i in LEFT_ARM]), TRUTH[LEFT_ARM], atol=1e-3)
        self.lm.apply_settings({'single_view': False, 'max_gap_s': 0})
        self.assertTrue(self.wait_src(lambda p: [p['src'][i] for i in LEFT_ARM] == [None, None]))
        self.assertIsNone(self.poll()['pose3d']['points'][LEFT_ARM[0]])

    def test_only_one_camera_sees_the_person(self):
        self.running()
        self.workers[0].absent.add('camB')
        self.assertTrue(self.wait_src(lambda p: p['src'] == [1] * 33))
        p = self.poll()['pose3d']
        np.testing.assert_allclose(np.array(p['points']), TRUTH, atol=5e-3)
        for r in self.poll()['settings']['depth_correction'].values():
            self.assertAlmostEqual(r, 1.0, places=3)                         # learnt while both saw the person
        self.assertEqual(self.poll()['state'], 'running')

    def test_unsynchronised_previews_still_pair(self):
        lm = self.make()
        lm.cameras.enc['camB'].lag_ns = int(70e6)            # camB's newest frame is 70 ms older than camA's
        self.poll()
        self.assertTrue(self.wait_src(lambda p: p is not None and p['src'] == [2] * 33))
        t0 = time.monotonic()
        while time.monotonic() - t0 < 1.0:                                # never single-view in between
            self.assertEqual(self.poll()['pose3d']['src'], [2] * 33)
            time.sleep(0.03)
        frames = [s for s in self.workers[0].sent if s['op'] == 'frame']
        for a, b in zip(frames[0::2], frames[1::2]):                      # sent together
            self.assertEqual((a['cam'], b['cam']), ('camA', 'camB'))
            self.assertAlmostEqual(a['t_ms'] - b['t_ms'], 70, delta=15)

    def test_gaps_are_held_then_dropped(self):
        lm = self.running(settings={'single_view': False, 'max_gap_s': 0.6})
        wr = pk.IDX['left_wrist']
        w = self.workers[0]
        w.hide = {'camA': [wr], 'camB': [wr]}
        t0 = time.monotonic()
        self.assertTrue(self.wait_src(lambda p: p['src'][wr] == 0))
        p = self.poll()['pose3d']
        np.testing.assert_allclose(p['points'][wr], TRUTH[wr], atol=1e-3)
        self.assertTrue(self.wait_src(lambda p: p['src'][wr] is None))
        self.assertGreater(time.monotonic() - t0, 0.4)
        self.assertIsNone(self.poll()['pose3d']['points'][wr])
        self.assertEqual(lm.view()['pose3d']['src'][0], 2)


@unittest.skipUnless(POSE_PY.exists(), 'needs .venv-pose (setup.sh)')
class TestWorkerInPoseEnv(unittest.TestCase):
    def test_worker_protocol(self):
        r = subprocess.run([str(POSE_PY), '-B', '-m', 'unittest', 'tests.livecv_cases'], cwd=str(HERE),
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])


if __name__ == '__main__':
    unittest.main()
