#!/usr/bin/env python3
"""Does SD recording (or anything else) cost the live stream frames? A/B probe over USB.

    python fps_probe.py --phase "S,log,off:60" --phase "S,log,on:60" --phase "S,log,off:60" --phase "S,log,on:60"

Each phase sends its command, waits --settle seconds, then measures for its duration, reading the board's USB
port (so frames go out on USB, and on Bluetooth too if a viewer / MDE Capture is connected there):
  frame rate from the board's own clock (t_us), frame period p50 / p99 / max, frames the board skipped (seq
  gaps), scan time, the I line's per-second period_max_ms / scan_max_ms, Bluetooth frames sent / skipped
  (ble_fps, ble_dropped), the SD buffer and drops, and reading noise: the median over cells of the median
  absolute frame-to-frame change, and how many cells per frame jump more than 40 mV.
Needs pyserial and numpy (MDE Capture's .venv has both). Nothing else may hold the USB port.
"""
import argparse
import glob
import json
import re
import time

import numpy as np
import serial


def kv(line):
    out = {}
    for item in line.split(',')[1:]:
        k, sep, v = item.partition('=')
        if sep:
            try:
                out[k] = float(v)
            except ValueError:
                out[k] = v
    return out


def measure(port, seconds):
    frames, infos, other = [], [], []
    buf = b''
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        buf += port.read(port.in_waiting or 1)
        while b'\n' in buf:
            raw, buf = buf.split(b'\n', 1)
            line = raw.decode('ascii', 'replace').strip()
            if line.startswith('M,'):
                parts = line.split(',')
                try:
                    rows, cols = int(parts[1]), int(parts[2])
                    vals = np.array(parts[4:4 + rows * cols], dtype=np.int32)
                    meta = kv('x,' + ','.join(parts[4 + rows * cols:]))
                    frames.append((int(meta['seq']), int(meta['t_us']), int(meta['scan_us']), vals))
                except (ValueError, KeyError, IndexError):
                    pass
            elif line.startswith('I,'):
                infos.append(kv(line))
            elif line:
                other.append(line[:160])
    return frames, infos, other


def summarize(frames, infos):
    if len(frames) < 10:
        return {'frames': len(frames)}
    seq = np.array([f[0] for f in frames])
    t = np.array([f[1] for f in frames], dtype=np.float64)
    scan = np.array([f[2] for f in frames], dtype=np.float64) / 1000
    vals = np.stack([f[3] for f in frames]).astype(np.float64)
    gaps = np.diff(seq)
    period = np.diff(t)[gaps == 1] / 1000                 # consecutive frames only
    scanned = int(seq[-1] - seq[0] + 1)
    d = np.abs(np.diff(vals, axis=0))[gaps == 1]
    mad = np.median(d, axis=0)
    out = {
        'frames_received': len(frames),
        'frames_scanned': scanned,
        'usb_frames_missed': int(scanned - len(frames)),
        'fps_board': round((len(t) - 1) / ((t[-1] - t[0]) / 1e6) * scanned / len(frames), 3),
        'period_ms': {'p50': round(float(np.percentile(period, 50)), 2), 'p99': round(float(np.percentile(period, 99)), 2),
                      'max': round(float(period.max()), 2), 'mean': round(float(period.mean()), 3)},
        'scan_ms': {'mean': round(float(scan.mean()), 3), 'max': round(float(scan.max()), 2)},
        'noise_mv': {'median_cell_mad': round(float(np.median(mad)), 2),
                     'p90_cell_mad': round(float(np.percentile(mad, 90)), 2),
                     'jumps_over_40mv_per_frame': round(float((d > 40).sum(axis=(1, 2)).mean() if d.ndim == 3 else (d > 40).sum(axis=1).mean()), 2)},
    }
    if infos:
        get = lambda k: [i[k] for i in infos if isinstance(i.get(k), float)]
        out['i_line'] = {
            'period_max_ms_worst': max(get('period_max_ms'), default=None),
            'scan_max_ms_worst': max(get('scan_max_ms'), default=None),
            'ble_fps_mean': round(float(np.mean(get('ble_fps'))), 2) if get('ble_fps') else None,
            'ble_dropped_total': int(sum(get('ble_dropped'))),
            'sd_q_max': max(get('sd_q'), default=None),
            'sd_drop_last': get('sd_drop')[-1] if get('sd_drop') else None,
            'sd_log': sorted({str(i.get('sd_log')) for i in infos}),
        }
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--phase', action='append', required=True, metavar='CMD:SECONDS',
                    help='command to send (or "-" for none), then seconds to measure')
    ap.add_argument('--settle', type=float, default=4.0)
    ap.add_argument('--port', default=None)
    ap.add_argument('--json', metavar='FILE')
    a = ap.parse_args()
    port = serial.Serial(a.port or sorted(glob.glob('/dev/cu.usbmodem*'))[0], 115200, timeout=0.2)
    time.sleep(0.5)
    port.reset_input_buffer()
    results = []
    for ph in a.phase:
        cmd, _, secs = ph.rpartition(':')
        if cmd and cmd != '-':
            port.write((cmd + '\n').encode())
        measure(port, a.settle)
        frames, infos, other = measure(port, float(secs))
        r = {'phase': cmd, 'seconds': float(secs), **summarize(frames, infos)}
        replies = [o for o in other if re.match(r'^[SD],', o)]
        if replies:
            r['replies'] = replies[:5]
        results.append(r)
        print(json.dumps(r))
    port.close()
    if a.json:
        with open(a.json, 'w') as f:
            json.dump(results, f, indent=2)


if __name__ == '__main__':
    main()
