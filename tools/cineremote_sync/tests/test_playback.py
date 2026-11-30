"""Playback endpoints (playback.py): take id checks, the file allow-list, HTTP Range, the pressure index and
records against load_take, pose3d.bin's layout, the summary, the 3D scene and the mat registration. Data API only
(no browser): a client does exactly what the tests do."""
import http.client
import json
import math
import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

import load_take
import playback
import session_server
from playback import HttpError, Playback, parse_range
from session_server import Capture, Orchestrator, make_handler

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder
NAMES = ['nose', 'left_eye_inner', 'left_eye']                    # a short pose3d.csv is enough


def m_line(values, rows=18, cols=64, stamp=None):
    line = f'M,{rows},{cols},3137,' + ','.join(map(str, values))
    return line + (',seq={},t_us={},scan_us={}'.format(*stamp) if stamp else '')


def write_pose3d(folder, with_src=False):
    """5 rows; landmark 1 is missing in row 2. with_src: the worker 1.1+ columns too (src cycles 2, 1, 0; in the
    one-camera rows err_px is empty, as the worker writes it)."""
    keys = ('x', 'y', 'z', 'err_px') + (('src', 'conf') if with_src else ())
    head = ['t_ns', 'frame_camA', 'frame_camB'] + [f'{n}_{k}' for n in NAMES for k in keys]
    rows = []
    for i in range(5):
        row = [str(i * 41_666_667), str(i), str(i)]
        for j, _ in enumerate(NAMES):
            if i == 2 and j == 1:
                row += [''] * len(keys)
                continue
            src = (2, 1, 0)[(i + j) % 3]
            row += [f'{0.1 * i:.4f}', f'{j:.4f}', '1.5000', '' if with_src and src == 1 else '3.25']
            if with_src:
                row += [str(src), f'{0.9 - 0.1 * src:.3f}']
        rows.append(row)
    (folder / 'pose3d.csv').write_text(','.join(head) + '\n' + '\n'.join(','.join(r) for r in rows) + '\n')


def make_take(root, with_pose=True, with_video=True):
    """A real take folder written by Capture: 10 frames, HR, room, a marker; plus clip / pose / cameras.json."""
    cap = Capture(root, demo=True, hr_name='STRAP TEST')
    cap.handle_line(m_line([0] * 1152))
    cap.hr_link('connected', 'TEST')
    ok, msg = cap.start('test')
    assert ok, msg
    anchor = cap._take.anchor_mono_ns
    for i in range(10):          # board clock = take clock + 5 s; each frame arrives 1 ms after its scan ended
        t = (i + 1) * 70_000_000
        cap.handle_line(m_line([(i * 31 + k) % 3300 for k in range(1152)],
                               stamp=(i + 1, 5_000_000 + (t - 67_000_000) // 1000, 66_000)), anchor + t)
    cap.handle_line('K,300000000,5300500', anchor + 301_000_000)       # a clock ping's answer
    rr = round(820 * 1024 / 1000)
    cap.hr_notification(bytes([0x10, 72]) + rr.to_bytes(2, 'little'), anchor + 300_000_000)
    cap.hr_notification(bytes([0x00, 74]), anchor + 600_000_000)
    cap.handle_line('T,22.5', anchor + 400_000_000)
    cap.handle_line('H,41.0', anchor + 400_100_000)
    cap.mark('tap', 'test')
    ok, folder = cap.stop('test')
    folder = Path(folder)
    m = json.loads((folder / 'take.json').read_text())
    take_id = m['take_id']
    anchor_s = m['clock']['anchor_unix_ns'] / 1e9
    if with_video:
        m['cameras']['camA'].update(enabled=True, status='recorded', phone_start={'unix_s': anchor_s + 0.25},
                                    device={'name': 'Phone A', 'key': 'k', 'host': 'h', 'port': 1, 'model': None,
                                            'simulated': True})
        (folder / f'{take_id}_camA.mov').write_bytes(os.urandom(300_000))
        (folder / 'take.json').write_text(json.dumps(m))
    if with_pose:
        write_pose3d(folder)
        cams = {'tag': {'size_m': 0.14}, 'world': {'tag_id': 0, 'definition': 'origin at tag 0'},
                'cameras': {'camA': {'width': 1214, 'height': 2160, 'fps': 24.0, 'frames': 100, 'display_rotation_deg': -90,
                                     'intrinsics': {'fx': 1400.0, 'fy': 1400.0, 'cx': 607, 'cy': 1080},
                                     'extrinsics': {'R_world_to_cam': [[1, 0, 0], [0, -1, 0], [0, 0, -1]],
                                                    'position_m': [0, 0, 2.5]},
                                     'time': {'clip_start_unix_s': anchor_s + 0.3}}},
                'tags_world': {'0': {'R': [[1, 0, 0], [0, 1, 0], [0, 0, 1]], 'centre_m': [0, 0, 0]},
                               '1': {'R': [[0, -1, 0], [1, 0, 0], [0, 0, 1]], 'centre_m': [1.0, 0.5, 0]}}}
        (folder / 'cameras.json').write_text(json.dumps(cams))
    return folder, take_id


class TestRange(unittest.TestCase):
    def test_parse(self):
        self.assertIsNone(parse_range(None, 1000))
        self.assertEqual(parse_range('bytes=0-99', 1000), (0, 99))
        self.assertEqual(parse_range('bytes=900-', 1000), (900, 999))
        self.assertEqual(parse_range('bytes=-50', 1000), (950, 999))
        self.assertEqual(parse_range('bytes=-5000', 1000), (0, 999))
        self.assertEqual(parse_range('bytes=990-5000', 1000), (990, 999))          # clamped
        for bad in ('bytes=0-1,5-9', 'bytes=abc', 'items=0-1', 'bytes=1000-', 'bytes=5-2', 'bytes=-0', 'bytes=-'):
            with self.assertRaises(HttpError, msg=bad) as cm:
                parse_range(bad, 1000)
            self.assertEqual(cm.exception.code, 416)


class TestPlaybackHTTP(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name) / 'sessions'
        self.root.mkdir()
        self.here = Path(self.td.name) / 'tool'
        (self.here / 'calibration').mkdir(parents=True)
        self.folder, self.take_id = make_take(self.root)
        cap = Capture(self.root, demo=True)
        orch = Orchestrator(cap, None)
        self.ml_runs = Path(self.td.name) / 'ml_runs'
        orch.extensions.append(Playback(cap.output, self.here, ml_runs=self.ml_runs))
        handler = make_handler(cap, orch)
        handler.log_message = lambda *a: None
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.td.cleanup()

    def get(self, path, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request('GET', path, headers=headers or {})
        r = c.getresponse()
        body = r.read()
        hdr = dict(r.getheaders())
        c.close()
        return r.status, hdr, body

    def url(self, rest, take=None):
        return f'/api/playback/{take or self.take_id}/{rest}'

    def test_model_predictions_are_listed_and_served(self):
        import struct
        run = self.ml_runs / '20261127-120000_test' / 'predictions'
        run.mkdir(parents=True)
        data = struct.pack('<8sII', b'MDEPRD1\0', 2, 1) + struct.pack('<2d', 0.1, 0.2) + struct.pack('<6f', *range(6)) \
            + struct.pack('<2f', 50.0, 120.0)
        (run / f'{self.take_id}.bin').write_bytes(data)
        (run / f'{self.take_id}.json').write_text(json.dumps({'run': '20261127-120000_test', 'in_training': False,
            'joints': ['nose'], 'frames': 2, 'metrics': {'mpjpe_mm': 85.0}, 'created_at': '2026-11-27T12:00:00',
            'off_mat_s': [[0.3, 1.2]]}))
        (run / 'OTHER_TAKE.json').write_text('{}')
        code, _, body = self.get(self.url('summary'))
        preds = json.loads(body)['predictions']
        self.assertEqual([(p['run'], p['mpjpe_mm'], p['in_training']) for p in preds], [('20261127-120000_test', 85.0, False)])
        self.assertEqual(preds[0]['off_mat_s'], [[0.3, 1.2]])          # where the model makes no prediction by design
        code, _, got = self.get(preds[0]['url'])
        self.assertEqual((code, got), (200, data))
        for bad in ('../sessions/' + self.take_id + '/take.json', '20261127-120000_test/predictions/OTHER_TAKE.bin',
                    '20261127-120000_test/../../x/predictions/' + self.take_id + '.bin', ''):
            self.assertEqual(self.get(self.url('prediction') + '?id=' + bad)[0], 404, bad)

    def test_summary(self):
        code, _, body = self.get(self.url('summary'))
        self.assertEqual(code, 200, body)
        s = json.loads(body)
        self.assertEqual(s['take_id'], self.take_id)
        self.assertEqual(s['pressure']['count'], 10)
        self.assertEqual((s['pressure']['rows'], s['pressure']['cols'], s['pressure']['record_bytes']), (18, 64, 2328))
        self.assertEqual(len(s['hr']), 2)
        self.assertEqual(s['hr'][0]['bpm'], 72)
        self.assertAlmostEqual(s['hr'][0]['rr_ms'][0], 820, delta=1)
        self.assertEqual(s['env'][0]['temp_c'], 22.5)
        self.assertIn('marker', [e['event'] for e in s['events']])
        self.assertEqual(s['pose3d']['landmarks'], NAMES)
        a = next(v for v in s['videos'] if v['slot'] == 'camA')
        self.assertTrue(a['present'])
        self.assertAlmostEqual(a['start_t_s'], 0.3, places=3)          # cameras.json time wins over phone_start
        self.assertEqual(a['start_source'], 'cameras.json')
        self.assertEqual(a['display_rotation_deg'], -90)
        self.assertEqual([c['name'] for c in s['scene']['cameras']], ['camA'])
        self.assertEqual([t['id'] for t in s['scene']['tags']], [0, 1])
        self.assertEqual(s['scene']['tags'][1]['size_m'], 0.14)
        self.assertIsNone(s['scene']['mat'])

    def test_mat_registration_in_the_scene(self):
        (self.here / 'calibration' / 'mat.json').write_text(json.dumps({
            'tag_id': 1, 'rows': 18, 'cols': 64,
            'corners_m': {'r1c1': [0.1, 0, 0], 'r1c64': [0.1, 1.9, 0], 'r18c64': [1.0, 1.9, 0], 'r18c1': [1.0, 0, 0]}}))
        s = json.loads(self.get(self.url('summary'))[2])
        mat = s['scene']['mat']
        # tag 1: rotated 90° about z, at (1.0, 0.5, 0): (x, y) -> (1.0 - y, 0.5 + x)
        self.assertEqual(mat['corners'][0], [1.0, 0.6, 0.0])
        self.assertEqual(mat['corners'][1], [-0.9, 0.6, 0.0])
        (self.here / 'calibration' / 'mat.json').write_text(json.dumps({'tag_id': 7, 'corners_m': {}}))
        s = json.loads(self.get(self.url('summary'))[2])
        self.assertIsNone(s['scene']['mat'])
        self.assertTrue(any('mat.json' in w for w in s['warnings']))

    def test_pose3d_bin_layout(self):
        code, hdr, body = self.get(self.url('pose3d.bin'))
        self.assertEqual(code, 200)
        self.assertEqual(body[:8], b'MDEP3D2\0')
        n, m = struct.unpack_from('<II', body, 8)
        self.assertEqual((n, m), (5, len(NAMES)))
        t = struct.unpack_from(f'<{n}d', body, 16)
        xyz = struct.unpack_from(f'<{n * m * 3}f', body, 16 + 8 * n)
        err = struct.unpack_from(f'<{n * m}f', body, 16 + 8 * n + 12 * n * m)
        src = body[16 + 8 * n + 16 * n * m:16 + 8 * n + 17 * n * m]
        conf = struct.unpack_from(f'<{n * m}f', body, 16 + 8 * n + 17 * n * m)
        self.assertEqual(len(body), 16 + 8 * n + 21 * n * m)
        self.assertEqual(set(src), {255})                       # this file has no _src column: unknown
        self.assertTrue(all(math.isnan(c) for c in conf))
        ref = load_take.read_pose3d(self.folder / 'pose3d.csv')
        for i in range(n):
            self.assertAlmostEqual(t[i], ref['t_s'][i], places=6)
            for j in range(m):
                for k in range(3):
                    a, b = xyz[(i * m + j) * 3 + k], ref['xyz'][i, j, k]
                    self.assertTrue(math.isnan(a) if math.isnan(b) else abs(a - b) < 1e-5)
        self.assertTrue(math.isnan(err[2 * m + 1]))
        self.assertAlmostEqual(err[0], 3.25)

    def test_pose3d_bin_with_source_and_confidence(self):
        write_pose3d(self.folder, with_src=True)
        code, hdr, body = self.get(self.url('pose3d.bin'))
        self.assertEqual(code, 200)
        n, m = struct.unpack_from('<II', body, 8)
        self.assertEqual(len(body), 16 + 8 * n + 21 * n * m)
        src = body[16 + 8 * n + 16 * n * m:16 + 8 * n + 17 * n * m]
        conf = struct.unpack_from(f'<{n * m}f', body, 16 + 8 * n + 17 * n * m)
        err = struct.unpack_from(f'<{n * m}f', body, 16 + 8 * n + 12 * n * m)
        ref = load_take.read_pose3d(self.folder / 'pose3d.csv')
        for i in range(n):
            for j in range(m):
                k = i * m + j
                if i == 2 and j == 1:                              # no point: unknown source, no confidence
                    self.assertEqual(src[k], 255)
                    self.assertTrue(math.isnan(conf[k]))
                    continue
                self.assertEqual(src[k], (2, 1, 0)[(i + j) % 3])
                self.assertEqual(src[k], ref['src'][i, j])
                self.assertAlmostEqual(conf[k], 0.9 - 0.1 * src[k], places=5)
                self.assertEqual(math.isnan(err[k]), src[k] == 1)  # one camera: no reprojection error

    def test_pressure_index_and_ranged_records(self):
        code, _, idx = self.get(self.url('pressure_index.bin'))
        self.assertEqual(code, 200)
        t = struct.unpack(f'<{len(idx) // 8}d', idx)
        take = load_take.load_take(self.folder)
        self.assertEqual([round(x * 1e9) for x in t], take.t_sample_ns.tolist())    # sample times, not arrivals
        self.assertEqual(set(take.time_quality), {'precise'})
        rec = 2328
        for i in (0, 5, 9):                                           # what the client does: one record by Range
            code, hdr, body = self.get(self.url('file/pressure.bin'), {'Range': f'bytes={i * rec}-{(i + 1) * rec - 1}'})
            self.assertEqual(code, 206)
            self.assertEqual(hdr['Content-Range'], f'bytes {i * rec}-{(i + 1) * rec - 1}/{10 * rec}')
            self.assertEqual(int(hdr['Content-Length']), rec)
            t_ns, = struct.unpack_from('<q', body, 0)
            vals = struct.unpack_from('<1152H', body, 8)
            self.assertEqual(t_ns, int(take.t_ns[i]))
            self.assertEqual(list(vals), take.pressure[i].reshape(-1).tolist())

    def test_file_endpoint_range_and_allow_list(self):
        name = f'{self.take_id}_camA.mov'
        data = (self.folder / name).read_bytes()
        code, hdr, body = self.get(self.url(f'file/{name}'))
        self.assertEqual((code, body), (200, data))
        self.assertEqual(hdr['Content-Type'], 'video/mp4')
        self.assertEqual(hdr['Accept-Ranges'], 'bytes')
        self.assertEqual(hdr['Cache-Control'], 'no-store')
        code, hdr, body = self.get(self.url(f'file/{name}'), {'Range': 'bytes=1000-1999'})
        self.assertEqual((code, body), (206, data[1000:2000]))
        code, hdr, body = self.get(self.url(f'file/{name}'), {'Range': 'bytes=-100'})
        self.assertEqual((code, body), (206, data[-100:]))
        code, hdr, body = self.get(self.url(f'file/{name}'), {'Range': 'bytes=299990-400000'})
        self.assertEqual((code, body), (206, data[299990:]))
        for bad in (f'bytes={len(data)}-', 'bytes=0-1,4-5', 'bytes=x'):
            code, hdr, _ = self.get(self.url(f'file/{name}'), {'Range': bad})
            self.assertEqual(code, 416, bad)
            self.assertEqual(hdr['Content-Range'], f'bytes */{len(data)}')
        for not_allowed in ('take.json', 'events.csv', 'hr.csv', '..%2Ftake.json', '..%2F..%2Fetc%2Fpasswd',
                            'pressure.bin.tmp', f'{self.take_id}_camA.mov.part', 'cameras.json', 'pose3d.csv'):
            code, _, _ = self.get(self.url(f'file/{not_allowed}'))
            self.assertEqual(code, 404, not_allowed)

    def test_take_id_checks(self):
        (self.root / 'NOT_A_DIR').write_text('x')
        (self.root / 'EMPTY_DIR').mkdir()
        outside = Path(self.td.name) / 'elsewhere'
        outside.mkdir()
        (outside / 'take.json').write_text('{}')
        (self.root / 'LINKED').symlink_to(outside, target_is_directory=True)
        for tid, want in (('..', 400), ('%2E%2E', 400), ('.', 400), ('a%20b', 400), ('x%2Fy', 400),
                          ('T9999_none', 404), ('NOT_A_DIR', 404), ('EMPTY_DIR', 404), ('LINKED', 404)):
            code, _, _ = self.get(f'/api/playback/{tid}/summary')
            self.assertEqual(code, want, tid)
        code, _, _ = self.get(self.url('nothing_here'))
        self.assertEqual(code, 404)

    def test_take_without_pose_or_videos(self):
        folder, take_id = make_take(self.root, with_pose=False, with_video=False)
        s = json.loads(self.get(f'/api/playback/{take_id}/summary')[2])
        self.assertIsNone(s['pose3d'])
        self.assertIsNone(s['scene'])
        self.assertEqual(s['videos'], [])
        self.assertEqual(self.get(f'/api/playback/{take_id}/pose3d.bin')[0], 404)
        self.assertEqual(self.get(f'/api/playback/{take_id}/pressure_index.bin')[0], 200)

    def test_status_is_quiet(self):
        self.assertIsNone(Playback(self.root, self.here).status())
        self.assertIsNone(playback.create(type('A', (), {'no_playback': True})(), None, None, None, self.here))


if __name__ == '__main__':
    unittest.main()
