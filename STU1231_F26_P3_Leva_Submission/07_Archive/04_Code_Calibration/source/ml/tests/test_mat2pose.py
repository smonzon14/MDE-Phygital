"""mat2pose on synthetic takes written by the real recorder (Capture), so the take format is the real one.

A synthetic person lies along the mat; their hips slide back and forth along the columns, and the pressure
image is a blob under the hips. A model must learn the hips' position from the blob.

    cd ml && .venv/bin/python -m unittest discover -s tests
"""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ML = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ML))

from mat2pose import augment, clean, contact, dataset, metrics, skeleton, takes  # noqa: E402

import session_server  # noqa: E402  (tools/cineremote_sync, on sys.path through mat2pose.takes)
from session_server import Capture  # noqa: E402

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False

ROWS, COLS = 18, 64
WIDTH, HEIGHT = 1.92, 0.90            # the synthetic mat: 3 cm x 5 cm cells
TEMPLATE = {                          # joint offsets from the hips' centre (x along the mat, y across, z up)
    'nose': (0.75, 0.0, 0.10), 'left_shoulder': (0.55, -0.18, 0.08), 'right_shoulder': (0.55, 0.18, 0.08),
    'left_elbow': (0.30, -0.25, 0.06), 'right_elbow': (0.30, 0.25, 0.06), 'left_wrist': (0.05, -0.25, 0.05),
    'right_wrist': (0.05, 0.25, 0.05), 'left_hip': (0.0, -0.10, 0.08), 'right_hip': (0.0, 0.10, 0.08),
    'left_knee': (-0.45, -0.10, 0.07), 'right_knee': (-0.45, 0.10, 0.07), 'left_ankle': (-0.85, -0.10, 0.05),
    'right_ankle': (-0.85, 0.10, 0.05), 'left_heel': (-0.90, -0.10, 0.04), 'right_heel': (-0.90, 0.10, 0.04),
    'left_foot_index': (-0.95, -0.10, 0.10), 'right_foot_index': (-0.95, 0.10, 0.10)}


def hips_x(t_s, phase=0.0):
    return 0.96 + 0.3 * math.sin(2 * math.pi * t_s / 8.0 + phase)


def blob(hx):
    c = np.arange(COLS) * (WIDTH / COLS) + WIDTH / COLS / 2
    r = np.arange(ROWS) * (HEIGHT / ROWS) + HEIGHT / ROWS / 2
    img = 500 * np.exp(-((c[None, :] - hx) ** 2) / (2 * 0.12 ** 2) - ((r[:, None] - 0.45) ** 2) / (2 * 0.12 ** 2))
    return np.round(img).astype(int).clip(0, 3100)


def blanket():
    """What the mat shows with nobody on it: a few lightly pressed cells (a blanket) and one fold short."""
    img = np.zeros((ROWS, COLS), dtype=int)
    img[2, 10:24] = 160
    img[9, 40] = 3050
    return img


def make_take(root, seconds=40.0, subject=None, phase=0.0, gap_at_s=None, registered=False, off_mat_s=None,
              partial_s=None, gap_frames=1):
    """A take folder with mat frames (board-stamped), clock pings, pose3d.csv, and optionally cameras.json +
    a mat registration putting the mat frame on the tag frame. off_mat_s=(a, b): between a and b s the person is
    off the mat (only blanket() on it; the cameras still see them). partial_s=(a, b): between a and b s the cameras
    lose both legs (a partial skeleton, under data.min_joint_fraction). gap_at_s: the board skips gap_frames frames
    there. Returns the folder."""
    cap = Capture(root, demo=True)
    cap.accept_frame({'rows': ROWS, 'cols': COLS, 'values': [0] * (ROWS * COLS), 'saturation_mv': 3165,
                      'units': 'mV', 'tag': 'S', 'board': (1, 1, 1)})
    assert cap.start('test', subject=subject)[0]
    anchor = cap._take.anchor_mono_ns
    boot = 5_000_000                                  # board clock = take clock + 5 s
    period, scan = 65_300_000, 64_600_000
    t, seq = 0, 0
    while t < seconds * 1e9:
        seq += 1
        if gap_at_s is not None and 0 <= t - (gap_at_s * 1e9 - period / 2) < gap_frames * period:
            t += period                               # the board skipped this one
            continue
        hx = hips_x((t + scan / 2) / 1e9, phase)
        off = off_mat_s is not None and off_mat_s[0] <= (t + scan / 2) / 1e9 < off_mat_s[1]
        frame = {'rows': ROWS, 'cols': COLS, 'values': (blanket() if off else blob(hx)).ravel().tolist(), 'saturation_mv': 3165,
                 'units': 'mV', 'tag': 'S', 'board': (seq, boot + t // 1000, scan // 1000)}
        cap.accept_frame(frame, anchor + t + scan + 2_000_000)
        if seq % 15 == 0:
            cap.handle_line(f'K,{t + scan},{boot + (t + scan) // 1000 + 500}', anchor + t + scan + 1_000_000)
        t += period
    ok, folder = cap.stop('test')
    folder = Path(folder)
    names = list(TEMPLATE)
    head = ['t_ns', 'frame_camA', 'frame_camB'] + [f'{n}_{k}' for n in names for k in ('x', 'y', 'z', 'err_px', 'src', 'conf')]
    lines = [','.join(head)]
    for k in range(int(seconds * 24)):
        tk = int(k * 1e9 / 24)
        hx = hips_x(tk / 1e9, phase)
        row = [str(tk), str(k), str(k)]
        legs_lost = partial_s is not None and partial_s[0] <= tk / 1e9 < partial_s[1]
        for n in names:
            dx, dy, dz = TEMPLATE[n]
            if legs_lost and any(p in n for p in ('knee', 'ankle', 'heel', 'foot')):
                row += ['', '', '', '', '', '']
                continue
            row += [f'{hx + dx:.4f}', f'{0.45 + dy:.4f}', f'{dz:.4f}', '2.0', '2', '0.9']
        lines.append(','.join(row))
    (folder / 'pose3d.csv').write_text('\n'.join(lines) + '\n')
    if registered:
        (folder / 'cameras.json').write_text(json.dumps({'tags_world': {'1': {'R': [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                                                                             'centre_m': [0, 0, 0]}}}))
    return folder


def write_registration(calib):
    calib.mkdir(parents=True, exist_ok=True)
    (calib / 'mat.json').write_text(json.dumps({'tag_id': 1, 'rows': ROWS, 'cols': COLS, 'corners_m': {
        'r1c1': [0, 0, 0], 'r1c64': [WIDTH, 0, 0], 'r18c64': [WIDTH, HEIGHT, 0], 'r18c1': [0, HEIGHT, 0]}}))


def write_fitted_mat(folder, dx=0.0, dy=0.0, dz=0.0, yaw_deg=0.0):
    """The take's own mat.json (as matfit writes it): the calibration mat turned yaw_deg about its r1c1 corner (in
    the bed plane) and moved by (dx, dy, dz)."""
    a = np.radians(yaw_deg)
    rot = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    base = {'r1c1': [0, 0, 0], 'r1c64': [WIDTH, 0, 0], 'r18c64': [WIDTH, HEIGHT, 0], 'r18c1': [0, HEIGHT, 0]}
    corners = {k: (rot @ np.array(v, dtype=float) + [dx, dy, dz]).tolist() for k, v in base.items()}
    (Path(folder) / 'mat.json').write_text(json.dumps({'tag_id': 1, 'corners_m': corners, 'source': 'fit'}))


class Pairing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_targets_at_scan_middle_and_windows_skip_board_gaps(self):
        folder = make_take(self.root / 'sessions', seconds=12, gap_at_s=6.0)
        td = takes.load(folder, {'data': {'calibration': str(self.root / 'none')}})
        self.assertEqual(td.frame, 'world')
        self.assertIsNone(td.geometry)
        # the target is the hips' position at the middle of each frame's scan
        hip = td.joints.index('left_hip')
        expect = np.array([hips_x(t / 1e9) for t in td.t_mid_ns])
        good = td.target_w[:, hip] > 0
        np.testing.assert_allclose(td.target_xyz[good, hip, 0], expect[good], atol=0.004)
        # no window spans the frame the board skipped
        gap = int(np.argmax(np.diff(td.run_start) > 0)) + 1
        self.assertGreater(gap, 0)
        for i, start in dataset.sample_index(td, 9, 'last', 1, 0.8):
            self.assertFalse(start < gap <= i, (start, i, gap))
        # a window with future frames: 8 before the target, 4 after, and still never across the gap
        self.assertEqual(dataset.window_shape(13, 4), (8, 4))
        self.assertEqual(dataset.window_shape(9, 'center'), (4, 4))
        self.assertEqual(dataset.window_shape(9, 'last'), (8, 0))
        with self.assertRaises(ValueError):
            dataset.window_shape(9, 9)
        ahead = dataset.sample_index(td, 13, 4, 1, 0.8)
        self.assertTrue(ahead)
        for i, start in ahead:
            self.assertEqual(i - start, 8)
            self.assertFalse(start < gap <= i + 4, (start, i, gap))

    def test_short_board_skips_are_bridged_with_stand_ins(self):
        folder = make_take(self.root / 'sessions', seconds=12, gap_at_s=4.0, gap_frames=2)
        base = {'calibration': str(self.root / 'none')}
        plain = takes.load(folder, {'data': base})
        self.assertFalse(plain.filled.any())
        self.assertGreater(plain.run_start.max(), 0)              # without bridging the skip ends the run
        td = takes.load(folder, {'data': dict(base, bridge_frames=2)})
        self.assertEqual(td.n, plain.n + 2)
        k = np.flatnonzero(td.filled)
        self.assertEqual(len(k), 2)
        self.assertEqual(k[1], k[0] + 1)
        for j in k:                                                # a stand-in repeats the last frame the board sent
            np.testing.assert_array_equal(td.frames[j], td.frames[k[0] - 1])
        steps = np.diff(td.t_mid_ns)                               # ... timed evenly across the gap
        self.assertLess(np.abs(steps - np.median(steps)).max(), 2e6)
        self.assertTrue((td.run_start == 0).all())                 # one run: windows span the skip
        hip = td.joints.index('left_hip')
        np.testing.assert_allclose(td.target_xyz[k, hip, 0], [hips_x(t / 1e9) for t in td.t_mid_ns[k]], atol=0.004)
        self.assertTrue(any(start < k[0] <= i + 4 for i, start in dataset.sample_index(td, 13, 4, 1, 0.8)))
        # a skip longer than bridge_frames still ends the run
        one = takes.load(folder, {'data': dict(base, bridge_frames=1)})
        self.assertEqual(one.n, plain.n)
        self.assertFalse(one.filled.any())
        np.testing.assert_array_equal(one.run_start, plain.run_start)
        # the validation tail keeps the marks
        fit, val = dataset.holdout_val([td], 0.5)
        self.assertEqual(len(fit[0].filled) + len(val[0].filled), td.n)
        self.assertEqual(int(fit[0].filled.sum() + val[0].filled.sum()), 2)

    def test_training_can_keep_partial_skeletons(self):
        folder = make_take(self.root / 'sessions', seconds=14, partial_s=(5.0, 9.0))
        cfg = {'data': {'calibration': str(self.root / 'none'), 'train_min_joint_fraction': 0.3}}
        td = takes.load(folder, cfg)
        scored = dataset.WindowDataset([td], cfg, train=False)
        trained = dataset.WindowDataset([td], cfg, train=True)
        partial = lambda ds: [(td.target_w[i] > 0).mean() < 0.8 for _, i, _ in ds.items]
        self.assertFalse(any(partial(scored)))                     # validation / test: full skeletons only
        self.assertGreater(sum(partial(trained)), 40)              # training: partial ones too
        self.assertEqual(len(trained), len(scored) + sum(partial(trained)))
        item = trained[partial(trained).index(True)]
        self.assertTrue((item['w'] == 0).any())                    # the missing joints carry no weight
        self.assertTrue((item['w'] > 0).any())

    def test_mat_frame_from_the_registration(self):
        calib = self.root / 'calibration'
        write_registration(calib)
        folder = make_take(self.root / 'sessions', seconds=6, registered=True)
        td = takes.load(folder, {'data': {'calibration': str(calib)}})
        self.assertEqual(td.frame, 'mat')
        self.assertAlmostEqual(td.geometry.pitch_x, WIDTH / COLS)
        self.assertAlmostEqual(td.geometry.pitch_y, HEIGHT / ROWS)
        np.testing.assert_allclose(td.mat.to_mat(td.target_xyz[:3]), td.target_xyz[:3], atol=1e-6)   # identity
        # a take's own mat.json (e.g. fitted) wins, and the tag frame still knows where the mat is
        shifted = {'r1c1': [0.05, 0, 0], 'r1c64': [WIDTH + 0.05, 0, 0], 'r18c64': [WIDTH + 0.05, HEIGHT, 0],
                   'r18c1': [0.05, HEIGHT, 0]}
        (folder / 'mat.json').write_text(json.dumps({'tag_id': 1, 'corners_m': shifted, 'source': 'fit'}))
        tag = takes.load(folder, {'data': {'calibration': str(calib), 'frame': 'tag:1'}})
        mat = takes.load(folder, {'data': {'calibration': str(calib), 'frame': 'mat'}})
        self.assertEqual(tag.frame, 'tag:1')
        np.testing.assert_allclose(tag.mat.origin, [0.05, 0, 0], atol=1e-9)
        good = np.isfinite(mat.target_xyz).all(-1)
        np.testing.assert_allclose(tag.mat.to_mat(tag.target_xyz)[good], mat.target_xyz[good], atol=1e-5)

    def test_mat_align_moves_takes_in_the_bed_plane_only(self):
        calib = self.root / 'calibration'
        write_registration(calib)
        a = make_take(self.root / 'sessions', seconds=6, registered=True)
        b = make_take(self.root / 'sessions', seconds=6, registered=True, phase=1.0)
        write_fitted_mat(a, dx=0.04, dy=0.02, dz=0.03, yaw_deg=3.0)     # slid, raised and turned a little
        write_fitted_mat(b, dx=-0.04, dy=-0.02, dz=-0.03, yaw_deg=-3.0)
        cfg = {'data': {'calibration': str(calib), 'frame': 'tag:1'}}
        ta, tb = takes.load(a, cfg), takes.load(b, cfg)
        ref = takes.mat_reference([ta, tb])
        np.testing.assert_allclose(ref['up'], [0, 0, 1], atol=1e-9)
        np.testing.assert_allclose(ref['origin'], [0, 0, 0], atol=1e-9)
        self.assertAlmostEqual(ref['height'], 0.0)
        half = takes.align_to_mat(ta, ref)                               # defaults: half along, all across
        self.assertEqual((half.frame, ta.frame), ('tag:1+mat', 'tag:1'))
        # half of the 4 cm along the bed stays (seen from the take's own axes, turned 3 degrees), none of the 2 cm
        # across; the fit's 3 cm height is not followed
        c, s3 = np.cos(np.radians(3.0)), np.sin(np.radians(3.0))
        np.testing.assert_allclose(half.mat.origin, [0.02 * c, -0.02 * s3, 0.03], atol=1e-6)
        np.testing.assert_allclose(half.mat.R[0], [1, 0, 0], atol=1e-6)  # x follows the take's fitted turn
        full = takes.align_to_mat(ta, ref, along=1.0)
        np.testing.assert_allclose(full.mat.origin, [0.0, 0.0, 0.03], atol=1e-6)
        # the same skeleton in the world, and the original take is untouched
        good = np.isfinite(ta.target_xyz).all(-1)
        np.testing.assert_allclose(half.to_world(half.target_xyz)[good], ta.to_world(ta.target_xyz)[good], atol=1e-5)
        np.testing.assert_allclose(ta.mat.origin, [0.04, 0.02, 0.03], atol=1e-9)
        with self.assertRaisesRegex(ValueError, 'tag frame'):
            takes.mat_reference([takes.load(a, {'data': {'calibration': str(calib), 'frame': 'mat'}})])
        self.assertIsNone(takes.mat_align_settings({'data': {'mat_align': None}}))
        self.assertEqual(takes.mat_align_settings({'data': {'mat_align': {'along': 0.25}}}), {'along': 0.25, 'across': 1.0})

    def test_tag_frame_is_the_skeleton_relative_to_one_tag(self):
        folder = make_take(self.root / 'sessions', seconds=4)
        # tag 1 turned 90 degrees about z and moved: world = R p + c
        R = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]
        (folder / 'cameras.json').write_text(json.dumps({'tags_world': {'1': {'R': R, 'centre_m': [1.0, 2.0, 0.0]}}}))
        cfg = {'data': {'frame': 'tag:1', 'calibration': str(self.root / 'none')}}
        td = takes.load(folder, cfg)
        world = takes.load(folder, {'data': {'calibration': str(self.root / 'none')}})
        self.assertEqual((td.frame, world.frame), ('tag:1', 'world'))
        expect = (world.pose_xyz - np.array([1.0, 2.0, 0.0])) @ np.array(R, dtype=float)
        np.testing.assert_allclose(td.pose_xyz, expect, atol=1e-5)
        np.testing.assert_allclose(td.to_world(td.pose_xyz), world.pose_xyz, atol=1e-5)   # and back, for playback
        (folder / 'cameras.json').write_text(json.dumps({'tags_world': {'2': {'R': R, 'centre_m': [0, 0, 0]}}}))
        with self.assertRaisesRegex(ValueError, 'never saw tag 1'):
            takes.load(folder, cfg)

    def test_subject_split_needs_labels(self):
        a = make_take(self.root / 's', seconds=4, subject='A')
        b = make_take(self.root / 's', seconds=4, subject=None)
        cfg = {'data': {'calibration': str(self.root / 'none')}}
        tds = [takes.load(a, cfg), takes.load(b, cfg)]
        self.assertEqual(tds[0].subject, 'A')
        with self.assertRaisesRegex(ValueError, 'no subject'):
            dataset.split_takes(tds, 'subject', ['A'])


    def test_height_and_weight_from_subjects_json(self):
        a = make_take(self.root / 's', seconds=4, subject='Ana')
        b = make_take(self.root / 's', seconds=4, subject='Ben')
        (self.root / 's' / 'subjects.json').write_text(json.dumps({
            '_note': 'personal data', ' ana ': {'height_cm': 180, 'weight_kg': 85}, 'Ben': {'height_cm': 160, 'weight_kg': None}}))
        cfg = {'data': {'calibration': str(self.root / 'none')}}
        ana, ben = takes.load(a, cfg), takes.load(b, cfg)
        self.assertEqual(ana.body, {'height_cm': 180.0, 'weight_kg': 85.0})      # name matched without case / spaces
        both = dict(cfg, model={'body': ['height', 'weight']})
        with self.assertRaisesRegex(ValueError, 'missing for: Ben'):
            dataset.WindowDataset([ana, ben], both)
        self.assertEqual(len(dataset.WindowDataset([ana, ben], dict(cfg, model={'body': ['height']}))[0]['b']), 1)
        ds = dataset.WindowDataset([ana], both)
        np.testing.assert_allclose(ds[0]['b'], [1.0, 1.0])                       # (180 - 170) / 10, (85 - 70) / 15
        self.assertNotIn('b', dataset.WindowDataset([ana], cfg)[0])
        noisy = dataset.WindowDataset([ana], both, train=True, seed=1)
        bs = np.stack([noisy[k]['b'] for k in range(len(noisy))])
        self.assertGreater(bs[:, 0].std(), 0.1)                                   # jittered: sd 2 cm = 0.2
        np.testing.assert_allclose(bs.mean(0), [1.0, 1.0], atol=0.1)
        with self.assertRaisesRegex(ValueError, 'unknown'):
            dataset.WindowDataset([ana], dict(cfg, model={'body': ['age']}))
        (self.root / 's' / 'subjects.json').write_text(json.dumps({'Ana': {'height_cm': -1}}))
        with self.assertRaisesRegex(ValueError, 'positive number'):
            takes.load(a, cfg)


    def test_no_samples_once_the_person_has_left_the_mat(self):
        folder = make_take(self.root / 's', seconds=12, off_mat_s=(5.0, 9.0))
        td = takes.load(folder, {'data': {'calibration': str(self.root / 'none')}})
        on = contact.frame_contact(td.frames, contact.settings({}))
        t = td.t_mid_ns / 1e9
        np.testing.assert_array_equal(on, ~((t >= 5.0) & (t < 9.0)))       # blanket + fold short is not contact
        ds = dataset.WindowDataset([td], {'data': {'window': 9, 'target': 'last'}})
        self.assertGreater(ds.off_mat, 0)
        for _, i, start in ds.items:                                         # every window touches contact
            self.assertTrue(on[start:i + 1].any(), (start, i))
        frames = [i for _, i, _ in ds.items]
        self.assertTrue(any(5.0 <= t[i] < 5.6 for i in frames))              # it follows the person out for a window
        self.assertFalse(any(5.7 <= t[i] < 9.0 for i in frames))             # then stops
        free = dataset.WindowDataset([td], {'data': {'window': 9, 'target': 'last', 'contact': None}})
        self.assertEqual((free.off_mat, len(free)), (0, len(ds) + ds.off_mat))
        off = contact.off_intervals(t, dataset.take_contact(td, {'data': {'window': 9, 'target': 'last'}}))
        self.assertEqual(len(off), 1)
        self.assertAlmostEqual(off[0][0], 5.0 + 8 * 0.0653, delta=0.1)       # the 9th frame after contact ended
        self.assertAlmostEqual(off[0][1], 9.0, delta=0.1)
        # the default window (8 frames back, 4 ahead): follows the person out for 8 frames, and picks them up
        # again 4 frames before they touch the mat
        ds = dataset.WindowDataset([td], {})
        for _, i, start in ds.items:
            self.assertEqual(i - start, 8)
            self.assertTrue(on[start:start + 13].any(), (start, i))
        off = contact.off_intervals(t, dataset.take_contact(td, {}))
        self.assertEqual(len(off), 1)
        self.assertAlmostEqual(off[0][0], 5.0 + 8 * 0.0653, delta=0.1)
        self.assertAlmostEqual(off[0][1], 9.0 - 4 * 0.0653, delta=0.1)
        with self.assertRaisesRegex(ValueError, 'unknown'):
            contact.settings({'data': {'contact': {'cells': 3}}})

    def test_contact_starts_with_a_body_and_lasts_through_a_touch(self):
        s = contact.settings({})
        f = np.zeros((10, 18, 64), dtype=np.uint16)
        touch = (slice(0, 5), slice(0, 8))                                   # 40 cells, 20,000 mV: a hand
        for k in (0, 1, 3, 4, 7, 8):
            f[(k,) + touch] = 500
        f[2, 5:15, :20] = 500                                                # a body (200 more cells)
        f[6, 5:15, :20] = 500
        self.assertEqual(contact.frame_contact(f, dict(s, baseline_frames=0)).tolist(),
                         [False, False, True, True, True, False, True, True, True, False])
        self.assertEqual(contact.frame_touch(f, dict(s, baseline_frames=0)).tolist(),        # the model's gate
                         [True, True, True, True, True, False, True, True, True, False])
        gate = contact.Gate(dict(s, baseline_frames=0))                      # frame by frame, carried over
        self.assertEqual([gate.step(x) for x in f[:5]], [False, False, True, True, True])
        self.assertEqual(contact.frame_contact(f[3:5], s, gate).tolist(), [True, True])
        one = dict(s, start_cells=0, start_total_mv=0, baseline_frames=0)    # a single threshold: every touch counts
        self.assertEqual(contact.frame_contact(f, one).tolist(),
                         [True, True, True, True, True, False, True, True, True, False])

    def test_what_the_empty_bed_keeps_reading_is_not_contact(self):
        s = contact.settings({})
        rest = np.zeros((18, 64), dtype=np.uint16)
        rest[1:3, :18] = 300                                                 # 36 cells, 10,800 mV: the mat after people
        body = rest.copy()                                                   # have sat on its edge, nobody on it
        body[3:13, 10:40] = 600                                              # someone sits down
        left = rest.copy()
        left[2, 18:30] = 300                                                 # and leaves a little more when they get up
        f = np.stack([rest] * 40 + [body] * 30 + [left] * 40)
        touch, on = contact.frame_gates(f, s)
        self.assertEqual(on.tolist(), [False] * 40 + [True] * 30 + [False] * 40)
        self.assertEqual(touch.tolist(), [True] + [False] * 39 + [True] * 30 + [False] * 40)  # the very first frame
        stuck = contact.frame_contact(f, dict(s, baseline_frames=0, end_fraction=0))   # against zero, never ends
        self.assertTrue(stuck[70:].all())
        late = contact.frame_contact(f, dict(s, baseline_frames=0))          # or only once under 10% of the peak
        self.assertEqual(late.tolist(), [False] * 40 + [True] * 30 + [False] * 40)
        gate = contact.Gate(s)
        contact.frame_contact(f[:40], s, gate)
        self.assertEqual(gate.levels(rest), (0, 0.0))                        # the baseline is the empty bed's reading
        self.assertEqual(gate.levels(body)[0], 300)
        # someone lying still is never taken for the empty bed, even if contact never started (the stream began
        # with them on the mat, below the start thresholds)
        light = np.zeros((18, 64), dtype=np.uint16)
        light[3:13, 10:30] = 130                                             # 200 cells, 26,000 mV
        gate = contact.Gate(dict(s, start_cells=400))
        for _ in range(100):
            gate.step(light)
        self.assertEqual(gate.levels(light), (200, 26000.0))

    def test_what_a_person_leaves_is_the_empty_bed_and_a_still_touch_fades(self):
        s = dict(contact.settings({}), baseline_frames=10)
        empty = np.zeros((18, 64), dtype=np.uint16)
        body = empty.copy()
        body[5:15, 20:50] = 600                                              # 300 cells
        left = empty.copy()
        left[1:3, :20] = 300                                                 # 40 cells, 12,000 mV left when they get up
        hand = left.copy()
        hand[8:13, 40:48] = 300                                              # a hand beside it: 40 cells, 12,000 mV
        f = np.stack([empty] * 10 + [body] * 20 + [left] * 20 + [hand] * 15 + [left] * 5)
        touch, on = contact.frame_gates(f, s)
        self.assertEqual(on.tolist(), [False] * 10 + [True] * 20 + [False] * 40)
        self.assertEqual(touch.tolist(), [False] * 10 + [True] * 21 + [False] * 19       # what is left: gone at once
                         + [True] * 10 + [False] * 10)                                   # a hand: until it has been
                                                                                         # perfectly still 10 frames


class Layouts(unittest.TestCase):
    def test_takes_are_grouped_by_tag_layout(self):
        from types import SimpleNamespace as NS
        a = {'0': np.zeros(3), '1': np.array([0.7, 0.05, 0.0]), '2': np.array([0.3, -0.2, 0.1]), '3': np.array([0.6, 1.3, -0.9])}
        nudged = dict(a, **{'3': np.array([0.7, 1.45, -0.8])})                  # one tag moved on the mattress
        moved = {'0': np.zeros(3), '1': np.array([0.5, 0.3, 0.2]), '2': np.array([0.3, 0.75, 0.0])}
        other_world = {'2': np.zeros(3), '3': np.array([-0.2, -1.2, 1.4])}
        tds = [NS(frame='world', tags_world=t) for t in (a, nudged, moved, other_world)] + [NS(frame='mat', tags_world={})]
        self.assertEqual(takes.frame_groups(tds), [1, 1, 2, 3, 0])


class CleanAndAugment(unittest.TestCase):
    CIRCUIT = {'row_drive_v': 3.3, 'pulldown_ohms': 4700.0, 'row_ohms': 270.0}

    def test_short_pulls_its_column_down_and_reads_near_the_ceiling(self):
        v = np.array([0.0, 100.0, 400.0, 1000.0])
        out = augment.shunt(v, 0.0, self.CIRCUIT)
        self.assertEqual(out[0], 0.0)
        self.assertTrue(np.all(out[1:] < 0.1 * v[1:]))                  # a dead short: column ~0
        partial = augment.shunt(v, 50_000.0, self.CIRCUIT)               # a poor contact barely matters
        self.assertTrue(np.all(partial[1:] > 0.85 * v[1:]))
        self.assertAlmostEqual(augment.short_reading(0.0, self.CIRCUIT, 3165), 3300 * 4700 / 4970, delta=1)

    def test_fold_short_augmentation_matches_what_the_mat_shows(self):
        rng = np.random.default_rng(1)
        aug = augment.Augmenter({'augment': {k: {'p': 0.0} for k in augment.DEFAULTS} | {
            'fold_short': {'p': 1.0, 'cells': [1, 1], 'whole_window_p': 1.0, 'row_drop_p': 1.0}}},
            skeleton.BODY17, rng, circuit=self.CIRCUIT, saturation_mv=3165)
        x = np.full((3, ROWS, COLS), 300.0, dtype=np.float32)
        y, w = np.zeros((17, 3)), np.ones(17)
        out, _, _ = aug(x, y, w)
        r, c = np.unravel_index(np.argmax(out[0]), out[0].shape)
        self.assertGreater(out[0, r, c], 2800)
        self.assertLess(np.delete(out[0, :, c], r).max(), 300 * 0.5)    # its column pulled down
        self.assertLess(np.delete(out[0, r, :], c).max(), 300 * 0.31)   # and its row (as observed)
        mask = clean.suspect_mask(out, 1500, 'lines')
        self.assertEqual(mask[0, r].min(), 1.0)
        self.assertEqual(mask[0, :, c].min(), 1.0)
        self.assertEqual(mask[0].sum(), ROWS + COLS - 1)

    def test_mirror_twice_is_identity_and_swaps_left_right(self):
        g = takes.MatGeometry(ROWS, COLS, WIDTH, HEIGHT, np.eye(3), np.zeros(3))
        aug = augment.Augmenter({}, skeleton.BODY17, np.random.default_rng(0))
        x = np.random.default_rng(0).uniform(0, 500, (2, ROWS, COLS)).astype(np.float32)
        y = np.random.default_rng(1).uniform(0, 1, (17, 3)).astype(np.float32)
        w = np.arange(17, dtype=np.float32)
        x1, y1, w1 = aug.mirror(x.copy(), y.copy(), w.copy(), g, 'sides')
        li, ri = skeleton.BODY17.index('left_wrist'), skeleton.BODY17.index('right_wrist')
        self.assertAlmostEqual(y1[li, 1], HEIGHT - y[ri, 1], places=5)
        self.assertEqual(w1[li], w[ri])
        x2, y2, w2 = aug.mirror(x1, y1, w1, g, 'sides')
        np.testing.assert_allclose(x2, x)
        np.testing.assert_allclose(y2, y, atol=1e-6)

    def test_mirror_ends_in_a_tag_frame(self):
        # the mat seen from a tag frame: turned 90 degrees about z and moved, so mat x = frame y
        R = np.array([[0, 1, 0], [-1, 0, 0], [0, 0, 1]], dtype=float)        # rows: the mat's axes in the frame
        g = takes.MatGeometry(ROWS, COLS, WIDTH, HEIGHT, R, np.array([0.5, -1.0, 0.2]))
        off = {k: {'p': 0.0} for k in augment.DEFAULTS}
        aug = augment.Augmenter({'augment': dict(off, mirror={'p': 1.0, 'flips': ['ends']})}, skeleton.BODY17,
                                np.random.default_rng(0))
        x = np.zeros((2, ROWS, COLS), dtype=np.float32)
        x[:, 3, 5] = 400                                                     # pressure near the r1c1 end
        nose, lw, rw = (skeleton.BODY17.index(n) for n in ('nose', 'left_wrist', 'right_wrist'))
        ym = np.zeros((17, 3), dtype=np.float32)
        ym[nose] = [0.1, 0.2, 0.15]                                          # mat coordinates
        ym[lw], ym[rw] = [0.3, 0.1, 0.05], [0.4, 0.35, 0.05]
        y = g.from_mat(ym).astype(np.float32)
        w = np.ones(17, dtype=np.float32)
        x2, y2, w2 = aug(x, y, w, geometry=g)
        self.assertEqual(x2[0, 3, COLS - 1 - 5], 400)                        # columns reversed: head and foot swap
        back = g.to_mat(y2)
        np.testing.assert_allclose(back[nose], [WIDTH - 0.1, 0.2, 0.15], atol=1e-5)   # along the mat only
        np.testing.assert_allclose(back[lw], [WIDTH - 0.4, 0.35, 0.05], atol=1e-5)    # and left / right swapped
        with self.assertRaisesRegex(ValueError, 'ends'):
            aug.mirror(x, ym.copy(), w, g, 'diagonal')

    def test_shift_moves_the_skeleton_by_whole_cells(self):
        g = takes.MatGeometry(ROWS, COLS, WIDTH, HEIGHT, np.eye(3), np.zeros(3))
        aug = augment.Augmenter({'augment': {'shift': {'max_rows': 0, 'max_cols': 3}}}, skeleton.BODY17,
                                np.random.default_rng(3))
        x = np.zeros((1, ROWS, COLS), dtype=np.float32)
        x[0, 9, 30] = 500
        y = np.zeros((17, 3), dtype=np.float32)
        out, y2 = aug.shift(x, y, g)
        dc = int(np.argmax(out[0, 9])) - 30
        self.assertAlmostEqual(float(y2[0, 0]), dc * WIDTH / COLS, places=5)

    def test_clean_options(self):
        x = np.array([[[5.0, 100.0, 3050.0]]], dtype=np.float32)
        s = clean.settings({'clean': {'spike_mask': 'cells'}})
        out = clean.encode(x, s, 3165, self.CIRCUIT)
        self.assertEqual(out.shape, (2, 1, 3))
        self.assertEqual(out[0, 0, 0], 0.0)                              # under the 20 mV floor
        self.assertEqual(out[1, 0].tolist(), [0.0, 0.0, 1.0])            # the spike is flagged
        clipped = clean.encode(x, clean.settings({'clean': {'spikes': 'clip', 'spike_mask': 'none'}}), 3165,
                               self.CIRCUIT)
        self.assertAlmostEqual(float(clipped[0, 0, 2]), 1500 / 3165, places=5)


class Metrics(unittest.TestCase):
    def test_procrustes_ignores_rigid_motion(self):
        rng = np.random.default_rng(0)
        y = rng.normal(size=(5, 17, 3))
        th = 0.7
        R = np.array([[math.cos(th), -math.sin(th), 0], [math.sin(th), math.cos(th), 0], [0, 0, 1]])
        pred = y @ R.T + 0.3
        w = np.ones((5, 17))
        self.assertGreater(metrics.mpjpe(pred, y, w), 100)
        self.assertLess(metrics.pa_mpjpe(pred, y, w), 1e-6)


try:
    import torch  # noqa: F401
    HAVE_TORCH = True
except ImportError:
    HAVE_TORCH = False


@unittest.skipUnless(HAVE_TORCH, 'torch not installed (run ml/setup.sh)')
class Training(unittest.TestCase):
    def test_model_beats_the_mean_pose_on_a_held_out_take(self):
        from mat2pose import train
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calib = root / 'calibration'
            write_registration(calib)
            make_take(root / 'sessions', seconds=60, registered=True, subject='A')
            make_take(root / 'sessions', seconds=30, registered=True, subject='B', phase=1.3, off_mat_s=(20.0, 26.0),
                      partial_s=(5.0, 9.0))
            cfg = train.load_config(train.ML / 'configs' / 'cnn.json', [   # written for the CNN
                f'data.calibration="{calib}"', 'data.frame="mat"', 'train.epochs=6', 'train.device="cpu"', 'model.width=8',
                'model.hidden=64', 'train.patience=6',
                # the synthetic pressure is a round blob that says nothing about which end the head is at, so a
                # head-to-foot mirror would make the pose unknowable; across the sides it is symmetric
                'augment.mirror.flips=["sides"]'])
            tds = train.load_takes([root / 'sessions'], cfg)
            self.assertEqual({t.frame for t in tds}, {'mat'})
            tr, te = dataset.split_takes(tds, 'subject', ['B'])
            result = train.train_one(tr, te, cfg, root / 'run', log=lambda m: None)
            self.assertLess(result['test']['mpjpe_mm'], 0.5 * result['mean_pose_baseline']['mpjpe_mm'])
            self.assertTrue((root / 'run' / 'model.pt').exists())
            # predictions for playback: the test take, in its world frame, with per-frame errors
            import struct
            from mat2pose import predictions
            test_id = te[0].take_id
            meta = json.loads((root / 'run' / 'predictions' / f'{test_id}.json').read_text())
            self.assertFalse(meta['in_training'])
            # ... with the postures of the model's skeleton beside them (playback's model lane and labels)
            pst = json.loads((root / 'run' / 'predictions' / f'{test_id}.posture.json').read_text())
            self.assertEqual((pst['format'], pst['source']), ('mde-posture', 'model run'))
            self.assertTrue(pst['segments'])
            self.assertEqual(len(meta['off_mat_s']), 1)                        # B leaves the mat once
            # the take's score counts the same frames as the test (>= min_joint_fraction of the joints) ...
            self.assertAlmostEqual(meta['metrics']['mpjpe_mm'], result['test']['mpjpe_mm'], delta=0.2)
            self.assertEqual(meta['labels']['scored_frames'], result['test']['frames'])
            # ... but the frames where the cameras lost the legs (5-9 s) are predicted too
            self.assertGreater(meta['labels']['partial_frames'], 40)
            data = (root / 'run' / 'predictions' / f'{test_id}.bin').read_bytes()
            magic, n, j = struct.unpack_from('<8sII', data)
            self.assertEqual((magic, j), (predictions.MAGIC, 17))
            self.assertEqual(n, meta['labels']['scored_frames'] + meta['labels']['partial_frames']
                             + meta['labels']['unlabelled_frames'])
            t = np.frombuffer(data, '<f8', n, 16)
            err = np.frombuffer(data, '<f4', n, 16 + 8 * n + 12 * n * j)
            partial = (t >= 5.3) & (t < 8.7)
            self.assertTrue(partial.sum() > 40 and np.isfinite(err[partial]).all())   # error over the joints seen
            full = (t < 4.7) | (t >= 9.3)
            self.assertAlmostEqual(float(np.nanmean(err[full])), result['test']['mpjpe_mm'], delta=3.0)

    def test_voxel_model_trains_saves_and_reloads(self):
        from mat2pose import evaluate, train
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calib = root / 'calibration'
            write_registration(calib)
            make_take(root / 'sessions', seconds=40, registered=True, subject='A')
            make_take(root / 'sessions', seconds=20, registered=True, subject='B', phase=1.3)
            cfg = train.load_config(train.DEFAULT_CONFIG, [
                f'data.calibration="{calib}"', 'data.frame="tag:1"', 'train.epochs=8', 'train.device="cpu"',
                'model.name="voxel"', 'model.width=8', 'model.vol_channels=8', 'model.global_channels=8',
                'model.voxel_m=0.15', 'train.patience=8', 'augment.mirror.flips=["sides"]'])
            tds = train.load_takes([root / 'sessions'], cfg)
            tr, te = dataset.split_takes(tds, 'subject', ['B'])
            logs = []
            result = train.train_one(tr, te, cfg, root / 'run', log=logs.append)
            self.assertTrue(any(m.startswith('voxel volume') for m in logs), logs)
            self.assertLess(result['test']['mpjpe_mm'], result['mean_pose_baseline']['mpjpe_mm'])
            net, ck = evaluate.load_model(root / 'run' / 'model.pt', 'cpu')     # rebuilt from model_kwargs
            self.assertEqual(ck['model_kwargs']['voxel_m'], 0.15)
            ds = dataset.WindowDataset(te, cfg, train=False)
            pred, y, w = train.predict(net, ds, 'cpu')
            self.assertAlmostEqual(metrics.mpjpe(pred, y, w), result['test']['mpjpe_mm'], delta=0.2)

    def test_mat_align_trains_saves_and_evaluates(self):
        import contextlib, io
        from mat2pose import evaluate, train
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calib = root / 'calibration'
            write_registration(calib)
            a = make_take(root / 'sessions', seconds=30, registered=True, subject='A')
            b = make_take(root / 'sessions', seconds=15, registered=True, subject='B', phase=1.3)
            write_fitted_mat(a, dx=0.03, dy=0.01)
            write_fitted_mat(b, dx=-0.02, dy=-0.01, yaw_deg=2.0)
            cfg = train.load_config(train.ML / 'configs' / 'cnn.json', [   # written for the CNN
                f'data.calibration="{calib}"', 'data.frame="tag:1"', 'data.mat_align={}', 'train.epochs=2',
                'train.device="cpu"', 'model.width=8', 'model.hidden=64', 'augment.mirror.flips=["sides"]'])
            tds = train.load_takes([root / 'sessions'], cfg)
            tr, te = dataset.split_takes(tds, 'subject', ['B'])
            logs = []
            train.train_one(tr, te, cfg, root / 'run', log=logs.append)
            self.assertTrue(any(m.startswith('mat alignment: 0.5') for m in logs), logs)
            self.assertEqual({t.frame for t in tds}, {'tag:1'})                # the loaded takes are not changed
            import torch
            ck = torch.load(root / 'run' / 'model.pt', map_location='cpu', weights_only=False)
            self.assertEqual(ck['frame'], 'tag:1+mat')
            ref = ck['mat_align']['reference']                                # from the training take only
            np.testing.assert_allclose(ref['origin'], [0.03, 0.01, 0.0], atol=1e-6)
            # evaluate re-frames new takes with the saved reference (else its frame check would refuse them)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = evaluate.main([str(root / 'run' / 'model.pt'), '--sessions', str(root / 'sessions'),
                                      '--takes', te[0].take_id, '--device', 'cpu'])
            self.assertEqual(code, 0)
            self.assertIn('"mpjpe_mm"', out.getvalue())

    def test_hand_contact_output_and_joint_weights(self):
        from mat2pose import evaluate, posture, train
        for name, extra in (('cnn', ['model.hidden=64']),
                            ('voxel', ['model.vol_channels=8', 'model.global_channels=8', 'model.voxel_m=0.15'])):
            with self.subTest(model=name), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                calib = root / 'calibration'
                write_registration(calib)
                make_take(root / 'sessions', seconds=20, registered=True, subject='A')
                make_take(root / 'sessions', seconds=12, registered=True, subject='B', phase=1.3)
                cfg = train.load_config(train.DEFAULT_CONFIG, [
                    f'data.calibration="{calib}"', 'data.frame="mat"', 'train.epochs=3', 'train.device="cpu"',
                    f'model.name="{name}"', 'model.width=8', 'augment.mirror.flips=["sides"]',
                    'train.support_weight=0.5', 'train.joint_weights={"left_wrist": 2, "right_wrist": 2}'] + extra)
                tds = train.load_takes([root / 'sessions'], cfg)
                tr, te = dataset.split_takes(tds, 'subject', ['B'])
                logs = []
                result = train.train_one(tr, te, cfg, root / 'run', log=logs.append)
                self.assertIn('joint weights: left_wrist 2, right_wrist 2', logs)
                self.assertTrue(any(m.startswith('hand contact output: hand_left') for m in logs), logs)
                # the template's forearms lie flat on the mattress, hands never push: the output learns both
                sup = result['test']['support']
                self.assertEqual(list(sup), list(posture.SUPPORT))
                self.assertEqual((sup['forearm_left']['on_share'], sup['hand_left']['on_share']), (1.0, 0.0))
                self.assertGreater(sup['forearm_left']['frames'], 50)
                self.assertGreaterEqual(sup['forearm_left']['output']['recall'], 0.9)
                self.assertGreaterEqual(sup['hand_left']['output']['specificity'], 0.9)
                self.assertEqual(sup['forearm_left']['gate_on_skeleton']['tp'] + sup['forearm_left']['gate_on_skeleton']['fn'],
                                 sup['forearm_left']['frames'])
                # saved, reloaded with the output, and its probabilities written beside the playback predictions
                net, ck = evaluate.load_model(root / 'run' / 'model.pt', 'cpu')
                self.assertEqual((ck['support'], net.n_support), (list(posture.SUPPORT), 4))
                ds = dataset.WindowDataset(te, ck['config'])
                pred, y, w, s = train.predict_all(net, ds, 'cpu')
                self.assertEqual(s['p'].shape, (len(ds), 4))
                self.assertAlmostEqual(metrics.mpjpe(pred, y, w), result['test']['mpjpe_mm'], delta=0.2)
                test_id = te[0].take_id
                meta = json.loads((root / 'run' / 'predictions' / f'{test_id}.json').read_text())
                p = np.load(root / 'run' / 'predictions' / f'{test_id}.support.npy')
                self.assertEqual(p.shape, (meta['frames'], 4))
                self.assertTrue(((p >= 0) & (p <= 1)).all())
                self.assertTrue((root / 'run' / 'predictions' / f'{test_id}.posture.json').exists())
        with self.assertRaises(ValueError):
            train.joint_weight_vector({'joint_weights': {'left_hand': 2}}, list(TEMPLATE))

    def test_model_with_height_and_weight(self):
        from mat2pose import evaluate, train
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calib = root / 'calibration'
            write_registration(calib)
            make_take(root / 'sessions', seconds=20, registered=True, subject='A')
            make_take(root / 'sessions', seconds=12, registered=True, subject='B', phase=1.3)
            (root / 'sessions' / 'subjects.json').write_text(json.dumps({'A': {'height_cm': 175, 'weight_kg': 70},
                                                                         'B': {'height_cm': 160, 'weight_kg': 55}}))
            cfg = train.load_config(train.ML / 'configs' / 'cnn.json', [   # written for the CNN
                f'data.calibration="{calib}"', 'data.frame="mat"', 'train.epochs=2', 'train.device="cpu"', 'model.width=8',
                'model.hidden=32', 'model.body=["height", "weight"]'])
            tds = train.load_takes([root / 'sessions'], cfg)
            tr, te = dataset.split_takes(tds, 'subject', ['B'])
            result = train.train_one(tr, te, cfg, root / 'run', log=lambda m: None)
            self.assertIn('mpjpe_mm', result['test'])
            net, ck = evaluate.load_model(root / 'run' / 'model.pt', 'cpu')
            self.assertEqual((ck['body_features'], net.n_body), (['height', 'weight'], 2))
            self.assertNotIn('A', json.dumps(ck['body_features']))                # no one's measurements in the model file
            ds = dataset.WindowDataset(te, ck['config'])
            pred, y, w = train.predict(net, ds, 'cpu')
            self.assertAlmostEqual(metrics.mpjpe(pred, y, w), result['test']['mpjpe_mm'], delta=0.2)
            # a different height changes the prediction (the input is used)
            import torch
            it = ds[0]
            x = torch.from_numpy(it['x'][None])
            with torch.no_grad():
                p1 = net(x, torch.tensor([[-1.0, -1.0]]))
                p2 = net(x, torch.tensor([[1.0, 1.0]]))
            self.assertGreater(float((p1 - p2).abs().max()), 0.0)


if __name__ == '__main__':
    unittest.main()
