"""mat_sd.py: reading the board's SD recordings and its download protocol, against a fake board (no hardware)."""
import io
import struct
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np

import mat_sd

ROWS, COLS = 2, 3
RECORD = 24 + ROWS * COLS * 2


def header(clock_board_us=1_000_000, clock_unix_us=1_795_900_000_000_000):
    h = struct.pack('<8sIIHHIqq24s', b'MATLOG01', 512, RECORD, ROWS, COLS, 0xABCD, clock_board_us, clock_unix_us,
                    b'BedMat-TEST')
    return h + bytes(512 - len(h))


def record(seq, board_us, sent=0):
    return struct.pack('<4sIqIHBB', b'FRM1', seq, board_us, 64000, 3165, sent, 0) + \
        struct.pack(f'<{ROWS * COLS}H', *[seq + k for k in range(ROWS * COLS)])


class FakeBoard(mat_sd.Board):
    """Replays a byte stream as if the board sent it; records what was sent to it."""

    def __init__(self, stream):
        self.buf = bytearray()
        self.stream = io.BytesIO(stream)
        self.sent = []

        class S:
            in_waiting = 0

            def read(s, n):
                return self.stream.read(max(n, 4096))

            def close(s):
                pass
        self.s = S()

    def send(self, line):
        self.sent.append(line)


def block(kind, data):
    return f'D,{kind},{len(data)},{zlib.crc32(data):08x}\n'.encode() + data


class Recordings(unittest.TestCase):
    def test_read_recording_gives_utc_times(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'x.bin'
            p.write_bytes(header() + record(7, 1_065_000, sent=2) + record(8, 1_130_000))
            r = mat_sd.read_recording(p)
            self.assertEqual((r['frames'], r['rows'], r['cols'], r['board'], r['bad_records']), (2, ROWS, COLS, 'BedMat-TEST', 0))
            self.assertEqual(r['seq'].tolist(), [7, 8])
            self.assertEqual(r['unix_us'].tolist(), [1_795_900_000_065_000, 1_795_900_000_130_000])
            self.assertEqual(r['values'][1].ravel().tolist(), [8, 9, 10, 11, 12, 13])
            self.assertEqual(r['sent'].tolist(), [2, 0])

    def test_download_writes_the_card_files(self):
        recs = b''.join(record(i, 1_000_000 + i * 65_000) for i in range(5))
        stream = (b'M,18,64,leftover live frame\n' + b'D,begin,%d,512\n' % RECORD + b'D,file,/mat/20261129/180000.bin,5\n'
                  + block('header', header()) + block('data', recs[:3 * RECORD]) + block('data', recs[3 * RECORD:])
                  + b'D,end,5,%d\n' % len(recs))
        with tempfile.TemporaryDirectory() as td, redirect_stdout(io.StringIO()):
            mat_sd.cmd_get(FakeBoard(stream), td, 0, 0)
            out = Path(td) / 'mat_20261129_180000.bin'
            self.assertEqual(out.read_bytes(), header() + recs)
            self.assertEqual(mat_sd.read_recording(out)['frames'], 5)
            self.assertFalse(list(Path(td).glob('*.part')))

    def test_damaged_or_out_of_step_transfers_are_refused(self):
        recs = b''.join(record(i, 1_000_000 + i * 65_000) for i in range(3))
        bad_crc = f'D,data,{len(recs)},{zlib.crc32(recs) ^ 1:08x}\n'.encode() + recs
        lost_byte = block('data', recs)[:-1] + b'D,end,3,999\n'
        for name, tail in (('crc', bad_crc), ('lost byte', lost_byte)):
            stream = (b'D,begin,%d,512\n' % RECORD + b'D,file,/mat/x/1.bin,3\n' + block('header', header()) + tail
                      + b'M,18,64,frames after the dump\n')
            board = FakeBoard(stream)
            with tempfile.TemporaryDirectory() as td, redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit, msg=name):
                    mat_sd.cmd_get(board, td, 0, 0)
                self.assertFalse(list(Path(td).iterdir()), name)          # nothing half-kept
            self.assertIn('D,abort', board.sent, name)


if __name__ == '__main__':
    unittest.main()
