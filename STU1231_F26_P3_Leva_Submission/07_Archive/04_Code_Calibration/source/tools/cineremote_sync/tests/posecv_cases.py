"""Pose pipeline tests that need OpenCV / MediaPipe: run in .venv-pose by tests/test_pose.py
(.venv-pose/bin/python -B -m unittest tests.posecv_cases). Synthetic scenes only: no real clips."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'tests'))
import posekit as pk  # noqa: E402
import posesynth as syn  # noqa: E402
from pose_worker import tag_finder  # noqa: E402


class TestTagDetection(unittest.TestCase):
    def test_corner_order_matches_opencv(self):
        d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_25h9)
        img = np.full((400, 400), 255, np.uint8)
        img[130:270, 100:240] = cv2.aruco.generateImageMarker(d, 2, 140)
        found = tag_finder()(img)
        self.assertEqual(list(found), [2])
        np.testing.assert_allclose(found[2], [[100, 130], [240, 130], [240, 270], [100, 270]], atol=1.5)

    def test_rendered_scene_corners(self):
        K, cams, tags = syn.scene()
        for cam, (R, t) in cams.items():
            img = syn.render(K, R, t, tags)
            found = tag_finder()(img)
            truth = syn.tag_corners_px(K, R, t, tags)
            self.assertEqual(sorted(found), [0, 1, 2], cam)
            for tid in found:
                self.assertLess(np.abs(found[tid] - truth[tid]).max(), 1.5, (cam, tid))


class TestCalibration(unittest.TestCase):
    def test_recovers_the_camera_pair_and_focal_lengths(self):
        K, cams, tags = syn.scene(f=1500.0)
        obs = {}
        for cam, (R, t) in cams.items():
            obs[cam] = tag_finder()(syn.render(K, R, t, tags))
        X = syn.body_points()
        rng = np.random.default_rng(1)
        u = {c: pk.project(K, *cams[c], X)[0] + rng.normal(0, 1.0, (len(X), 2)) for c in cams}
        K_start = {c: K * np.array([[0.8, 0.8, 1], [0.8, 0.8, 1], [1, 1, 1]]) for c in cams}   # 20% off
        sol = pk.calibrate_two_view(obs, K_start, (u['camA'], u['camB']))
        self.assertEqual(sol['shared'], [0, 1, 2])
        self.assertEqual(sol['world_tag'], 0)
        for c in cams:
            self.assertLess(abs(sol['K'][c][0, 0] / 1500.0 - 1), 0.03, c)
            R, t = sol['cams'][c]
            Rg, tg = cams[c]
            self.assertLess(pk.rot_angle_deg(R @ Rg.T), 1.0, c)
            self.assertLess(np.linalg.norm(pk.camera_centre(R, t) - pk.camera_centre(Rg, tg)), 0.05, c)
        for v in sol['tags_check'].values():
            self.assertAlmostEqual(v['side_m'], 0.1, delta=0.005)
        self.assertLess(sol['body_median_px'], 1.5)

    def test_tag_states_pick_the_shared_rest_position(self):
        rng = np.random.default_rng(2)
        base = np.array([[100, 100], [140, 100], [140, 140], [100, 140]], float)
        times = np.arange(40) * 0.25
        corners = np.array([base + (0 if t < 5 else 20) + rng.normal(0, 0.3, (4, 2)) for t in times])
        st = pk.tag_states(times, corners)
        self.assertEqual(len(st), 2)
        states = {'camA': {0: st}, 'camB': {0: pk.tag_states(times[:15], corners[:15])}}
        chosen, notes = pk.choose_tag_states(states)
        self.assertLess(np.abs(chosen['camA'][0]['corners'] - base).max(), 1.0)     # the early position
        self.assertTrue(any('moved' in n for n in notes))


class TestContrastBoost(unittest.TestCase):
    def test_clahe_lifts_a_dim_flat_frame_and_keeps_colour(self):
        rng = np.random.default_rng(1)
        h, w = 240, 320
        base = np.linspace(40, 70, w)[None, :] + rng.normal(0, 3, (h, w))       # dim, low contrast
        bgr = np.clip(np.stack([base * 0.8, base, base * 1.2], axis=-1), 0, 255).astype(np.uint8)
        bgr[100:140, 120:200] += 12                                             # a faint shape
        orig = bgr.copy()

        def lum(img):
            return cv2.cvtColor(img, cv2.COLOR_BGR2LAB)[..., 0].astype(float)

        def shape_contrast(L):                    # the shape against the bands just above and below it
            return L[100:140, 120:200].mean() - np.r_[L[80:100, 120:200].ravel(), L[140:160, 120:200].ravel()].mean()

        L0 = lum(bgr)
        ab0 = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)[..., 1:].astype(int)
        got = {}
        for k in (2.0, 3.0):
            out = pk.clahe(bgr, k)
            self.assertEqual((out.shape, out.dtype), (bgr.shape, bgr.dtype))
            got[k] = shape_contrast(lum(out))
            ab = cv2.cvtColor(out, cv2.COLOR_BGR2LAB)[..., 1:].astype(int)
            self.assertLess(np.abs(ab - ab0).mean(), 3.0)                       # colours kept
        self.assertGreater(got[2.0], 2 * shape_contrast(L0))
        self.assertGreater(got[3.0], got[2.0])                                  # stronger = more
        self.assertTrue(np.array_equal(bgr, orig))                              # the input is not touched


class TestWorkerEndToEnd(unittest.TestCase):
    """pose_worker.py on a tiny synthetic take: tags, no person. Checks the protocol and the files."""

    def make_take(self, td):
        K, cams, tags = syn.scene()
        take = Path(td) / 'T9999_SYNTH'
        take.mkdir()
        start = 1_800_000_000.0
        cams_json = {'note': '', 'control': 'session_server.py'}
        for i, (slot, (R, t)) in enumerate(cams.items()):
            img = cv2.cvtColor(syn.render(K, R, t, tags), cv2.COLOR_GRAY2BGR)
            small = cv2.resize(img, (606, 1080), interpolation=cv2.INTER_AREA)
            path = take / f'T9999_SYNTH_{slot}.mp4'
            vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'mp4v'), 24.0, (small.shape[1], small.shape[0]))
            for _ in range(30):
                vw.write(small)
            vw.release()
            cams_json[slot] = {'file': path.name, 'enabled': True, 'status': 'recorded',
                               'device': {'name': f'Synthetic phone {i}'},
                               'phone_start': {'unix_s': start + 0.2 + 0.05 * i}, 'recorded_duration_s': 1.25}
        m = {'format': 'mde-take', 'take_id': 'T9999_SYNTH', 'clock': {'anchor_unix_ns': int(start * 1e9)},
             'cameras': cams_json}
        (take / 'take.json').write_text(json.dumps(m))
        return take

    def test_protocol_and_outputs(self):
        with tempfile.TemporaryDirectory() as td:
            take = self.make_take(td)
            before = hashlib.sha256((take / 'take.json').read_bytes()).hexdigest()
            over = Path(td) / 'settings.json'
            over.write_text(json.dumps({'offline_model': 'full', 'contrast_boost': True, 'contrast_strength': 3.0,
                                        'max_gap_s': 0.5, 'smoothing': 'high'}))
            r = subprocess.run([sys.executable, '-B', str(HERE / 'pose_worker.py'), '--take', str(take), '--overlay',
                                '--calibration', str(Path(td) / 'nocal'), '--settings', str(over)],
                               capture_output=True, text=True, timeout=300, cwd=str(HERE))
            lines = [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            self.assertEqual(lines[0]['event'], 'start')
            stages = lines[0]['stages']
            self.assertEqual(stages, ['pose2d_camA', 'pose2d_camB', 'calibration', 'triangulation'])
            done = [x for x in lines if x['event'] == 'stage_done']
            self.assertEqual([x['stage'] for x in done], stages)
            self.assertTrue(all(x['event'] in ('start', 'progress', 'stage_done', 'result') for x in lines))
            res = lines[-1]
            self.assertEqual(res['event'], 'result')
            self.assertTrue(res['ok'], res)
            cal = next(x for x in done if x['stage'] == 'calibration')
            self.assertTrue(cal['ok'], cal)
            self.assertEqual(cal['stats']['shared_tags'], [0, 1, 2])
            for f in ('pose2d_camA.csv', 'pose2d_camB.csv', 'cameras.json', 'pose3d.csv', 'overlay_camA.mp4',
                      'overlay_camB.mp4'):
                self.assertTrue((take / f).exists(), f)
                self.assertIn(f, res['pose']['files'])
            self.assertFalse(list(take.glob('*.tmp')))
            head = (take / 'pose2d_camA.csv').read_text().splitlines()[0].split(',')
            self.assertEqual(head, pk.POSE2D_HEAD)
            p2 = pk.read_pose2d(take / 'pose2d_camB.csv')
            self.assertEqual(len(p2['t_ns']), 30)
            self.assertLess(abs(int(p2['t_ns'][0]) - 250_000_000), 1000)  # phone start 0.25 s after the anchor
            cj = json.loads((take / 'cameras.json').read_text())
            self.assertEqual(cj['world']['tag_id'], 0)
            self.assertEqual(hashlib.sha256((take / 'take.json').read_bytes()).hexdigest(), before)
            self.assertIn(res['pose']['status'], ('done', 'partial'))
            used = res['pose']['settings']
            self.assertEqual((used['offline_model'], used['contrast_boost'], used['contrast_strength'],
                              used['max_gap_s'], used['smoothing']), ('full', True, 3.0, 0.5, 'high'))
            self.assertEqual(res['pose']['model'], 'pose_landmarker_full')
            p2stats = next(x for x in done if x['stage'] == 'pose2d_camA')['stats']
            self.assertEqual((p2stats['model'], p2stats['contrast_boost']), ('full', 3.0))
            head3 = (take / 'pose3d.csv').read_text().splitlines()[0].split(',')
            self.assertEqual(head3, pk.POSE3D_HEAD)
            tri = next(x for x in done if x['stage'] == 'triangulation')['stats']
            for k in ('coverage_3d_pct', 'bone_jitter', 'person_frames', 'completion'):
                self.assertIn(k, tri)

    def test_one_clip_skips_3d(self):
        with tempfile.TemporaryDirectory() as td:
            take = self.make_take(td)
            m = json.loads((take / 'take.json').read_text())
            m['cameras']['camB']['enabled'] = False
            (take / 'take.json').write_text(json.dumps(m))
            r = subprocess.run([sys.executable, '-B', str(HERE / 'pose_worker.py'), '--take', str(take),
                                '--model', 'full', '--calibration', str(Path(td) / 'nocal')],
                               capture_output=True, text=True, timeout=300, cwd=str(HERE))
            lines = [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
            done = {x['stage']: x for x in lines if x['event'] == 'stage_done'}
            self.assertEqual(list(done), ['pose2d_camA', 'calibration', 'triangulation'])
            self.assertTrue(done['calibration']['skipped'])
            self.assertTrue(done['triangulation']['skipped'])
            self.assertTrue(lines[-1]['ok'])
            self.assertEqual(lines[-1]['pose']['status'], 'partial')
            self.assertEqual(lines[-1]['pose']['settings']['offline_model'], 'full')       # --model wins


if __name__ == '__main__':
    unittest.main()
