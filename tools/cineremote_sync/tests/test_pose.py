"""3D skeleton pipeline: the numpy parts run here (the recorder's .venv); the OpenCV / MediaPipe cases
(tests/posecv_cases.py: tag rendering and detection, camera-pair calibration, pose_worker.py end to end on a
synthetic take) run in .venv-pose through a subprocess, and are skipped when .venv-pose doesn't exist."""
import csv
import math
from pathlib import Path
import subprocess
import tempfile
import unittest

import numpy as np

import load_take
import posekit as pk

HERE = Path(__file__).resolve().parent.parent
POSE_PY = HERE / '.venv-pose' / 'bin' / 'python'


def cameras(f=1400.0):
    K = np.array([[f, 0, 600], [0, f, 1080], [0, 0, 1.0]])
    Ra = pk.rodrigues([0.1, -0.4, 0.05])
    ta = np.array([0.2, -0.1, 3.0])
    Rb = pk.rodrigues([-0.05, 0.6, -0.1])
    tb = np.array([-0.3, 0.05, 3.4])
    return K, (Ra, ta), (Rb, tb)


class TestGeometry(unittest.TestCase):
    def test_rodrigues_round_trip(self):
        for v in ([0.3, -0.2, 0.9], [0, 0, 0], [math.pi - 1e-3, 0, 0], [0.0, 1e-8, 0]):
            R = pk.rodrigues(v)
            self.assertAlmostEqual(np.linalg.det(R), 1.0, places=9)
            np.testing.assert_allclose(pk.rodrigues(pk.rvec_from_R(R)), R, atol=1e-6)
        self.assertAlmostEqual(pk.rot_angle_deg(pk.rodrigues([0, 0, math.radians(30)])), 30.0, places=6)

    def test_kabsch(self):
        rng = np.random.default_rng(0)
        P = rng.normal(size=(10, 3))
        R = pk.rodrigues([0.2, 0.5, -0.3])
        t = np.array([1.0, -2.0, 0.5])
        R2, t2 = pk.kabsch(P, P @ R.T + t)
        np.testing.assert_allclose(R2, R, atol=1e-9)
        np.testing.assert_allclose(t2, t, atol=1e-9)

    def test_dlt_triangulation(self):
        K, (Ra, ta), (Rb, tb) = cameras()
        rng = np.random.default_rng(1)
        X = rng.uniform(-0.5, 0.5, size=(200, 3))
        Ps = np.stack([pk.projection_matrix(K, Ra, ta), pk.projection_matrix(K, Rb, tb)])
        uv = np.stack([pk.project(K, Ra, ta, X)[0], pk.project(K, Rb, tb, X)[0]])
        X2, err = pk.triangulate(Ps, uv)
        np.testing.assert_allclose(X2, X, atol=1e-6)
        self.assertLess(err.max(), 1e-4)
        noisy = uv + rng.normal(0, 1.0, uv.shape)
        X3, err3 = pk.triangulate(Ps, noisy, w=np.ones((2, 200)) * 0.7)
        self.assertLess(np.median(np.linalg.norm(X3 - X, axis=1)), 0.01)   # ~1 px noise at 3 m: millimetres
        self.assertLess(np.median(err3), 1.5)
        behind = np.array([[0.0, 0.0, -10.0]])                             # behind both cameras
        uvb = np.stack([pk.project(K, Ra, ta, behind)[0], pk.project(K, Rb, tb, behind)[0]])
        self.assertTrue(np.isinf(pk.triangulate(Ps, uvb)[1]).all())

    def test_sampson_is_zero_for_true_matches(self):
        K, (Ra, ta), (Rb, tb) = cameras()
        X = np.random.default_rng(2).uniform(-0.5, 0.5, size=(50, 3))
        R = Rb @ Ra.T
        t = tb - R @ ta
        F = pk.fundamental(K, K, R, t)
        d = pk.sampson_px(F, pk.project(K, Ra, ta, X)[0], pk.project(K, Rb, tb, X)[0])
        self.assertLess(np.abs(d).max(), 1e-6)

    def test_scale_and_world_from_a_tag(self):
        K, (Ra, ta), (Rb, tb) = cameras()
        Rt, tt = pk.rodrigues([0.1, 0.2, 0.3]), np.array([0.2, 0.1, 0.0])
        corners_w = pk.tag_object_points() @ Rt.T + tt
        R = Rb @ Ra.T
        t = tb - R @ ta
        Ps_unit = np.stack([pk.projection_matrix(K, np.eye(3), np.zeros(3)),
                            pk.projection_matrix(K, R, t / np.linalg.norm(t))])
        uv = np.stack([pk.project(K, Ra, ta, corners_w)[0], pk.project(K, Rb, tb, corners_w)[0]])
        scale, (Rw, tw), per, _ = pk.scale_and_world(Ps_unit, {0: uv}, 0)
        self.assertAlmostEqual(scale, np.linalg.norm(t), places=4)        # the true baseline
        self.assertAlmostEqual(per[0]['side_m'], 0.1, places=4)
        np.testing.assert_allclose(Rw, Ra @ Rt, atol=1e-5)                 # tag -> camera A


class TestSignals(unittest.TestCase):
    def test_one_euro(self):
        t = np.arange(200) / 24
        rng = np.random.default_rng(3)
        x = 1.0 + rng.normal(0, 0.05, (200, 1))                             # a still point, jittering
        y = pk.smooth_track(t, x, min_cutoff=1.0, beta=0.0)
        self.assertLess(np.std(y[50:, 0]), np.std(x[50:, 0]) * 0.6)
        step = np.where(t < 4, 0.0, 1.0)[:, None]                           # a fast move is followed quickly
        ys = pk.smooth_track(t, step, min_cutoff=2.0, beta=0.7)
        self.assertGreater(ys[int(4.25 * 24), 0], 0.9)
        x[100:110] = np.nan                                                # a gap restarts the filter
        y = pk.smooth_track(t, x)
        self.assertTrue(np.isnan(y[100:110]).all())
        self.assertAlmostEqual(y[110, 0], x[110, 0])

    def test_interpolate_track(self):
        t = np.array([0.0, 0.1, 0.2, 0.6])
        v = np.arange(4, dtype=float).reshape(4, 1, 1) * 10
        ok = np.ones((4, 1), bool)
        out, valid = pk.interpolate_track(np.array([0.05, 0.1, 0.4, 0.7]), t, v, ok, max_gap_s=0.15)
        self.assertAlmostEqual(out[0, 0, 0], 5.0)
        self.assertAlmostEqual(out[1, 0, 0], 10.0)
        self.assertFalse(valid[2, 0])                                       # 0.2 -> 0.6 is too long a gap
        self.assertFalse(valid[3, 0])                                       # after the last frame

    def test_bones(self):
        X = np.zeros((3, pk.N_LM, 3))
        X[:, pk.IDX['left_hip']] = [0, 0, 0]
        X[:, pk.IDX['left_knee']] = [0, 0, -0.44]
        X[:, pk.IDX['left_ankle']] = [0, 0, -0.86]
        X[:, pk.IDX['left_shoulder']] = [0, 0, 0.5]
        ok = np.ones((3, pk.N_LM), bool)
        b = pk.bone_lengths(X, ok)
        self.assertAlmostEqual(b['left_thigh'], 0.44)
        self.assertAlmostEqual(b['left_shin'], 0.42)
        self.assertEqual(pk.bone_check({'left_thigh': 0.66}), ['left_thigh'])
        self.assertAlmostEqual(pk.body_scale_ratio({'left_thigh': 0.84, 'left_shin': 0.8, 'left_torso': 1.0}), 2.0,
                               delta=0.1)


class TestFrames(unittest.TestCase):
    def test_rotation(self):
        img = np.zeros((4, 6), int)
        img[1, 5] = 1                                                       # x=5, y=1 in a 6x4 image
        for deg in (0, 90, 180, 270):
            r = pk.rotate_image(img, deg)
            y, x = np.argwhere(r == 1)[0]
            np.testing.assert_allclose(pk.rotate_xy([5, 1], deg, 6, 4), [x, y])
        self.assertEqual(pk.upright_rotation(1214, 2160, -90, 'coded'), 0)  # Blackmagic portrait clips
        self.assertEqual(pk.upright_rotation(1214, 2160, -90, 'display'), 90)
        self.assertEqual(pk.upright_rotation(1214, 2160, -90, '180'), 180)

    def test_intrinsics(self):
        self.assertEqual(pk.lens_mm_from_meta({'com.blackmagic-design.camera.lensType': 'iPhone 15 Pro Max 13mm'}), 13.0)
        self.assertIsNone(pk.lens_mm_from_meta({}))
        K = pk.nominal_intrinsics(1214, 2160, 24)
        self.assertAlmostEqual(K[0, 0], 24 / 43.27 * 1.25 * 2160, places=6)
        self.assertEqual((K[0, 2], K[1, 2]), (606.5, 1079.5))
        self.assertEqual(pk.safe_name("Phone A's iPhone 15"), 'Phone_A_s_iPhone_15')

    def test_clip_start_and_take_times(self):
        anchor = 1_800_000_000_000_000_000
        slot = {'phone_start': {'unix_s': 1_800_000_000.3333}, 'start': {'sent_t_ns': 45_000_000}}
        # timecode rounded to the whole second (Blackmagic: frame 00): not used
        probe = {'timecode': {'frames': 0, 'rate': 24}, 'utc_offset_s': 0}
        start, src, _ = pk.clip_start(slot, probe, anchor)
        self.assertAlmostEqual(start, 1_800_000_000.3333)
        self.assertIn('phone_start', src)
        start, src, _ = pk.clip_start({'start': {'sent_t_ns': 45_000_000}}, None, anchor)
        self.assertAlmostEqual(start, 1_800_000_000.045, places=5)
        t = pk.to_take_ns(1_800_000_000.3333, [0.0, 1 / 24], anchor)
        self.assertLess(abs(int(t[0]) - 333_300_000), 1000)          # within a microsecond
        self.assertLess(abs(int(t[1]) - 333_300_000 - 41_666_667), 1000)


class TestFiles(unittest.TestCase):
    def test_pose_csvs_load(self):
        with tempfile.TemporaryDirectory() as td:
            p2 = Path(td) / 'pose2d_camA.csv'
            rows = [[0, 0, '0.000000', 0] + [''] * (4 * pk.N_LM),
                    [41_666_667, 1, '0.041667', 1] + [v for i in range(pk.N_LM) for v in (i, 2 * i, 0.9, 0.95)]]
            with open(p2, 'w', newline='') as f:
                csv.writer(f).writerows([pk.POSE2D_HEAD] + rows)
            a = load_take.read_pose2d(p2)
            b = pk.read_pose2d(p2)
            for d in (a, b):
                self.assertEqual(d['xy'].shape, (2, pk.N_LM, 2))
                self.assertTrue(np.isnan(d['xy'][0]).all())
                self.assertEqual(tuple(d['xy'][1, 3]), (3.0, 6.0))
                self.assertEqual(list(d['detected']), [False, True])
                self.assertEqual(d['names'], pk.LANDMARKS)
            p3 = Path(td) / 'pose3d.csv'
            with open(p3, 'w', newline='') as f:
                csv.writer(f).writerows([pk.POSE3D_HEAD, [0, 0, 0] + [v for i in range(pk.N_LM)
                                                                       for v in ((0.1, 0.2, 0.3, 1.5) if i else ('',) * 4)]])
            c = load_take.read_pose3d(p3)
            self.assertEqual(c['xyz'].shape, (1, pk.N_LM, 3))
            self.assertTrue(np.isnan(c['xyz'][0, 0]).all())
            self.assertEqual(tuple(c['xyz'][0, 1]), (0.1, 0.2, 0.3))


@unittest.skipUnless(POSE_PY.exists(), 'needs .venv-pose (setup.sh)')
class TestInPoseVenv(unittest.TestCase):
    def test_opencv_and_mediapipe_cases(self):
        r = subprocess.run([str(POSE_PY), '-B', '-m', 'unittest', 'tests.posecv_cases'], cwd=str(HERE),
                           capture_output=True, text=True, timeout=900)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])


if __name__ == '__main__':
    unittest.main()
