"""live_pose_worker.py's protocol, run in .venv-pose by tests/test_live.py
(.venv-pose/bin/python -B -m unittest tests.livecv_cases). Synthetic pictures only: no real clips."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'tests'))
import live  # noqa: E402
import live_pose_worker as lpw  # noqa: E402
import posekit as pk  # noqa: E402
import posesynth as syn  # noqa: E402

MODEL = HERE / 'models' / 'pose_landmarker_full.task'
HEAVY = HERE / 'models' / 'pose_landmarker_heavy.task'


def jpeg(img, quality=92):
    ok, buf = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok
    return buf.tobytes()


class TestGeometry(unittest.TestCase):
    def test_scale_k_matches_live(self):
        K = np.array([[1471.0, 0, 606.5], [0, 1468.0, 1079.5], [0, 0, 1]])
        for size in ((358, 640), (1080, 1920), (607, 1080)):
            np.testing.assert_allclose(lpw.scale_k(K, (1214, 2160), size),
                                       live.scale_intrinsics(K, (1214, 2160), size), atol=1e-12)

    def test_tag_check_finds_a_moved_camera(self):
        K, cams, tags = syn.scene()
        R, t = cams['camA']
        world = {str(tid): (pk.tag_object_points(pk.TAG_SIZE_M) @ Rt.T + tt).tolist() for tid, (Rt, tt) in tags.items()}
        seen = {tid: c + 0.2 for tid, c in syn.tag_corners_px(K, R, t, tags).items()}
        err0, pnp = lpw.tag_check(seen, K, None, world, R, t)
        self.assertLess(err0, 0.5)
        self.assertLess(pnp['err_px'], 0.5)
        R1, t1 = syn.look_at((3.0, -0.9, 1.5), (0.4, 0.3, 0.0))        # where the picture was taken from now
        moved = {tid: c for tid, c in syn.tag_corners_px(K, R1, t1, tags).items()}
        err0, pnp = lpw.tag_check(moved, K, None, world, R, t)
        self.assertGreater(err0, live.TAG_OK_FRAC * syn.H)              # live.py would call it moved
        self.assertEqual(pnp['n_tags'], 3)
        self.assertLess(pk.rot_angle_deg(np.asarray(pnp['R']) @ R1.T), 0.1)
        np.testing.assert_allclose(pnp['t'], t1, atol=1e-3)
        self.assertEqual(lpw.tag_check({tid: c for tid, c in moved.items() if tid == 0}, K, None, world, R, t)[1],
                         None)                                         # one tag: no fresh pose


class TestContrast(unittest.TestCase):
    def test_clahe_on_luminance(self):
        rng = np.random.default_rng(0)
        grey = (118 + 10 * rng.random((640, 358))).astype(np.uint8)          # a dull, flat picture
        img = np.dstack([grey, grey, grey])
        img[200:400, 100:250] = (40, 200, 230)                                 # something coloured
        out = lpw.enhance(img, 3.0)
        self.assertEqual((out.shape, out.dtype), (img.shape, img.dtype))
        self.assertGreater(out[:180].std(), 2 * img[:180].std())             # contrast stretched
        hue = lambda im: cv2.cvtColor(im[250:350, 120:230], cv2.COLOR_BGR2HSV)[..., 0].mean()   # noqa: E731
        self.assertLess(abs(hue(out) - hue(img)), 3)                          # colours kept
        self.assertGreater(lpw.enhance(img, 6.0)[:180].std(), out[:180].std())


@unittest.skipUnless(MODEL.exists(), 'needs models/pose_landmarker_full.task (setup.sh)')
class TestPoserOptions(unittest.TestCase):
    def test_confidences_reach_mediapipe_and_reload_only_on_change(self):
        poser = lpw.Poser(MODEL, 0.3, 0.4, 0.6)
        vision = poser.mp.tasks.vision
        seen = []
        real = vision.PoseLandmarkerOptions

        def spy(**kw):
            seen.append(kw)
            return real(**kw)
        vision.PoseLandmarkerOptions = spy
        try:
            blank = np.full((640, 358, 3), 128, np.uint8)
            self.assertEqual(poser('camA', blank, 0), (None, None))
            self.assertEqual([(k['min_pose_detection_confidence'], k['min_pose_presence_confidence'],
                               k['min_tracking_confidence']) for k in seen], [(0.3, 0.4, 0.6)])
            self.assertFalse(poser.configure(MODEL, 0.3, 0.4, 0.6))
            poser('camA', blank, 40)
            self.assertEqual(poser.created, 1)                                 # same options: same landmarker
            self.assertTrue(poser.configure(None, 0.2, None, None))
            poser('camA', blank, 80)
            self.assertEqual((poser.created, seen[-1]['min_pose_detection_confidence'],
                              seen[-1]['min_tracking_confidence']), (2, 0.2, 0.6))
        finally:
            vision.PoseLandmarkerOptions = real


@unittest.skipUnless(MODEL.exists(), 'needs models/pose_landmarker_full.task (setup.sh)')
class TestWorkerProcess(unittest.TestCase):
    def setUp(self):
        self.p = subprocess.Popen([sys.executable, '-B', str(HERE / 'live_pose_worker.py')], cwd=str(HERE),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def tearDown(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait(10)
        self.p.stdin.close()
        self.p.stdout.close()

    def send(self, header, data=b''):
        self.p.stdin.write((json.dumps(dict(header, len=len(data))) + '\n').encode() + data)
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def test_protocol(self):
        ready = json.loads(self.p.stdout.readline())
        self.assertEqual(ready, {'op': 'ready', 'model': 'pose_landmarker_full'})
        blank = jpeg(np.full((640, 358, 3), 128, np.uint8))
        r = self.send({'op': 'frame', 'cam': 'camA', 'id': 1, 't_ms': 1000}, blank)
        self.assertEqual((r['op'], r['cam'], r['id'], r['w'], r['h'], r['points']), ('pose', 'camA', 1, 358, 640, None))
        self.assertGreaterEqual(r['cpu_s'], 0)
        r = self.send({'op': 'frame', 'cam': 'camA', 'id': 2, 't_ms': 1000}, blank)      # same timestamp: still fine
        self.assertEqual((r['op'], r['id']), ('pose', 2))
        r = self.send({'op': 'frame', 'cam': 'camB', 'id': 3, 't_ms': 1001}, b'not a jpeg')
        self.assertEqual((r['op'], r['cam'], r['id']), ('error', 'camB', 3))
        r = self.send({'op': 'frame', 'cam': 'camB', 'id': 4, 't_ms': 1050},
                      jpeg(np.full((360, 640, 3), 90, np.uint8)))                        # landscape: new landmarker
        self.assertEqual((r['op'], r['w'], r['h'], r['world'], r['contrast']), ('pose', 640, 360, None, None))

        cfg = {'op': 'config', 'model': 'full', 'detection_conf': 0.3, 'presence_conf': 0.5, 'tracking_conf': 0.5,
               'contrast_boost': True, 'contrast_strength': 3.0}
        r = self.send(cfg)
        self.assertEqual((r['op'], r['model'], r['reload'], r['conf'], r['contrast']),
                         ('config', 'pose_landmarker_full', True, [0.3, 0.5, 0.5], 3.0))
        r = self.send(dict(cfg, contrast_strength=4.0))                     # contrast only: same landmarkers
        self.assertEqual((r['reload'], r['contrast']), (False, 4.0))
        r = self.send({'op': 'frame', 'cam': 'camA', 'id': 6, 't_ms': 1100}, blank)
        self.assertEqual((r['op'], r['contrast']), ('pose', 4.0))
        r = self.send(dict(cfg, contrast_boost=False))
        self.assertEqual((r['reload'], r['contrast']), (False, None))
        r = self.send(dict(cfg, model='tiny'))
        self.assertEqual(r['op'], 'error')
        self.assertIn('config', r['error'])
        if HEAVY.exists():
            r = self.send(dict(cfg, model='heavy'))
            self.assertEqual((r['model'], r['reload']), ('pose_landmarker_heavy', True))
            r = self.send({'op': 'frame', 'cam': 'camA', 'id': 7, 't_ms': 1150}, blank)
            self.assertEqual(r['op'], 'pose')

        K, cams, tags = syn.scene()
        R, t = cams['camB']
        world = {str(tid): (pk.tag_object_points(pk.TAG_SIZE_M) @ Rt.T + tt).tolist() for tid, (Rt, tt) in tags.items()}
        K_ref = live.scale_intrinsics(K, (syn.W, syn.H), (358, 640))                     # K given for the preview
        img = cv2.cvtColor(syn.render(K, R, t, tags), cv2.COLOR_GRAY2BGR)
        r = self.send({'op': 'tags', 'cam': 'camB', 'id': 5, 'K_ref': K_ref.tolist(), 'ref_size': [358, 640],
                       'dist': None, 'world': world, 'R0': R.tolist(), 't0': t.tolist()}, jpeg(img, 95))
        self.assertEqual((r['op'], r['cam'], r['id'], r['w'], r['h']), ('tags', 'camB', 5, syn.W, syn.H))
        self.assertEqual(sorted(r['tags']), ['0', '1', '2'])
        self.assertLess(r['err0_px'], 2.0)
        self.assertEqual(r['pnp']['n_tags'], 3)
        self.assertLess(pk.rot_angle_deg(np.asarray(r['pnp']['R']) @ R.T), 0.3)

        self.p.stdin.write(b'{"op": "quit"}\n')
        self.p.stdin.flush()
        self.assertEqual(self.p.wait(20), 0)


if __name__ == '__main__':
    unittest.main()
