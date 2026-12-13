import json
import tempfile
import time
import unittest
from pathlib import Path

import mat_ble
import session_server
from session_server import Capture

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder


def encode_frame(mv, rows, cols, sat, zero_mv=20):
    """Python copy of the firmware's blelink::encodeFrame (include/ble_link.h)."""
    out = bytearray(b'Z' + bytes([rows, cols, sat & 0xFF, sat >> 8]))
    i, n = 0, rows * cols
    while i < n:
        if mv[i] < zero_mv:
            run = 1
            while i + run < n and run < 128 and mv[i + run] < zero_mv:
                run += 1
            out.append(run - 1)
            i += run
        else:
            v = min(mv[i], 0x7FFF)
            out += bytes([0x80 | (v >> 8), v & 0xFF])
            i += 1
    return bytes(out)


def chunks(msg, seq, room):
    parts = [msg[i:i + room] for i in range(0, len(msg), room)] or [b'']
    return [bytes([seq, (k & 0x7F) | (0x80 if k == len(parts) - 1 else 0)]) + p for k, p in enumerate(parts)]


class TestDecoding(unittest.TestCase):
    def test_frame_round_trip(self):
        mv = [0] * (18 * 64)
        mv[5], mv[64 * 3 + 7], mv[-1] = 1735, 25, 3165
        mv[200:340] = [12] * 140                     # below 20 mV: sent as zeros, runs longer than 128
        frame = mat_ble.decode_frame(encode_frame(mv, 18, 64, 3191))
        expected = [v if v >= 20 else 0 for v in mv]
        self.assertEqual(frame['values'], expected)
        self.assertEqual((frame['rows'], frame['cols'], frame['saturation_mv'], frame['units']), (18, 64, 3191, 'mV'))

    def test_malformed_frames(self):
        good = encode_frame([0] * 6 + [500] * 6, 3, 4, 3000)
        self.assertIsNotNone(mat_ble.decode_frame(good))
        self.assertIsNone(mat_ble.decode_frame(good[:-1]))             # cut short
        self.assertIsNone(mat_ble.decode_frame(good + b'\x00'))        # too many cells
        self.assertIsNone(mat_ble.decode_frame(b'Z\x00\x04\x00\x00'))  # zero rows
        self.assertIsNone(mat_ble.decode_frame(b'L,I,x'))

    def test_reassembly(self):
        r = mat_ble.Reassembler()
        msg = encode_frame(list(range(100, 100 + 18 * 64)), 18, 64, 3191)   # ~2.3 kB
        parts = chunks(msg, 7, 180)
        self.assertGreater(len(parts), 1)
        self.assertEqual([r.feed(p) for p in parts][-1], msg)
        self.assertEqual(r.feed(chunks(b'LI,fps=15.3', 8, 180)[0]), b'LI,fps=15.3')
        # a lost chunk drops that message, and the next one still comes through
        parts = chunks(msg, 9, 180)
        for p in parts[:2] + parts[3:]:
            self.assertIsNone(r.feed(p))
        self.assertEqual(r.feed(chunks(b'LC,3.30,4700,270', 10, 180)[0]), b'LC,3.30,4700,270')
        self.assertGreaterEqual(r.dropped, 1)

    def test_board_match(self):
        self.assertTrue(mat_ble.is_board('BedMat-0A1B', []))
        self.assertTrue(mat_ble.is_board(None, [mat_ble.SERVICE_UUID.upper()]))
        self.assertFalse(mat_ble.is_board('WHOOP 5C00012342', ['0000180d-0000-1000-8000-00805f9b34fb']))
        self.assertFalse(mat_ble.is_board('BedMat-0001', [mat_ble.SERVICE_UUID], wanted_name='BedMat-0A1B'))


class TestLinkSwitch(unittest.TestCase):
    def _frame(self):
        return {'rows': 2, 'cols': 2, 'values': [0, 10, 20, 30], 'saturation_mv': 3191, 'units': 'mV', 'tag': 'Z'}

    def test_switch_persists_and_is_refused_during_a_take(self):
        with tempfile.TemporaryDirectory() as td:
            link_file = Path(td) / 'mat_link.local.json'
            cap = Capture(Path(td) / 'sessions', port='auto', link_file=link_file)
            self.assertEqual(cap.link, 'usb')
            self.assertTrue(cap.set_link('ble')[0])
            self.assertEqual(json.loads(link_file.read_text())['link'], 'ble')
            self.assertEqual(Capture(Path(td) / 'sessions', port='auto', link_file=link_file).link, 'ble')
            self.assertFalse(cap.set_link('wifi')[0])
            cap.accept_frame(self._frame())                # a frame arrived (from either link)
            self.assertTrue(cap.start()[0])
            ok, msg = cap.set_link('usb')
            self.assertFalse(ok)
            self.assertIn('Stop the take', msg)
            self.assertTrue(cap.stop()[0])
            m = json.loads((cap.folder / 'take.json').read_text())
            self.assertEqual(m['devices']['mat']['link'], 'ble')
            self.assertTrue(cap.set_link('usb')[0])

    def test_board_commands_go_over_bluetooth_when_connected(self):
        class FakeSession:
            def __init__(self):
                self.sent = []

            def send(self, line):
                self.sent.append(line)
                return True

        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, port='auto')
            fake = FakeSession()
            cap._ble = fake
            self.assertTrue(cap.send_board('L,start'))
            self.assertEqual(fake.sent, ['L,start'])

    def test_received_frame_rate(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, port='auto')
            now = time.monotonic_ns()
            for k in range(11):                             # 10 intervals of 100 ms
                cap.accept_frame(self._frame(), now - (10 - k) * 100_000_000)
            self.assertAlmostEqual(cap.status()['mat_rx_fps'], 10.0, places=1)
            self.assertEqual(cap.status()['mat_link'], 'usb')


if __name__ == '__main__':
    unittest.main()
