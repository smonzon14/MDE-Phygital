#!/usr/bin/env python3
"""The mat board's SD card recordings: list them, download a time range over USB, read them.

The board (firmware/mat18x64, PCB) records every frame to its microSD card. Nothing comes off the card unless
asked: this tool asks, over the board's USB port, and only then does the board stop its live USB frames
(Bluetooth and recording carry on).

    python mat_sd.py list
    python mat_sd.py get --from 2026-11-29T18:00:00Z --to 2026-11-29T18:30:00Z --out sd_dumps/evening
    python mat_sd.py get --all --out sd_dumps/everything
    python mat_sd.py show sd_dumps/evening                       # what a download holds

Nothing else may hold the USB port (MDE Capture on Bluetooth is fine; on USB, switch it to Bluetooth or quit).
A download is a folder of the card's own .bin files (only the records in range), byte for byte as on the card:
a 512-byte header (SdFileHeader in firmware/mat18x64/include/sdcard.h), then fixed-size records (SdRecordHead
+ rows*cols uint16 mV). read_recording() turns one into numpy arrays with each frame's UTC time.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import glob
import json
from pathlib import Path
import struct
import sys
import time
import zlib

HEADER = struct.Struct('<8sIIHHIqq24s')         # SdFileHeader up to `board` (the rest is reserved)
RECORD_HEAD = struct.Struct('<4sIqIHBB')        # SdRecordHead (24 bytes)
HEADER_BYTES = 512


# ---- reading downloads (numpy) ---------------------------------------------------------------------------------

def read_header(data):
    magic, hbytes, rbytes, rows, cols, boot, clk_board, clk_unix, board = HEADER.unpack_from(data, 0)
    if magic != b'MATLOG01':
        raise ValueError('not a mat recording (bad magic)')
    return {'header_bytes': hbytes, 'record_bytes': rbytes, 'rows': rows, 'cols': cols, 'boot_id': boot,
            'clock_board_us': clk_board, 'clock_unix_us': clk_unix,
            'board': board.split(b'\0')[0].decode('ascii', 'replace')}


def read_recording(path):
    """One .bin -> dict: header fields, seq, board_us, scan_us, sat_mv, sent (bit 0 USB, bit 1 Bluetooth),
    unix_us (UTC of each scan start; None without a clock), values (n, rows, cols) uint16 mV."""
    import numpy as np
    data = Path(path).read_bytes()
    h = read_header(data)
    rows, cols = h['rows'], h['cols']
    dt = np.dtype([('magic', 'S4'), ('seq', '<u4'), ('board_us', '<i8'), ('scan_us', '<u4'), ('sat_mv', '<u2'),
                   ('sent', 'u1'), ('reserved', 'u1'), ('values', '<u2', (rows, cols))])
    if dt.itemsize != h['record_bytes']:
        raise ValueError(f"record size {h['record_bytes']} doesn't match {rows}x{cols}")
    n = (len(data) - h['header_bytes']) // dt.itemsize
    rec = np.frombuffer(data, dtype=dt, count=n, offset=h['header_bytes'])
    bad = int((rec['magic'] != b'FRM1').sum())
    unix = (h['clock_unix_us'] + (rec['board_us'] - h['clock_board_us'])) if h['clock_unix_us'] else None
    return {**h, 'frames': int(n), 'bad_records': bad, 'seq': rec['seq'], 'board_us': rec['board_us'],
            'scan_us': rec['scan_us'], 'sat_mv': rec['sat_mv'], 'sent': rec['sent'], 'unix_us': unix,
            'values': rec['values']}


# ---- talking to the board ----------------------------------------------------------------------------------------

class Board:
    def __init__(self, port=None):
        import serial
        path = port or next(iter(sorted(glob.glob('/dev/cu.usbmodem*'))), None)
        if not path:
            raise SystemExit('No /dev/cu.usbmodem* port: is the board plugged in over USB?')
        try:
            self.s = serial.Serial(path, 115200, timeout=0.2, exclusive=True)
        except serial.SerialException as e:
            raise SystemExit(f'Cannot open {path} ({e}). Is MDE Capture reading the mat over USB? Switch it to '
                             'Bluetooth on the dashboard, or quit it.')
        self.buf = bytearray()
        time.sleep(0.3)
        self.s.reset_input_buffer()

    def send(self, line):
        self.s.write((line + '\n').encode('ascii'))

    def line(self, timeout=10.0):
        end = time.monotonic() + timeout
        while True:
            i = self.buf.find(b'\n')
            if i >= 0:
                out = bytes(self.buf[:i])
                del self.buf[:i + 1]
                return out.decode('ascii', 'replace').strip()
            if time.monotonic() > end:
                raise TimeoutError('the board stopped answering')
            self.buf += self.s.read(self.s.in_waiting or 1)

    def exactly(self, n, timeout=10.0):
        end = time.monotonic() + timeout
        while len(self.buf) < n:
            if time.monotonic() > end:
                raise TimeoutError(f'expected {n} bytes, got {len(self.buf)}')
            self.buf += self.s.read(max(1, min(n - len(self.buf), self.s.in_waiting or 1)))
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def close(self):
        self.s.close()


def fmt_unix(s):
    return '-' if s is None or s < 0 else datetime.fromtimestamp(s, timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')


def parse_time(text):
    text = text.strip()
    if text.isdigit():
        return int(text)
    t = datetime.fromisoformat(text.replace('Z', '+00:00'))
    if t.tzinfo is None:
        t = t.astimezone()            # local time
    return int(t.timestamp())


def cmd_list(board):
    board.send('D,list')
    files = []
    while True:
        line = board.line()
        if line.startswith('D,file,'):
            _, _, path, size, records, first, last = line.split(',')
            files.append({'path': path, 'bytes': int(size), 'records': int(records),
                          'first_unix': int(first), 'last_unix': int(last)})
        elif line.startswith('D,list_end'):
            return files
        elif line.startswith('D,error'):
            raise SystemExit(line)


def cmd_get(board, out, from_unix, to_unix):
    """Download into `out`. On any failure nothing is kept: partial files are removed."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    state = {'fh': None}
    try:
        _get(board, out, from_unix, to_unix, state)
    except BaseException:
        if state['fh']:
            state['fh'].close()
        for part in out.glob('*.part'):
            part.unlink()
        raise


def _get(board, out, from_unix, to_unix, state):
    board.send(f'D,get,{from_unix},{to_unix}')
    t0 = time.monotonic()
    current, fh, files, total, begun = None, None, [], 0, False
    while True:
        line = board.line(timeout=15)
        if line.startswith('D,begin'):
            begun = True
            continue
        if not line.startswith('D,'):
            if begun:          # binary and lines must alternate exactly: anything else means bytes were lost
                board.send('D,abort')
                raise SystemExit(f'lost sync with the board (got {line[:60]!r}); nothing was kept')
            continue           # live frames still in flight before the download began
        if line.startswith('D,file,'):
            if fh:
                fh.close()
            _, _, path, records = line.split(',')
            current = out / path.strip('/').replace('/', '_')
            fh = state['fh'] = open(current.with_name(current.name + '.part'), 'wb')
            files.append({'card_path': path, 'file': current.name, 'records': int(records)})
        elif line.startswith('D,header,') or line.startswith('D,data,'):
            _, kind, n, crc = line.split(',')
            n = int(n)
            data = board.exactly(n, timeout=15)
            if zlib.crc32(data) != int(crc, 16):
                board.send('D,abort')
                raise SystemExit(f'checksum mismatch in a {kind} block: the transfer is damaged; nothing was kept')
            fh.write(data)
            if line.startswith('D,data,'):
                total += n
                rate = total / max(time.monotonic() - t0, 1e-6) / 1e6
                print(f'\r{total / 1e6:8.1f} MB  {rate:5.2f} MB/s', end='', flush=True)
        elif line.startswith('D,end,'):
            if fh:
                fh.close()
            for f in files:
                (out / (f['file'] + '.part')).replace(out / f['file'])
            _, _, records, nbytes = line.split(',')
            secs = time.monotonic() - t0
            print(f'\rgot {records} frames ({int(nbytes) / 1e6:.1f} MB) in {secs:.1f} s '
                  f'({int(nbytes) / 1e6 / max(secs, 1e-6):.2f} MB/s) into {out}')
            (out / 'download.json').write_text(json.dumps(
                {'from_unix': from_unix, 'to_unix': to_unix, 'frames': int(records), 'bytes': int(nbytes),
                 'seconds': round(secs, 2), 'files': files,
                 'downloaded_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}, indent=2) + '\n')
            return
        elif line.startswith('D,error'):
            if fh:
                fh.close()
            raise SystemExit(line)


def cmd_show(folder):
    for path in sorted(Path(folder).glob('*.bin')):
        r = read_recording(path)
        u = r['unix_us']
        span = (fmt_unix(u[0] / 1e6), fmt_unix(u[-1] / 1e6)) if u is not None and len(u) else ('-', '-')
        gaps = int((r['seq'][1:] - r['seq'][:-1] != 1).sum()) if r['frames'] > 1 else 0
        live = r['sent'] if r['frames'] else []
        print(f"{path.name}: {r['frames']} frames {r['rows']}x{r['cols']} from {r['board']}, {span[0]} .. {span[1]}, "
              f"seq gaps {gaps}, bad {r['bad_records']}, sent live: USB {int((live & 1).sum()) if len(live) else 0} "
              f"Bluetooth {int((live & 2).sum() // 2) if len(live) else 0}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('list', help='the recordings on the card')
    p.add_argument('--port')
    p = sub.add_parser('get', help='download a time range (stops live USB frames meanwhile)')
    p.add_argument('--from', dest='start', help='UTC or local ISO time, or Unix seconds')
    p.add_argument('--to', dest='end')
    p.add_argument('--all', action='store_true')
    p.add_argument('--out', required=True)
    p.add_argument('--port')
    p = sub.add_parser('show', help='summarise a download folder')
    p.add_argument('folder')
    a = ap.parse_args(argv)
    if a.cmd == 'show':
        cmd_show(a.folder)
        return 0
    board = Board(a.port)
    try:
        if a.cmd == 'list':
            files = cmd_list(board)
            for f in files:
                print(f"{f['path']}  {f['records']:7d} frames  {f['bytes'] / 1e6:7.1f} MB  "
                      f"{fmt_unix(f['first_unix'])} .. {fmt_unix(f['last_unix'])}")
            print(f'{len(files)} file(s), {sum(f["records"] for f in files)} frames')
        else:
            if a.all:
                lo, hi = 0, 0
            elif a.start and a.end:
                lo, hi = parse_time(a.start), parse_time(a.end)
            else:
                ap.error('get needs --from and --to, or --all')
            cmd_get(board, a.out, lo, hi)
    finally:
        board.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
