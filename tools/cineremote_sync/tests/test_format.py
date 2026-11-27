"""Take-folder format: what session_server.py writes and load_take.py reads back.

Lines are fed straight into Capture.handle_line, so no serial port or thread is involved.
"""
import contextlib
import csv
import io
import json
import shutil
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import load_take
import session_server
from session_server import Capture

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder
RECORD = 8 + 2 * 18 * 64 + 16      # t_ns, values, board_seq, board_us, scan_us
BOOT_US = 5_000_000                # the board booted 5 s before the take started (record())


def m_line(values=None, rows=18, cols=64, sat=3174, stamp=None):
    """An M line; stamp = (seq, t_us, scan_us) adds the board timing current firmware sends."""
    values = values if values is not None else [0] * (rows * cols)
    line = f'M,{rows},{cols},{sat},' + ','.join(map(str, values))
    if stamp:
        line += ',seq={},t_us={},scan_us={}'.format(*stamp)
    return line


def csv_rows(path):
    with open(path, newline='') as f:
        return list(csv.reader(f))


class TakeFormat(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cap = Capture(self.tmp.name, demo=True)
        self.cap.handle_line(m_line())          # live before start

    def tearDown(self):
        if self.cap.active:
            self.cap.stop('teardown')
        self.tmp.cleanup()

    def record(self):
        """A short take with every mat stream; returns (folder, anchor, frames written)."""
        cap = self.cap
        ok, msg = cap.start('unittest')
        self.assertTrue(ok, msg)
        anchor = cap._take.anchor_mono_ns
        frames = [[(i * 7 + k) % 3300 for k in range(18 * 64)] for i in range(5)]
        # board clock = take clock + BOOT_US; each frame arrives 1 ms after its 66 ms scan ends
        for i, values in enumerate(frames):
            t = (i + 1) * 70_000_000
            cap.handle_line(m_line(values, stamp=(i + 1, BOOT_US + (t - 67_000_000) // 1000, 66_000)), anchor + t)
        cap.handle_line(f'K,300000000,{BOOT_US + 300_500}', anchor + 301_000_000)   # a clock ping's answer
        cap.handle_line('T,22.84', anchor + 400_000_000)
        cap.handle_line('H,41.3', anchor + 400_100_000)
        cap.handle_line('C,3.30,4700,270', anchor + 500_000_000)
        cap.handle_line('I,scan_ms=66.0,fps=14.2,dropped=0,sensor=BME280@0x76', anchor + 500_100_000)
        cap.handle_line('P,-12', anchor + 500_200_000)
        self.assertTrue(cap.mark('visible tap', 'unittest')[0])
        ok, folder = cap.stop('unittest')
        self.assertTrue(ok, folder)
        return Path(folder), anchor, frames

    def test_folder_holds_manifest_and_one_file_per_stream(self):
        folder, _, frames = self.record()
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ['env.csv', 'events.csv', 'mat_status.csv', 'pressure.bin', 'pressure_time.csv', 'take.json'])
        m = json.loads((folder / 'take.json').read_text())
        self.assertEqual((m['format'], m['schema_version'], m['take_id']), ('mde-take', 2, folder.name))
        self.assertEqual((m['mat_time']['method'], m['mat_time']['quality']), ('board_clock', 'precise'))
        self.assertEqual(m['record_source'], 'unittest')
        self.assertEqual(m['stop_source'], 'unittest')
        self.assertIsNotNone(m['stopped_at'])
        self.assertIsInstance(m['clock']['anchor_unix_ns'], int)
        self.assertIsInstance(m['clock']['anchor_monotonic_ns'], int)
        self.assertAlmostEqual(m['duration_s'], m['clock']['stop_t_ns'] / 1e9, places=5)
        self.assertIsNone(m['devices']['hr'])
        self.assertEqual(m['devices']['mat']['circuit'], {'row_drive_v': 3.3, 'pulldown_ohms': 4700.0, 'row_ohms': 270.0})
        self.assertEqual(m['cameras']['camA']['file'], f'{folder.name}_camA.mov')
        self.assertEqual(m['cameras']['camB']['file'], f'{folder.name}_camB.mov')
        self.assertEqual(m['warnings'], [])
        streams = {s['name']: s for s in m['streams']}
        self.assertEqual(set(streams), {'pressure', 'env', 'mat_status', 'events'})
        p = streams['pressure']
        self.assertEqual((p['rows'], p['cols'], p['units'], p['record_bytes']), (18, 64, 'mV', RECORD))
        self.assertEqual(p['count'], len(frames))
        self.assertEqual((folder / 'pressure.bin').stat().st_size, len(frames) * RECORD)
        for name in ('env', 'mat_status', 'events'):
            self.assertEqual(streams[name]['count'], len(csv_rows(folder / streams[name]['file'])) - 1, name)
            self.assertEqual(csv_rows(folder / streams[name]['file'])[0],
                             [c['name'] for c in streams[name]['columns']])

    def test_one_timebase_and_exact_values(self):
        folder, anchor, frames = self.record()
        data = (folder / 'pressure.bin').read_bytes()
        fmt = struct.Struct('<q1152HIqI')
        self.assertEqual(fmt.size, RECORD)
        for i, values in enumerate(frames):
            rec = fmt.unpack_from(data, i * RECORD)
            self.assertEqual(rec[0], (i + 1) * 70_000_000)
            self.assertEqual(list(rec[1:1153]), values)
            self.assertEqual(rec[1153:], (i + 1, BOOT_US + ((i + 1) * 70_000_000 - 67_000_000) // 1000, 66_000))
        env = csv_rows(folder / 'env.csv')
        self.assertEqual(env[1:], [['400000000', '22.84', ''], ['400100000', '', '41.3']])
        status = csv_rows(folder / 'mat_status.csv')
        self.assertEqual([r[1] for r in status[1:]],
                         [f'K,300000000,{BOOT_US + 300_500}', 'C,3.30,4700,270',
                          'I,scan_ms=66.0,fps=14.2,dropped=0,sensor=BME280@0x76', 'P,-12'])
        events = csv_rows(folder / 'events.csv')
        self.assertEqual(events[0], ['t_ns', 'event', 'source', 'label'])
        self.assertEqual(events[1], ['0', 'start', 'unittest', folder.name])
        self.assertEqual([r[1:] for r in events[2:]], [['marker', 'unittest', 'visible tap'], ['stop', 'unittest', '']])

    def test_streams_recorded_only_during_take(self):
        cap = self.cap
        cap.handle_line('T,20.0')
        ok, msg = cap.start('unittest')
        self.assertTrue(ok, msg)
        cap.handle_line(m_line())
        ok, folder = cap.stop('unittest')
        cap.handle_line(m_line())
        cap.handle_line('T,21.0')
        self.assertEqual((Path(folder) / 'pressure.bin').stat().st_size, RECORD)
        self.assertEqual(len(csv_rows(Path(folder) / 'env.csv')), 1)
        self.assertEqual(cap.last_temp_c, 21.0)       # still live after the take
        self.assertTrue(cap.status()['pressure_live'])

    def test_odd_lines(self):
        cap = self.cap
        self.assertTrue(cap.start('unittest')[0])
        cap.handle_line('T,nan')                       # not finite: kept verbatim, not as env
        cap.handle_line('T,warm')
        cap.handle_line('M,18,64,3174,1,2,3')          # truncated frame
        cap.handle_line('0,' * 300)                    # frame fragment without its M, prefix
        cap.handle_line('F,3,5,' + ','.join(map(str, range(15))))   # legacy frame, other shape
        ok, folder = cap.stop('unittest')
        folder = Path(folder)
        self.assertEqual(len(csv_rows(folder / 'env.csv')), 1)
        self.assertEqual([r[1] for r in csv_rows(folder / 'mat_status.csv')[1:]], ['T,nan', 'T,warm'])
        m = json.loads((folder / 'take.json').read_text())
        p = m['streams'][0]
        self.assertEqual((p['count'], p['rejected_lines'], p['shape_mismatch']), (0, 2, 1))
        self.assertIn('pressure_shape_changed', (folder / 'events.csv').read_text())
        self.assertTrue(any('different shape' in w for w in m['warnings']))

    def test_loader(self):
        folder, anchor, frames = self.record()
        take = load_take.load_take(folder)
        self.assertEqual(take.pressure.shape, (5, 18, 64))
        self.assertEqual(take.pressure.dtype, np.uint16)
        np.testing.assert_array_equal(take.pressure[3].ravel(), frames[3])
        np.testing.assert_array_equal(take.t_ns, [(i + 1) * 70_000_000 for i in range(5)])
        self.assertAlmostEqual(take.t_s[0], 0.07)
        self.assertIsNone(take.hr)
        self.assertEqual(take.env['temp_c'][0], 22.84)
        self.assertTrue(np.isnan(take.env['humidity_pct'][0]))
        self.assertEqual([e['event'] for e in take.events], ['start', 'marker', 'stop'])
        self.assertEqual(take.mat_info['fps'][0], 14.2)
        self.assertEqual(take.mat_info['sensor'][0], 'BME280@0x76')
        self.assertEqual(take.unix_ns(0), take.manifest['clock']['anchor_unix_ns'])
        self.assertTrue(take.stopped_cleanly)
        self.assertEqual(take.warnings, [])
        # sample times: when each scan started (arrival - 1 ms - 66 ms), exact here
        np.testing.assert_allclose(take.t_sample_ns, take.t_ns - 67_000_000, atol=1_000_000)
        self.assertEqual(set(take.time_quality), {'precise'})
        np.testing.assert_array_equal(take.board_seq, [1, 2, 3, 4, 5])
        self.assertEqual(take.row_t_ns().shape, (5, 18))
        self.assertLess(take.row_t_ns()[0, 0], take.row_t_ns()[0, 17])
        mm = load_take.load_take(folder, mmap=True)
        np.testing.assert_array_equal(mm.pressure, take.pressure)
        self.assertIn('5 frames', load_take.summary(take))
        # stdlib reader used by align_video.py
        self.assertEqual(load_take.pressure_times_ns(folder), take.t_ns.tolist())

    def test_exports(self):
        folder, _, frames = self.record()
        take = load_take.load_take(folder)
        out = Path(self.tmp.name) / 'x.npz'
        load_take.export_npz(take, out)
        with np.load(out) as z:
            np.testing.assert_array_equal(z['pressure'], take.pressure)
            self.assertEqual(list(z['event_name']), ['start', 'marker', 'stop'])
            self.assertEqual(json.loads(str(z['manifest_json']))['take_id'], folder.name)
        table = load_take.frame_summary(take)
        self.assertEqual(table['sum'][2], sum(frames[2]))
        self.assertEqual(table['peak'][2], max(frames[2]))
        self.assertEqual(table['cells_gt_50'][2], sum(v > 50 for v in frames[2]))
        csv_out = Path(self.tmp.name) / 'frames.csv'
        with contextlib.redirect_stdout(io.StringIO()):
            load_take.main([str(folder), '--frames-csv', str(csv_out)])
        self.assertEqual(csv_rows(csv_out)[0], ['frame', 't_ns', 't_sample_ns', 'time_quality', 'sum', 'cells_gt_50',
                                                'peak'])

    def test_take_survives_a_crash(self):
        """While a take is open everything written so far is readable; torn tails are ignored."""
        cap = self.cap
        self.assertTrue(cap.start('unittest')[0])
        for _ in range(3):
            cap.handle_line(m_line([5] * 1152))
        cap.handle_line('T,22.0')
        crashed = Path(self.tmp.name) / 'crashed'
        shutil.copytree(cap.folder, crashed)            # as the disk looks if the Mac died now
        cap.stop('unittest')
        with open(crashed / 'pressure.bin', 'ab') as f:
            f.write(b'\x01' * 100)                      # half-written record
        with open(crashed / 'env.csv', 'a') as f:
            f.write('123,22.')                          # half-written line
        take = load_take.load_take(crashed)
        self.assertFalse(take.stopped_cleanly)
        self.assertEqual(take.pressure.shape, (3, 18, 64))
        self.assertEqual(len(take.env['t_ns']), 1)
        text = ' '.join(take.warnings)
        self.assertIn('not stopped cleanly', text)
        self.assertIn('partial record', text)
        self.assertIn('incomplete last line', text)

    def test_old_format_is_named(self):
        old = Path(self.tmp.name) / 'T0001_20261124_120000'
        old.mkdir()
        (old / 'session.json').write_text('{}')
        with self.assertRaisesRegex(load_take.TakeFormatError, 'old-format'):
            load_take.load_take(old)

    def test_disk_errors_do_not_stop_pressure(self):
        cap = self.cap
        self.assertTrue(cap.start('unittest')[0])
        cap._take._writers['env'] = mock.Mock(writerow=mock.Mock(side_effect=OSError(28, 'No space left on device')))
        cap.handle_line('T,22.0')
        cap.handle_line(m_line())
        status = cap.status()
        self.assertIn('env', status['write_errors'])
        self.assertEqual(status['frame_count'], 1)
        ok, folder = cap.stop('unittest')
        self.assertTrue(ok)
        m = json.loads((Path(folder) / 'take.json').read_text())
        self.assertTrue(any('env.csv' in w for w in m['warnings']))


class DemoThread(unittest.TestCase):
    def test_demo_serial_thread_records(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True)
            cap.run_serial()
            try:
                deadline = time.monotonic() + 3
                while cap.latest is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                ok, msg = cap.start('unittest')
                self.assertTrue(ok, msg)
                time.sleep(0.3)
                ok, folder = cap.stop('unittest')
                self.assertTrue(ok)
                take = load_take.load_take(folder)
                self.assertGreater(len(take.pressure), 0)
                self.assertTrue(np.all(np.diff(take.t_ns) > 0))
                self.assertGreaterEqual(int(take.t_ns[0]), 0)
            finally:
                cap.close()


if __name__ == '__main__':
    unittest.main()
