"""Mat frame sample times (mat_time.py): board timing on the wire, the fit, and the labels.

The synthetic takes know the truth: when each frame's scan really started. A Bluetooth-like link delivers
frames late by an uneven amount; the board's crystal runs 30 ppm fast; the board skips frames; pings take
uneven times each way and wait up to a scan for the board to read them. The rebuilt times must land within
the accuracy the method itself reports, and anything rebuilt without board timing must say "approximate".
"""
import json
import random
import struct
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

import load_take
import mat_ble
import mat_time
import session_server
from session_server import Capture, parse_frame

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder

ROWS, COLS = 18, 64
EMPTY = [0] * (ROWS * COLS)


def frame(board=None, values=EMPTY):
    return {'rows': ROWS, 'cols': COLS, 'values': values, 'saturation_mv': 3191, 'units': 'mV', 'tag': 'S',
            'board': board}


def simulate(cap, seconds=120, seed=1, stamped=True, boot_us=7_000_000, ppm=30.0, restart_at_s=None,
             drop_every=97, pings=True):
    """Feed a take into cap (already started). Returns {record index: true scan start (take ns)}."""
    rnd = random.Random(seed)
    anchor = cap._take.anchor_mono_ns
    rate = 1 + ppm * 1e-6
    t, seq, k = 50_000_000, 0, 0          # host time of the next scan start (ns since take start)
    boot_host = -boot_us * 1000            # host time the board booted
    truth, events = [], []
    next_ping, next_info, dropped_since_info = 1_000_000_000, 1_000_000_000, 0
    last_arrival = 0                       # frames leave one queue: they never overtake each other

    def board_us(host_ns):
        return int((host_ns - boot_host) * rate / 1000)

    restarted = False
    while t < seconds * 1e9:
        if restart_at_s is not None and not restarted and t >= restart_at_s * 1e9:
            boot_host, seq, restarted = t - 300_000_000, 0, True     # the board rebooted 0.3 s ago
        scan = 64_600_000 + rnd.randint(-150_000, 150_000)
        seq += 1
        k += 1
        if k % drop_every == 0:                            # the link was busy: the board skipped this one
            dropped_since_info += 1
        else:
            delay = 4_000_000 + int(rnd.expovariate(1 / 25e6)) + (150_000_000 if rnd.random() < 0.01 else 0)
            board = (seq, board_us(t), int(scan * rate / 1000)) if stamped else None
            last_arrival = max(t + scan + delay, last_arrival + 1_000_000)
            events.append((last_arrival, 'frame', board, t))
        t += scan + 700_000 + (5_000_000 if k % 15 == 0 else 0)      # status lines every ~second cost 5 ms
        if t >= next_ping and pings and stamped:
            send = next_ping
            fwd = 3_000_000 + int(rnd.expovariate(1 / 10e6)) + rnd.randint(0, 65_000_000)
            back = 3_000_000 + int(rnd.expovariate(1 / 10e6))
            events.append((send + fwd + back, 'ping', (send, board_us(send + fwd)), None))
            next_ping += 1_000_000_000
        if t >= next_info:
            events.append((t, 'info', dropped_since_info, None))
            dropped_since_info = 0
            next_info += 1_000_000_000
    events.sort(key=lambda e: e[0])
    for arrive, kind, data, true_t in events:
        if kind == 'frame':
            cap.accept_frame(frame(data), anchor + arrive)
            truth.append(true_t)
        elif kind == 'ping':
            cap.handle_line(f'K,{data[0]},{data[1]}', anchor + arrive)
        else:
            cap.handle_line(f'I,scan_ms=64.6,fps=15.3,dropped=0,ble=on,ble_fps=15.3,ble_dropped={data}',
                            anchor + arrive)
    return truth


class TakeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cap = Capture(self.tmp.name, demo=True)
        self.cap.accept_frame(frame((1, 1, 1)))     # live before start

    def tearDown(self):
        if self.cap.active:
            self.cap.stop('teardown')
        self.tmp.cleanup()

    def take(self, **kw):
        self.assertTrue(self.cap.start('unittest')[0])
        truth = simulate(self.cap, **kw)
        ok, folder = self.cap.stop('unittest')
        self.assertTrue(ok)
        return Path(folder), np.array(truth, dtype=np.int64)


class BoardClock(TakeCase):
    def test_sample_times_within_the_reported_accuracy(self):
        folder, truth = self.take()
        take = load_take.load_take(folder)
        mt = take.mat_time
        self.assertEqual((mt['method'], mt['quality']), ('board_clock', 'precise'))
        err = (take.t_sample_ns - truth) / 1e6
        absolute = mt['accuracy_ms']['absolute']
        self.assertLessEqual(np.abs(err).max(), absolute + 0.5)        # the reported bound is honest
        self.assertLess(absolute, 15)                                  # (pessimistic simulated pings)
        self.assertLess(np.abs(np.diff(err)).max(), 0.05)              # frame to frame: essentially exact
        self.assertLess(np.ptp(err), 3.0)                              # and no drift to speak of
        arrival_err = (take.t_ns - 64_600_000 - truth) / 1e6           # what arrival times would have given
        self.assertGreater(np.percentile(arrival_err, 99), 50)
        seg = mt['segments'][0]
        self.assertAlmostEqual(seg['rate_ppm'], -30, delta=5)          # board fast -> take ns per board ns < 1
        self.assertGreater(seg['pings'], 100)
        self.assertEqual(take.warnings, [])
        self.assertEqual(set(take.time_quality), {'precise'})

    def test_skipped_frames_are_counted_from_the_frame_numbers(self):
        folder, truth = self.take(seconds=30, drop_every=10)
        mt = json.loads((folder / 'take.json').read_text())['mat_time']
        n_scans = len(truth) + mt['skipped_frames']
        self.assertEqual(mt['skipped_frames'], n_scans // 10)

    def test_a_board_restart_starts_a_new_segment(self):
        folder, truth = self.take(seconds=60, restart_at_s=30)
        take = load_take.load_take(folder)
        self.assertEqual(take.mat_time['board_restarts'], 1)
        self.assertEqual(len(take.mat_time['segments']), 2)
        err = np.abs(take.t_sample_ns - truth) / 1e6
        self.assertLessEqual(err.max(), take.mat_time['accuracy_ms']['absolute'] + 0.5)

    def test_without_pings_spacing_is_exact_but_labelled_relative(self):
        folder, truth = self.take(seconds=30, pings=False)
        take = load_take.load_take(folder)
        self.assertEqual(take.mat_time['quality'], 'relative')
        err = (take.t_sample_ns - truth) / 1e6
        self.assertLess(np.ptp(err), 1.0)
        self.assertGreater(err.min(), 0)                    # late by the link's shortest delay, never early
        self.assertTrue(any('late by' in w for w in take.warnings))


class OldTakes(TakeCase):
    def test_bluetooth_without_board_timing_is_approximate_everywhere(self):
        folder, truth = self.take(stamped=False)
        mat_time.compute_and_write(folder)     # what the backfill does (as if it were a Bluetooth take)
        m = json.loads((folder / 'take.json').read_text())
        m['devices']['mat']['link'] = 'ble'
        (folder / 'take.json').write_text(json.dumps(m))
        mat_time.compute_and_write(folder)     # recompute: replaces, never duplicates, its warning
        m = json.loads((folder / 'take.json').read_text())
        self.assertEqual((m['mat_time']['method'], m['mat_time']['quality']), ('arrival_fit', 'approximate'))
        self.assertEqual(sum(w.startswith(mat_time.WARNING_PREFIX) for w in m['warnings']), 1)
        self.assertIn('Bluetooth', m['mat_time']['summary'])
        rows = (folder / 'pressure_time.csv').read_text().splitlines()
        self.assertTrue(all(r.endswith(',approximate') for r in rows[1:]))
        take = load_take.load_take(folder)
        self.assertTrue(any(w.startswith(mat_time.WARNING_PREFIX) for w in take.warnings))
        self.assertEqual(set(take.time_quality), {'approximate'})
        err = np.abs(take.t_sample_ns - truth) / 1e6
        # better than arrival times, and within what the label claims for most frames
        self.assertLess(np.median(err), mat_time.APPROX_ACCURACY_MS['ble']['between_frames'])

    def test_schema_1_takes_still_load(self):
        folder, _ = self.take(seconds=5, stamped=False)
        # rewrite as the recorder did before board timing: 2312-byte records, no board fields
        m = json.loads((folder / 'take.json').read_text())
        p = m['streams'][0]
        old = struct.Struct('<q1152H')
        new = struct.Struct('<q1152HIqI')
        data = (folder / 'pressure.bin').read_bytes()
        out = b''.join(old.pack(*new.unpack_from(data, i * new.size)[:1153]) for i in range(len(data) // new.size))
        (folder / 'pressure.bin').write_bytes(out)
        p['record_bytes'] = old.size
        p['fields'] = p['fields'][:2]
        p['numpy_dtype'] = p['numpy_dtype'][:2]
        m['schema_version'] = 1
        del m['mat_time']
        m['warnings'] = []
        (folder / 'take.json').write_text(json.dumps(m))
        (folder / 'pressure_time.csv').unlink()
        take = load_take.load_take(folder)
        self.assertIsNone(take.board_us)
        self.assertEqual(take.mat_time['quality'], 'approximate')
        self.assertTrue(any('worked out while loading' in w for w in take.warnings))
        block = mat_time.compute_and_write(folder)
        self.assertEqual(block['method'], 'arrival_fit')
        self.assertEqual(load_take.load_take(folder).warnings, [block['summary']])


class Wire(unittest.TestCase):
    def test_usb_line_with_board_timing(self):
        line = 'M,2,2,3191,0,10,20,30,seq=41,t_us=123456789012,scan_us=64600'
        f = parse_frame(line)
        self.assertEqual(f['values'], [0, 10, 20, 30])
        self.assertEqual(f['board'], (41, 123456789012, 64600))
        self.assertIsNone(parse_frame('M,2,2,3191,0,10,20,30').get('board'))
        for bad in ('M,2,2,3191,0,10,20,30,seq=1,t_us=x,scan_us=1',    # not a number
                    'M,2,2,3191,0,10,20,30,40',                       # one cell too many
                    'M,2,2,3191,0,10,20',                             # one too few
                    'F,1,2,5,6,seq=1'):                               # legacy frames carry no timing
            self.assertIsNone(parse_frame(bad), bad)

    def test_bluetooth_stamped_frame(self):
        z = b'Z' + bytes([2, 2, 0x77, 0x0C]) + bytes([1, 0x80, 20, 0x80, 30])   # a run of 2 zeros, 20, 30 mV
        msg = b'S' + struct.pack('<IqI', 41, 123456789012, 64600) + z
        f = mat_ble.decode_stamped_frame(msg)
        self.assertEqual(f['values'], [0, 0, 20, 30])
        self.assertEqual(f['board'], (41, 123456789012, 64600))
        self.assertIsNone(mat_ble.decode_stamped_frame(msg[:-1]))
        self.assertIsNone(mat_ble.decode_stamped_frame(b'S' + z))      # stamp missing

    def test_demo_board_answers_pings_and_takes_are_precise(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True)
            cap.run_serial()
            try:
                deadline = time.monotonic() + 3
                while cap.latest is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(cap.start('unittest')[0])
                time.sleep(2.3)                               # two pings
                ok, folder = cap.stop('unittest')
                take = load_take.load_take(folder)
                self.assertEqual(take.mat_time['quality'], 'precise')
                self.assertGreaterEqual(take.mat_time['segments'][0]['pings'], 2)
            finally:
                cap.close()


if __name__ == '__main__':
    unittest.main()
