"""3D skeleton pipeline: the numpy parts run here (the recorder's .venv); the OpenCV / MediaPipe cases
(tests/posecv_cases.py: tag rendering and detection, camera-pair calibration, pose_worker.py end to end on a
synthetic take) run in .venv-pose through a subprocess, and are skipped when .venv-pose doesn't exist."""
import argparse
import csv
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

import load_take
import pose_settings
import pose_worker
import posekit as pk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import posesynth as syn  # noqa: E402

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

    def test_pose3d_old_and_new_columns(self):
        old_head = ['t_ns', 'frame_camA', 'frame_camB'] + [f'{n}_{k}' for n in pk.LANDMARKS
                                                            for k in ('x', 'y', 'z', 'err_px')]
        new_row = [41_666_667, 1, ''] + [v for i in range(pk.N_LM) for v in
                                         (('',) * 6 if i == 0 else (0.1, 0.2, 0.3, 1.5, 2, 0.9) if i < 11 else
                                          (0.1, 0.2, 0.3, '', 1, 0.4) if i < 25 else (0.1, 0.2, 0.3, '', 0, 0.2))]
        with tempfile.TemporaryDirectory() as td:
            p_old, p_new = Path(td) / 'old.csv', Path(td) / 'new.csv'
            with open(p_old, 'w', newline='') as f:
                csv.writer(f).writerows([old_head, [0, 0, 0] + [v for i in range(pk.N_LM)
                                                                for v in ((0.1, 0.2, 0.3, 1.5) if i else ('',) * 4)]])
            with open(p_new, 'w', newline='') as f:
                csv.writer(f).writerows([pk.POSE3D_HEAD, new_row])
            self.assertEqual(len(pk.POSE3D_HEAD), 3 + 6 * pk.N_LM)
            for read in (load_take.read_pose3d, pk.read_pose3d):
                c = read(p_old)
                self.assertEqual(c['xyz'].shape, (1, pk.N_LM, 3))
                self.assertTrue(np.isnan(c['xyz'][0, 0]).all())
                self.assertEqual(tuple(c['xyz'][0, 1]), (0.1, 0.2, 0.3))
                self.assertIsNone(c['src'])
                self.assertIsNone(c['conf'])
                d = read(p_new)
                self.assertEqual(int(d['frame_camB'][0]), -1)
                self.assertEqual(int(d['src'][0, 0]), -1)
                self.assertTrue(np.isnan(d['xyz'][0, 0]).all())
                self.assertEqual([int(d['src'][0, i]) for i in (1, 11, 25)], [2, 1, 0])
                self.assertAlmostEqual(float(d['conf'][0, 11]), 0.4)
                self.assertAlmostEqual(float(d['err_px'][0, 1]), 1.5)
                self.assertTrue(np.isnan(d['err_px'][0, 11]))        # one-view points have no two-view error
            # columns are found by name: a reordered file reads the same
            with open(p_new, newline='') as f:
                rows = list(csv.reader(f))
            order = [0, 1, 2] + list(range(len(rows[0]) - 1, 2, -1))
            p_rev = Path(td) / 'rev.csv'
            with open(p_rev, 'w', newline='') as f:
                csv.writer(f).writerows([[r[i] for i in order] for r in rows])
            e = load_take.read_pose3d(p_rev)
            self.assertEqual(e['names'], pk.LANDMARKS[::-1])
            self.assertEqual(int(e['src'][0, e['names'].index('left_hip')]), 1)


def take_metres(c, p):
    return np.linalg.norm(syn.skeleton()[pk.IDX[c]] - syn.skeleton()[pk.IDX[p]])


class TestCompletion(unittest.TestCase):
    def setUp(self):
        self.K, self.cams = syn.body_scene()
        self.X = syn.skeleton(elbow=0.6)

    def ray_case(self, cam, child, parent):
        R, t = self.cams[cam]
        uv = pk.project(self.K, R, t, self.X[[pk.IDX[child]]])[0][0]
        C, d = pk.pixel_ray(self.K, R, t, uv)
        P = self.X[pk.IDX[parent]]
        r = np.linalg.norm(self.X[pk.IDX[child]] - P)
        return C, d, P, r, self.X[pk.IDX[child]]

    def test_ray_sphere_has_the_true_point_as_a_root(self):
        for cam in ('camA', 'camB'):
            for child, parent in (('left_wrist', 'left_elbow'), ('left_elbow', 'left_shoulder'),
                                  ('right_knee', 'right_hip')):
                C, d, P, r, truth = self.ray_case(cam, child, parent)
                (s1, s2), hit = pk.ray_sphere(C, d, P, r)
                self.assertTrue(hit)
                self.assertLessEqual(s1, s2)
                roots = [C + s * d for s in (s1, s2)]
                for q in roots:
                    self.assertAlmostEqual(np.linalg.norm(q - P), r, places=9)
                self.assertLess(min(np.linalg.norm(q - truth) for q in roots), 1e-9)
        # a sphere the ray misses: the closest approach, flagged
        (s1, s2), hit = pk.ray_sphere(np.zeros(3), np.array([1.0, 0, 0]), np.array([2.0, 1.0, 0]), 0.5)
        self.assertFalse(hit)
        self.assertEqual((s1, s2), (2.0, 2.0))

    def test_choose_root_by_continuity_and_by_direction(self):
        C, d, P, r, truth = self.ray_case('camA', 'left_wrist', 'left_elbow')
        (s1, s2), _ = pk.ray_sphere(C, d, P, r)
        near, far = C + s1 * d, C + s2 * d
        other = far if np.linalg.norm(near - truth) < 1e-9 else near
        self.assertGreater(np.linalg.norm(other - truth), 0.02)
        for want in (truth, other):                       # whichever root the joint was near a frame ago
            pick, how = pk.choose_root([near, far], P, prev=want + np.array([0.01, -0.005, 0.0]))
            self.assertEqual(how, 'continuity')
            np.testing.assert_allclose(pick, want, atol=1e-9)
        for want in (truth, other):                       # no history: MediaPipe's own 3D direction decides
            noisy_dir = (want - P) + np.array([0.02, 0.0, -0.02])
            pick, how = pk.choose_root([near, far], P, direction=noisy_dir)
            self.assertEqual(how, 'direction')
            np.testing.assert_allclose(pick, want, atol=1e-9)
        # just after the joint was seen by both cameras, continuity outranks direction
        pick, how = pk.choose_root([near, far], P, prev=truth, direction=other - P)
        np.testing.assert_allclose(pick, truth, atol=1e-9)
        # long after (not anchored): a clear direction wins over continuity, which then only breaks ties
        pick, how = pk.choose_root([near, far], P, prev=other, direction=truth - P, anchored=False)
        self.assertEqual(how, 'direction')
        np.testing.assert_allclose(pick, truth, atol=1e-9)
        sideways = np.cross(near - P, far - P)            # equally (un)like both roots
        pick, how = pk.choose_root([near, far], P, prev=other, direction=sideways, anchored=False)
        self.assertEqual(how, 'continuity')
        np.testing.assert_allclose(pick, other, atol=1e-9)
        pick, how = pk.choose_root([near, far], P)
        self.assertEqual(how, 'nearer_camera')
        np.testing.assert_allclose(pick, near)

    def test_complete_frame_fills_a_one_view_arm(self):
        X = self.X.copy()
        missing = [pk.IDX[n] for n in ('left_elbow', 'left_wrist', 'left_pinky', 'left_index', 'left_thumb')]
        Xs, src = X.copy(), np.full(pk.N_LM, pk.SRC_TWO)
        conf, err = np.full(pk.N_LM, 0.9), np.full(pk.N_LM, 1.0)
        Xs[missing], src[missing], conf[missing], err[missing] = np.nan, -1, np.nan, np.nan
        views, world = {}, {}
        for cam, (R, t) in self.cams.items():
            xy = pk.project(self.K, R, t, X)[0]
            vis = np.full(pk.N_LM, 0.95)
            if cam == 'camB':
                vis[missing] = 0.1                        # camB doesn't see the left arm
            views[cam] = (xy, vis, np.full(pk.N_LM, 0.95))
            world[cam] = syn.world_landmarks(X, R)
        lengths = {(c, p): np.linalg.norm(X[c] - X[p]) for c, p in pk.TREE_IDX}
        Ks = {c: self.K for c in self.cams}
        n = pk.complete_frame(Xs, src, conf, err, views, Ks, self.cams, lengths, prev=None, world=world)
        self.assertEqual(n, len(missing))
        np.testing.assert_allclose(Xs[missing], X[missing], atol=1e-6)
        self.assertTrue(np.all(src[missing] == pk.SRC_ONE))
        self.assertTrue(np.all((conf[missing] > 0) & (conf[missing] <= 1)))
        # a joint no camera sees well stays missing; neither does anything happen with both views present
        Xs2, src2 = Xs.copy(), src.copy()
        Xs2[missing], src2[missing] = np.nan, -1
        views['camA'][1][missing] = 0.1
        self.assertEqual(pk.complete_frame(Xs2, src2, conf.copy(), err.copy(), views, Ks, self.cams, lengths), 0)
        self.assertTrue(np.isnan(Xs2[missing]).all())

    def test_place_one_view(self):
        lengths = {(c, p): np.linalg.norm(self.X[c] - self.X[p]) for c, p in pk.TREE_IDX}
        hip = (self.X[pk.IDX['left_hip']] + self.X[pk.IDX['right_hip']]) / 2
        vis = np.full(pk.N_LM, 0.9)
        for cam, (R, t) in self.cams.items():
            xy = pk.project(self.K, R, t, self.X)[0]
            W = syn.world_landmarks(self.X, R)
            torso = [pk.IDX[n] for n in pk.GROUPS['torso']]
            for prev in (None, self.X + 0.002):           # roots from MediaPipe's directions, or from continuity
                Xw, conf = pk.place_one_view(xy, vis, vis, W, self.K, R, t, lengths, hip, prev)
                self.assertLess(np.abs(Xw[torso] - self.X[torso]).max(), 1e-4, cam)
                # with history, a root pair closer than the history's 2 mm offset may go either way
                self.assertLess(np.abs(Xw - self.X).max(), 1e-3 if prev is None else 5e-3, cam)
                np.testing.assert_allclose(pk.project(self.K, R, t, Xw)[0], xy, atol=1e-6)
                self.assertTrue(np.all((conf > 0) & (conf <= 1)))
            # an expected mid-hip 10 cm off along the ray: the whole person slides along the rays, and every
            # joint still projects onto its 2D landmark
            C = pk.camera_centre(R, t)
            Xw, _ = pk.place_one_view(xy, vis, vis, W, self.K, R, t, lengths, hip + 0.1 * (hip - C) /
                                      np.linalg.norm(hip - C), self.X)
            np.testing.assert_allclose(pk.project(self.K, R, t, Xw)[0], xy, atol=1e-6)
            self.assertAlmostEqual(np.linalg.norm((Xw[23] + Xw[24]) / 2 - hip), 0.1, delta=0.01)
            self.assertAlmostEqual(np.linalg.norm(Xw[23] - Xw[24]), lengths[(23, 24)], places=6)
            self.assertIsNone(pk.place_one_view(xy, vis, vis, W, self.K, R, t, lengths, None))
            low = vis.copy()
            low[pk.IDX['left_hip']] = 0.1                 # needs both hips
            self.assertIsNone(pk.place_one_view(xy, low, vis, W, self.K, R, t, lengths, hip))

    def test_root_hints(self):
        t = np.arange(100) / 24.0
        anchors = np.full((100, 3), np.nan)
        anchors[10] = (0, 0, 1.0)
        anchors[30] = (1.0, 0, 1.0)                       # 20 frames = 0.83 s apart: bridged
        anchors[90] = (5.0, 0, 1.0)                       # 60 frames = 2.5 s after: not bridged
        hint, away = pk.root_hints(t, anchors, 0.5, 2.0)
        np.testing.assert_allclose(hint[20], (0.5, 0, 1.0))
        self.assertAlmostEqual(away[20], 10 / 24)
        np.testing.assert_allclose(hint[10], anchors[10])
        self.assertEqual(away[10], 0.0)
        np.testing.assert_allclose(hint[40], anchors[30])  # 10 frames after the last of a run: held
        self.assertTrue(np.isnan(hint[60]).all())         # 1.25 s from either side: no hint
        self.assertEqual(away[60], np.inf)
        np.testing.assert_allclose(hint[80], anchors[90])
        np.testing.assert_allclose(hint[0], anchors[10])  # before the first: 10 frames
        self.assertTrue(np.isnan(pk.root_hints(t, np.full((100, 3), np.nan), 0.5, 2.0)[0]).all())

    def test_link_lengths_measured_or_typical(self):
        n = 8
        X = np.repeat(self.X[None], n, axis=0)
        ok = np.ones((n, pk.N_LM), bool)
        ok[:, pk.IDX['left_wrist']] = False
        ok[:4, pk.IDX['left_wrist']] = True               # 4 frames: not enough
        lengths, src = pk.link_lengths(X, ok, body_scale=1.1)
        key = (pk.IDX['left_elbow'], pk.IDX['left_shoulder'])
        self.assertEqual(src[key], 'measured')
        self.assertAlmostEqual(lengths[key], take_metres('left_elbow', 'left_shoulder'))
        key = (pk.IDX['left_wrist'], pk.IDX['left_elbow'])
        self.assertEqual(src[key], 'typical')
        self.assertAlmostEqual(lengths[key], 0.25 * 1.1)
        self.assertAlmostEqual(pk.typical_link('right_wrist', 'right_elbow'), 0.25)
        self.assertAlmostEqual(pk.typical_link('right_hip', 'left_hip'), 0.26)
        self.assertAlmostEqual(pk.typical_link('mouth_right', 'nose'), 0.05)
        self.assertTrue(all(pk.typical_link(pk.LANDMARKS[c], pk.LANDMARKS[p]) for c, p in pk.TREE_IDX))

    def test_fill_gaps(self):
        t = np.arange(40) / 24.0
        X = np.zeros((40, pk.N_LM, 3))
        X[:, :, 0] = t[:, None]                           # x = t: linear, so interpolation is exact
        src = np.full((40, pk.N_LM), pk.SRC_TWO)
        conf = np.full((40, pk.N_LM), 0.8)
        X[5:10, 3], src[5:10, 3], conf[5:10, 3] = np.nan, -1, np.nan       # 6 intervals = 0.25 s
        X[15:30, 4], src[15:30, 4], conf[15:30, 4] = np.nan, -1, np.nan    # 0.67 s
        X[35:, 5], src[35:, 5] = np.nan, -1                                # open-ended: never filled
        Xa, sa, ca = X.copy(), src.copy(), conf.copy()
        self.assertEqual(pk.fill_gaps(t, Xa, sa, ca, 0.3), 5)
        np.testing.assert_allclose(Xa[5:10, 3, 0], t[5:10])
        self.assertTrue(np.all(sa[5:10, 3] == pk.SRC_FILLED))
        self.assertTrue(np.all((ca[5:10, 3] > 0) & (ca[5:10, 3] < 0.4)))
        self.assertTrue(np.isnan(Xa[15:30, 4]).all())
        self.assertTrue(np.isnan(Xa[35:, 5]).all())
        Xb, sb, cb = X.copy(), src.copy(), conf.copy()
        self.assertEqual(pk.fill_gaps(t, Xb, sb, cb, 1.0), 5 + 15)
        self.assertEqual(pk.fill_gaps(t, X.copy(), src.copy(), conf.copy(), 0), 0)
        self.assertEqual(pk.fill_gaps(t, X.copy(), src.copy(), conf.copy(), 0.2), 0)

    def test_coverage_and_bone_jitter(self):
        n = 10
        src = np.full((n, pk.N_LM), pk.SRC_TWO)
        src[:5, pk.IDX['left_elbow']] = pk.SRC_ONE
        src[5:7, pk.IDX['left_elbow']] = pk.SRC_FILLED
        src[7:, pk.IDX['left_elbow']] = -1
        person = np.ones(n, bool)
        person[-1] = False
        cov = pk.coverage(src, person)
        self.assertEqual(cov['person_frames'], 9)
        e = cov['joints']['left_elbow']
        self.assertEqual((e['two_view'], e['one_view'], e['filled']), (0.0, 55.6, 22.2))
        self.assertEqual(e['total'], 77.8)
        self.assertEqual(set(cov['groups']), {'head', 'torso', 'left_arm', 'right_arm', 'left_leg', 'right_leg'})
        self.assertEqual(cov['groups']['torso']['two_view'], 100.0)
        self.assertEqual(cov['groups']['left_arm']['one_view'], 11.1)       # 5 of 9 frames x 1 of 5 joints
        X = np.repeat(self.X[None], n, axis=0)
        X[::2, pk.IDX['left_wrist']] += np.array([0, 0, 0.05])
        jit = pk.bone_jitter(X, np.ones((n, pk.N_LM), bool))
        self.assertEqual(jit['right_forearm']['cv'], 0.0)
        self.assertGreater(jit['left_forearm']['cv'], 0.05)
        self.assertAlmostEqual(jit['right_upper_arm']['median_m'], round(take_metres('right_elbow', 'right_shoulder'), 3))


def synthetic_tracks(n=96, fps=24.0):
    """Two cameras watching a drifting person who moves an arm, with: camB losing the left arm (frames 10-29),
    nobody seen for 5 frames (40-44), and camB losing the person (60-69)."""
    K, cams = syn.body_scene()
    t = np.arange(n) / fps
    truth = np.stack([syn.skeleton(centre=(0.3 + 0.05 * ti, 0.3 - 0.03 * ti, 0.9),     # drifting steadily
                                   elbow=0.4 + 0.3 * math.sin(2 * math.pi * 0.7 * ti)) for ti in t])
    arm = [pk.IDX[n_] for n_ in ('left_elbow', 'left_wrist', 'left_pinky', 'left_index', 'left_thumb')]
    tracks = {}
    for cam, (R, tt) in cams.items():
        xy = np.stack([pk.project(K, R, tt, X)[0] for X in truth])
        world = np.stack([syn.world_landmarks(X, R) for X in truth])
        vis = np.full((n, pk.N_LM), 0.95)
        pres = np.full((n, pk.N_LM), 0.95)
        gone = np.zeros(n, bool)
        gone[40:45] = True
        if cam == 'camB':
            vis[10:30, arm] = 0.1
            gone[60:70] = True
        else:
            vis[:, pk.IDX['right_knee']] = 0.6           # a joint camA is only fairly sure of
        xy[gone], world[gone], vis[gone], pres[gone] = np.nan, np.nan, 0, 0
        tracks[cam] = {'t_ns': np.round(t * 1e9).astype(np.int64), 'xy': xy, 'vis': vis, 'pres': pres,
                       'world': world, 'detected': ~gone, 'w': syn.W, 'h': syn.H}
    Kf = {c: K for c in cams}
    dist = {c: np.zeros(5) for c in cams}
    return tracks, Kf, cams, dist, truth, arm


class Quiet:
    def progress(self, *a, **k):
        pass

    def send(self, *a, **k):
        pass


def rows_to_arrays(rows):
    n = len(rows)
    X = np.full((n, pk.N_LM, 3), np.nan)
    src = np.full((n, pk.N_LM), -1)
    for i, r in enumerate(rows):
        for k in range(pk.N_LM):
            v = r[3 + 6 * k: 9 + 6 * k]
            if v[0] != '':
                X[i, k] = [float(x) for x in v[:3]]
                src[i, k] = int(v[4])
    return X, src


class TestBuild3D(unittest.TestCase):
    """pose_worker.build_3d on synthetic tracks (no OpenCV needed: no lens distortion)."""

    def run_build(self, **over):
        # returns positions as written to pose3d.csv (0.1 mm)
        tracks, Kf, poses, dist, truth, arm = synthetic_tracks()
        s = pose_settings.clean({'smoothing': 'off', **over})
        rows, stats = pose_worker.build_3d(tracks, Kf, poses, dist, 24.0, s, Quiet())
        self.assertTrue(all(len(r) == len(pk.POSE3D_HEAD) for r in rows))
        X, src = rows_to_arrays(rows)
        return X, src, stats, truth, arm

    def test_settings_switch_the_steps(self):
        X, src, stats, truth, arm = self.run_build(single_view=False, max_gap_s=0)
        self.assertTrue(np.all(src[10:30][:, arm] == -1))
        self.assertTrue(np.all(src[40:45] == -1))
        self.assertTrue(np.all(src[60:70] == -1))
        self.assertTrue(set(np.unique(src)) <= {-1, pk.SRC_TWO})
        self.assertEqual(stats['person_frames'], {'both': 81, 'only_camA': 10, 'only_camB': 0, 'neither': 5})
        ok = src == pk.SRC_TWO
        self.assertLess(np.abs(X[ok] - truth[ok]).max(), 1e-4)       # the CSV keeps 0.1 mm

        X, src, stats, truth, arm = self.run_build(single_view=True, max_gap_s=0)
        self.assertTrue(np.all(src[10:30][:, arm] == pk.SRC_ONE))
        # continuity picks the right root (a thumb ray nearly grazing its sphere costs a few mm)
        self.assertLess(np.abs(X[10:30][:, arm] - truth[10:30][:, arm]).max(), 0.01)
        self.assertTrue(np.all(src[60:70] == pk.SRC_ONE))                               # whole person from camA
        torso = [pk.IDX[n] for n in pk.GROUPS['torso']]
        self.assertLess(np.abs(X[60:70][:, torso] - truth[60:70][:, torso]).max(), 1e-3)   # mid-hip from 59, 70
        body = [k for k, nm in enumerate(pk.LANDMARKS) if not nm.endswith(('pinky', 'index', 'thumb'))]
        self.assertLess(np.abs(X[60:70][:, body] - truth[60:70][:, body]).max(), 0.005)
        # finger points hang 5-9 cm off the wrist and their rays can graze the sphere: the roots nearly meet
        self.assertLess(np.abs(X[60:70] - truth[60:70]).max(), 0.02)
        self.assertEqual(stats['completion']['whole_person_frames'], 10)
        self.assertTrue(np.all(src[40:45] == -1))
        self.assertEqual(stats['coverage_3d_pct']['joints']['left_elbow']['one_view'], round(100 * 30 / 91, 1))

        X, src, stats, truth, arm = self.run_build(single_view=True, max_gap_s=0.3)
        self.assertTrue(np.all(src[40:45] == pk.SRC_FILLED))
        self.assertLess(np.abs(X[40:45] - truth[40:45]).max(), 0.02)
        self.assertEqual(stats['completion']['filled_points'], 5 * pk.N_LM)
        X, src, *_ = self.run_build(max_gap_s=0.2)
        self.assertTrue(np.all(src[40:45] == -1))

    def test_gate_and_visibility_thresholds(self):
        knee = pk.IDX['right_knee']
        _, src, *_ = self.run_build(single_view=False, max_gap_s=0, visibility_min=0.5)
        self.assertTrue(np.all(src[:40, knee] == pk.SRC_TWO))
        _, src, *_ = self.run_build(single_view=False, max_gap_s=0, visibility_min=0.7)
        self.assertTrue(np.all(src[:, knee] == -1))      # camA's 0.6 is below the bar
        self.assertTrue(np.all(src[:40, pk.IDX['left_knee']] == pk.SRC_TWO))
        _, _, stats, *_ = self.run_build(reproj_gate_pct=0.5)
        self.assertAlmostEqual(stats['reproj_gate_px'], round(0.005 * syn.H, 1))

    def test_smoothing_setting_is_applied(self):
        X0, *_ = self.run_build(single_view=False, max_gap_s=0)
        X1, src, stats, truth, _ = self.run_build(single_view=False, max_gap_s=0, smoothing='high')
        ok = src == pk.SRC_TWO
        self.assertGreater(np.abs(X1[ok] - X0[ok]).max(), 1e-4)
        self.assertIn('left_forearm', stats['bone_jitter'])


class TestSettings(unittest.TestCase):
    def args(self, td, **kw):
        models = Path(td) / 'models'
        models.mkdir(exist_ok=True)
        for m in kw.pop('models', ('full', 'heavy')):
            (models / f'pose_landmarker_{m}.task').write_bytes(b'')
        return argparse.Namespace(calibration=str(td), models=str(models), settings=kw.get('settings'),
                                  model=kw.get('model'))

    def test_file_then_overrides_then_model(self):
        with tempfile.TemporaryDirectory() as td:
            warnings = []
            s = pose_worker.load_settings(self.args(td), warnings)
            self.assertEqual(s, pose_settings.clean({}))
            pose_settings.save(td, {'detection_conf': 0.3, 'max_gap_s': 0.5, 'offline_model': 'heavy'})
            over = Path(td) / 'over.json'
            over.write_text(json.dumps({'max_gap_s': 0.1, 'contrast_boost': True, 'visibility_min': 7, 'bogus': 1}))
            s = pose_worker.load_settings(self.args(td, settings=over, model='full'), warnings)
            self.assertEqual((s['detection_conf'], s['max_gap_s'], s['contrast_boost']), (0.3, 0.1, True))
            self.assertEqual(s['offline_model'], 'full')
            self.assertNotIn('bogus', s)
            self.assertLessEqual(s['visibility_min'], 1.0)          # clamped by pose_settings
            self.assertEqual(warnings, [])
            over.write_text('[1, 2]')
            s = pose_worker.load_settings(self.args(td, settings=over), warnings)
            self.assertEqual(s['max_gap_s'], 0.5)
            self.assertIn('ignored', warnings[-1])

    def test_missing_model_falls_back_to_full(self):
        with tempfile.TemporaryDirectory() as td:
            warnings = []
            s = pose_worker.load_settings(self.args(td, models=('full',), model='heavy'), warnings)
            self.assertEqual(s['offline_model'], 'full')
            self.assertIn('heavy', warnings[0])


@unittest.skipUnless(POSE_PY.exists(), 'needs .venv-pose (setup.sh)')
class TestInPoseVenv(unittest.TestCase):
    def test_opencv_and_mediapipe_cases(self):
        r = subprocess.run([str(POSE_PY), '-B', '-m', 'unittest', 'tests.posecv_cases'], cwd=str(HERE),
                           capture_output=True, text=True, timeout=900)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])


if __name__ == '__main__':
    unittest.main()
