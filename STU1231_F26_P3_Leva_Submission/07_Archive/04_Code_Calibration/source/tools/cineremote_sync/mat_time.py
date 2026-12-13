#!/usr/bin/env python3
"""When each mat frame was actually scanned, on the take clock: pressure_time.csv and take.json "mat_time".

pressure.bin's t_ns is when a frame reached the recorder. Over USB that is a millisecond or two after the scan
ended; over Bluetooth it varies by 100 ms and more from frame to frame (radio queueing), so arrival times are not
good enough to line the mat up with the cameras. This module works out sample times, and says how good they are.

Methods (take.json mat_time.method), from what the take itself contains (never from a setting):

  board_clock   Firmware from 2026-11-25 on stamps every frame with its number and the board's own microsecond
                clock at the start of the scan (pressure.bin fields board_seq, board_us, scan_us). The recorder
                pings the board once a second during a take (K,<take t_ns> -> K,<t_ns>,<board µs>, kept in
                mat_status.csv). The board clock's rate comes from the frames, its offset from the pings, NTP
                style: a ping's reply was stamped after it was sent and before the reply arrived.
                quality "precise": spacing exact to well under a millisecond, offset to the ping bound
                (accuracy_ms.absolute). quality "relative" if there were no pings: spacing exact, but every time
                is late by the link's shortest delay (unknown; ~1-3 ms on USB, more on Bluetooth).
  arrival_fit   Older takes (no board timing). The board scans at a steady rate, so sample times are rebuilt by
                fitting that rate to the earliest-arriving frames, with skipped frames placed from the board's
                per-second counters (I lines). quality "approximate": see accuracy_ms and summary. Over USB this
                is close to exact; over Bluetooth it is not.

Nothing in the take's raw files is changed. Output:

  pressure_time.csv  one row per pressure.bin record: record, t_ns (arrival, as in pressure.bin), t_sample_ns
                     (scan start, take clock), scan_ns (scan duration: row r of R was read between
                     t_sample_ns + r*scan_ns/R and t_sample_ns + (r+1)*scan_ns/R), board_seq, segment, quality
  take.json          "mat_time": method, quality, accuracy, per-segment fit details; and, for approximate
                     times, a line in "warnings" so the take is never mistaken for a precisely timed one.

Re-run any time (results are versioned: VERSION):
    python mat_time.py sessions/T0005_20261125_161441 [more takes...]
    python mat_time.py --all sessions
"""
from __future__ import annotations

import argparse
import bisect
import csv
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import statistics
import struct
import sys

VERSION = 1
FILE = 'pressure_time.csv'
COLUMNS = ['record', 't_ns', 't_sample_ns', 'scan_ns', 'board_seq', 'segment', 'quality']
WINDOW_NS = 30_000_000_000          # offsets are fitted per 30 s of board time (follows slow crystal drift)
SMOOTH_HALF_WIDTH_NS = 600_000_000_000   # ... then smoothed by a local line through ±10 min of windows
MAX_RATE_ERROR = 1e-3               # a fitted clock rate further than this from 1 is rejected (crystals: ~20e-6)
PING_MAX_RTT_NS = 2_000_000_000     # ping replies slower than this are ignored
WARNING_PREFIX = 'Mat sample times are approximate'
DEFAULT_SCAN_MS = 64.6

# Arrival-fit accuracy claimed per link (conservative). Checked with --check-fallback on board-timed takes
# (2026-11-25, the 18x64 PCB, empty mat): Bluetooth 2.7 ms worst frame-to-frame + 3.4 ms constant offset; USB
# arrivals jitter 0.2 ms (95th pct) + a constant few ms. A loaded mat sends ~2.3 kB frames that queue longer
# over Bluetooth (95th pct 90-130 ms vs 32 ms empty), so the Bluetooth claim stays wide until a loaded
# board-timed take has been checked.
APPROX_ACCURACY_MS = {
    'usb': {'between_frames': 3, 'absolute': 5},
    'ble': {'between_frames': 15, 'absolute': 40},
}


# ---- reading a take -----------------------------------------------------------------------------------------

def _manifest(folder):
    return json.loads((Path(folder) / 'take.json').read_text(encoding='utf-8'))


def _pressure_entry(manifest):
    for s in manifest.get('streams') or []:
        if s.get('name') == 'pressure':
            return s
    raise ValueError('take.json lists no pressure stream')


def read_records(folder, manifest):
    """Per record: t_ns, and board_seq / board_us / scan_us (None when the take has no board timing; for a
    record without a stamp in a take that has them, board_us is -1)."""
    entry = _pressure_entry(manifest)
    record = int(entry['record_bytes'])
    offsets = {f['name']: int(f['offset']) for f in entry.get('fields') or [] if 'offset' in f}
    stamped = all(k in offsets for k in ('board_seq', 'board_us', 'scan_us'))
    path = Path(folder) / entry['file']
    size = path.stat().st_size if path.exists() else 0
    count = size // record
    t, seq, us, scan = [], [], [], []
    per = max(1, (1 << 20) // record)
    with open(path, 'rb') as f:
        while len(t) < count:
            chunk = f.read(record * min(per, count - len(t)))
            n = len(chunk) // record
            if n == 0:
                break
            for i in range(n):
                base = i * record
                t.append(struct.unpack_from('<q', chunk, base)[0])
                if stamped:
                    seq.append(struct.unpack_from('<I', chunk, base + offsets['board_seq'])[0])
                    us.append(struct.unpack_from('<q', chunk, base + offsets['board_us'])[0])
                    scan.append(struct.unpack_from('<I', chunk, base + offsets['scan_us'])[0])
    return {'t_ns': t, 'board_seq': seq if stamped else None, 'board_us': us if stamped else None,
            'scan_us': scan if stamped else None, 'rows': int(entry['rows'])}


def read_status(folder, manifest):
    """(pings, info): pings as (send_t_ns, recv_t_ns, board_us); info as (t_ns, {key: value}) per I line."""
    entry = next((s for s in manifest.get('streams') or [] if s.get('name') == 'mat_status'), None)
    pings, info = [], []
    if entry is None:
        return pings, info
    path = Path(folder) / entry['file']
    if not path.exists():
        return pings, info
    text = path.read_text(encoding='utf-8', errors='replace')
    if text and not text.endswith('\n'):
        text = text[:text.rfind('\n') + 1]
    rows = list(csv.reader(io.StringIO(text)))[1:]
    for row in rows:
        if len(row) != 2:
            continue
        try:
            t = int(row[0])
        except ValueError:
            continue
        line = row[1]
        if line.startswith('K,'):
            m = re.fullmatch(r'K,(\d{1,20}),(\d{1,20})', line.strip())
            if m:
                send, board = int(m.group(1)), int(m.group(2))
                if 0 <= t - send <= PING_MAX_RTT_NS:
                    pings.append((send, t, board))
        elif line.startswith('I,'):
            d = {}
            for item in line.split(',')[1:]:
                k, sep, v = item.partition('=')
                if sep:
                    try:
                        d[k] = float(v)
                    except ValueError:
                        d[k] = v
            info.append((t, d))
    return pings, info


# ---- geometry -----------------------------------------------------------------------------------------------

def lower_support(xs, ys):
    """The line y = c + r x under every point (xs strictly increasing) that touches the lower convex hull where
    the hull spans the mean of xs: of all lines under the points, the one closest to them on average. Exact
    integer hull (inputs are ints). Returns (r, c) as floats, or None for fewer than two points."""
    hull = []
    for p in zip(xs, ys):
        while len(hull) >= 2:
            (ox, oy), (ax, ay) = hull[-2], hull[-1]
            if (ax - ox) * (p[1] - oy) - (ay - oy) * (p[0] - ox) <= 0:
                hull.pop()
            else:
                break
        hull.append(p)
    if len(hull) < 2:
        return None
    xm = sum(xs) / len(xs)
    j = max(0, min(len(hull) - 2, bisect.bisect_right([h[0] for h in hull], xm) - 1))
    (x0, y0), (x1, y1) = hull[j], hull[j + 1]
    r = (y1 - y0) / (x1 - x0)
    return r, y0 - r * x0


def _interp(xs, ys, x):
    """Piecewise-linear through (xs, ys), xs ascending; flat beyond the ends."""
    if len(xs) == 1 or x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    j = bisect.bisect_right(xs, x) - 1
    f = (x - xs[j]) / (xs[j + 1] - xs[j])
    return ys[j] + f * (ys[j + 1] - ys[j])


def _smooth(xs, ys, uncs, half_width=SMOOTH_HALF_WIDTH_NS):
    """Each window's offset replaced by a weighted straight-line fit through the windows within half_width of
    it (weights 1/unc^2): neighbouring windows then agree, so frame spacing has no steps at window edges, and
    slow crystal drift is still followed."""
    if len(xs) < 3:
        return list(ys)
    ws = [1 / max(u, 0.5e6) ** 2 if u is not None else 1.0 for u in uncs]
    out = []
    for x0 in xs:
        pts = [(x - x0, y, w) for x, y, w in zip(xs, ys, ws) if abs(x - x0) <= half_width]
        sw = sum(w for _, _, w in pts)
        mx = sum(w * x for x, _, w in pts) / sw
        my = sum(w * y for _, y, w in pts) / sw
        sxx = sum(w * (x - mx) ** 2 for x, _, w in pts)
        slope = sum(w * (x - mx) * (y - my) for x, y, w in pts) / sxx if sxx > 0 else 0.0
        out.append(my - slope * mx)                  # the local line's value at x0 (x measured from x0)
    return out


def _q(values, p):
    v = sorted(values)
    return v[min(len(v) - 1, max(0, int(round(p * (len(v) - 1)))))] if v else None


def _ms(ns):
    return None if ns is None else round(ns / 1e6, 2)


# ---- board clock ----------------------------------------------------------------------------------------------

def _fit_board_segment(items, pings):
    """items: (record, t_ns, seq, board_us, scan_us) of one boot of the board, in order. pings: (send, recv,
    board_us). Returns (per-item t_sample_ns, scan_ns, segment details)."""
    x0 = items[0][3] * 1000
    ends = [(us + scan) * 1000 - x0 for _, _, _, us, scan in items]   # scan end, board ns since the first
    arr = [t for _, t, _, _, _ in items]
    notes = []
    line = lower_support(ends, arr) if len(items) >= 2 else None
    r = line[0] if line else 1.0
    if not (1 - MAX_RATE_ERROR < r < 1 + MAX_RATE_ERROR):
        notes.append(f'fitted clock rate {r:.6f} rejected; using 1')
        r = 1.0
    lo_b, hi_b = items[0][3], items[-1][3] + items[-1][4]
    lo_t, hi_t = arr[0], arr[-1]
    mine = [(s, rc, b * 1000 - x0) for s, rc, b in pings
            if lo_b - 2_000_000 <= b <= hi_b + 2_000_000 and lo_t - 2_000_000_000 <= rc <= hi_t + 2_000_000_000]

    # per 30 s window of board time: the offset c in  take_ns = c + r * board_ns
    windows = {}
    for (_, t, _, us, scan), e in zip(items, ends):
        w = windows.setdefault(int((e // WINDOW_NS)), {'frame_hi': None, 'lo': None, 'hi': None, 'xs': []})
        bound = t - r * e
        w['frame_hi'] = bound if w['frame_hi'] is None else min(w['frame_hi'], bound)
        w['xs'].append(e)
    for send, recv, b in mine:
        w = windows.get(int(b // WINDOW_NS))
        if w is None:
            continue
        lo, hi = send - r * b, recv - r * b
        w['lo'] = lo if w['lo'] is None else max(w['lo'], lo)
        w['hi'] = hi if w['hi'] is None else min(w['hi'], hi)
    with_pings = [w for w in windows.values() if w['lo'] is not None]
    inconsistent = 0
    for w in windows.values():
        if w['lo'] is not None:
            hi = min(w['frame_hi'], w['hi'])
            if w['lo'] > hi:
                inconsistent += 1
            w['c'], w['unc'] = (w['lo'] + hi) / 2, abs(hi - w['lo']) / 2
    if with_pings:
        # windows without a ping: the same distance below the frames' bound as the windows that have them
        gap = statistics.median(w['frame_hi'] - w['c'] for w in with_pings)
        for w in windows.values():
            if w['lo'] is None:
                w['c'], w['unc'] = w['frame_hi'] - gap, max(x['unc'] for x in with_pings)
    else:
        for w in windows.values():
            w['c'], w['unc'] = w['frame_hi'], None
    order = sorted(windows.values(), key=lambda w: statistics.median(w['xs']))
    cx = [statistics.median(w['xs']) for w in order]
    cy = _smooth(cx, [w['c'] for w in order], [w['unc'] for w in order])
    # honest bound: the truth lies within ±unc of each window's estimate, so within that plus the smoothing
    for w, c in zip(order, cy):
        if w['unc'] is not None:
            w['unc'] = abs(c - w['c']) + w['unc']

    t_sample, scan_ns, delays = [], [], []
    for (_, t, _, us, scan), e in zip(items, ends):
        x = us * 1000 - x0
        ts = _interp(cx, cy, e) + r * x
        t_sample.append(int(round(ts)))
        scan_ns.append(int(round(r * scan * 1000)))
        delays.append(t - (ts + r * scan * 1000))            # arrival after the scan ended
    seqs = [s for _, _, s, _, _ in items]
    skipped = sum(max(0, b - a - 1) for a, b in zip(seqs, seqs[1:]))
    unc = [w['unc'] for w in windows.values() if w['unc'] is not None]
    seg = {
        'first_record': items[0][0], 'last_record': items[-1][0], 'frames': len(items),
        'board_seq': [seqs[0], seqs[-1]], 'skipped_frames': skipped,
        'rate_ppm': round((r - 1) * 1e6, 2), 'pings': len(mine), 'windows': len(windows),
        'offset_uncertainty_ms': ({'median': _ms(statistics.median(unc)), 'max': _ms(max(unc))} if unc else None),
        'inconsistent_windows': inconsistent,
        'arrival_after_scan_ms': {'min': _ms(min(delays)), 'p50': _ms(_q(delays, .5)), 'p95': _ms(_q(delays, .95)),
                                  'max': _ms(max(delays))},
    }
    if notes:
        seg['notes'] = notes
    return t_sample, scan_ns, seg


def _board_clock(rec, pings):
    n = len(rec['t_ns'])
    segments, cur, missing = [], [], []
    for i in range(n):
        us = rec['board_us'][i]
        if us < 0:
            missing.append(i)
            continue
        item = (i, rec['t_ns'][i], rec['board_seq'][i], us, rec['scan_us'][i])
        if cur and (us <= cur[-1][3] or item[2] <= cur[-1][2]):   # the board restarted
            segments.append(cur)
            cur = []
        cur.append(item)
    if cur:
        segments.append(cur)
    rows = [None] * n
    details = []
    for k, items in enumerate(segments):
        ts, sc, seg = _fit_board_segment(items, pings)
        details.append(seg)
        for (i, t, seq, _, _), a, b in zip(items, ts, sc):
            rows[i] = [i, t, a, b, seq, k, None]
    # a record without a stamp in a stamped take: its arrival less the typical delay of its neighbours
    for i in missing:
        near = [rows[j] for j in (i - 1, i + 1, i - 2, i + 2) if 0 <= j < n and rows[j] and rows[j][6] is None]
        if near:
            lag = statistics.median(rr[1] - rr[2] for rr in near)
            rows[i] = [i, rec['t_ns'][i], int(rec['t_ns'][i] - lag), near[0][3], '', near[0][5], 'approximate']
        else:
            rows[i] = [i, rec['t_ns'][i], '', '', '', '', 'none']
    return rows, details, len(missing)


# ---- arrival fit (takes without board timing) ----------------------------------------------------------------

def _arrival_fit(rec, info, link):
    t = rec['t_ns']
    n = len(t)
    key = 'ble_dropped' if link == 'ble' else 'dropped'
    extra = [0] * n
    reported = 0
    prev = None
    for ti, d in info:
        k = int(d.get(key) or 0) if isinstance(d.get(key), float) else 0
        lo = bisect.bisect_right(t, prev) if prev is not None else 0
        hi = bisect.bisect_right(t, ti) - 1
        prev = ti
        if k <= 0 or hi < 1 or hi < lo:
            continue
        reported += k
        gaps = sorted(range(max(lo, 1), hi + 1), key=lambda i: t[i] - t[i - 1], reverse=True)
        for m in range(k):                           # a skipped frame leaves the longest gaps
            extra[gaps[m % len(gaps)]] += 1
    slots, s = [], 0
    for i in range(n):
        s += (1 + extra[i]) if i else 0
        slots.append(s)
    # The frame period by least squares, not from the earliest arrivals: a skipped frame placed in the wrong
    # gap makes a few frames look one period early, which would tilt a lower envelope.
    if n >= 2 and slots[-1] > 0:
        sm, tm = sum(slots) / n, sum(t) / n
        period = sum((a - sm) * (b - tm) for a, b in zip(slots, t)) / sum((a - sm) ** 2 for a in slots)
    else:
        period = DEFAULT_SCAN_MS * 1e6
    if not (0.2 * DEFAULT_SCAN_MS * 1e6 < period < 5 * DEFAULT_SCAN_MS * 1e6):
        period = DEFAULT_SCAN_MS * 1e6
    # per 30 s window: the earliest arrivals (2nd percentile, for the same reason) mark the slot grid
    per_window = max(1, int(WINDOW_NS / period))
    windows = {}
    for i in range(n):
        w = windows.setdefault(slots[i] // per_window, {'b': [], 'xs': []})
        w['b'].append(t[i] - period * slots[i])
        w['xs'].append(slots[i])
    order = sorted(windows.values(), key=lambda w: w['xs'][0])
    cx = [statistics.median(w['xs']) for w in order]
    cy = [_q(w['b'], 0.02) for w in order]
    scan_t = [ti for ti, d in info if isinstance(d.get('scan_ms'), float)]
    scan_v = [d['scan_ms'] for ti, d in info if isinstance(d.get('scan_ms'), float)]
    rows, delays = [], []
    for i in range(n):
        floor = _interp(cx, cy, slots[i]) + period * slots[i]       # when the fastest frames arrive
        j = bisect.bisect_right(scan_t, t[i]) - 1
        scan_ms = scan_v[j] if j >= 0 else (scan_v[0] if scan_v else DEFAULT_SCAN_MS)
        scan_ns = int(round(scan_ms * 1e6))
        rows.append([i, t[i], int(round(floor - scan_ns)), scan_ns, '', 0, 'approximate'])
        delays.append(t[i] - floor)
    seg = {
        'first_record': 0, 'last_record': n - 1, 'frames': n, 'skipped_frames': reported,
        'skipped_placed_by': f'the I lines\' {key} counts, at the longest arrival gaps of that second',
        'frame_period_ms': round(period / 1e6, 4), 'windows': len(windows),
        'arrival_after_fastest_ms': {'p50': _ms(_q(delays, .5)), 'p95': _ms(_q(delays, .95)),
                                     'max': _ms(max(delays) if delays else None)},
    }
    return rows, [seg]


# ---- the whole take -----------------------------------------------------------------------------------------------

def compute(folder, manifest=None):
    """(block for take.json "mat_time", rows for pressure_time.csv). Reads only."""
    folder = Path(folder)
    manifest = manifest or _manifest(folder)
    rec = read_records(folder, manifest)
    pings, info = read_status(folder, manifest)
    link = (manifest.get('devices') or {}).get('mat', {}).get('link') or 'usb'
    n = len(rec['t_ns'])
    stamped = rec['board_us'] is not None and any(us >= 0 for us in rec['board_us'])
    block = {'version': VERSION, 'computed_at': datetime.now().astimezone().isoformat(timespec='seconds'),
             'file': FILE, 'frames': n, 'link': link}
    if n == 0:
        block.update(method='none', quality='none', summary='No mat frames in this take.', segments=[])
        return block, []
    if stamped:
        rows, segments, unstamped = _board_clock(rec, pings)
        unc = [s['offset_uncertainty_ms']['max'] for s in segments if s.get('offset_uncertainty_ms')]
        precise = bool(unc) and all(s['pings'] for s in segments)
        block.update(method='board_clock', quality='precise' if precise else 'relative',
                     accuracy_ms={'between_frames': 0.1, 'absolute': max(unc) if precise else None},
                     skipped_frames=sum(s['skipped_frames'] for s in segments),
                     board_restarts=len(segments) - 1, unstamped_frames=unstamped, segments=segments)
        if precise:
            block['summary'] = (f'Board clock: frame spacing exact; offset to the take clock within '
                                f'±{max(unc):.1f} ms (clock pings).')
        else:
            block['summary'] = ('Board clock without clock pings: frame spacing exact, but every time is late by '
                                'the link\'s shortest delay (unknown).')
        if unstamped:
            block['summary'] += f' {unstamped} frame(s) had no board timing and are approximate.'
    else:
        rows, segments = _arrival_fit(rec, info, link)
        acc = APPROX_ACCURACY_MS['ble' if link == 'ble' else 'usb']
        via = 'Bluetooth' if link == 'ble' else 'USB'
        block.update(method='arrival_fit', quality='approximate', accuracy_ms=dict(acc),
                     skipped_frames=segments[0]['skipped_frames'], segments=segments)
        block['summary'] = (f'{WARNING_PREFIX} ({via}, recorded before the board sent its own timing): '
                            f'about ±{acc["between_frames"]} ms between frames, ±{acc["absolute"]} ms against '
                            f'other devices. They cannot be made precise: the board\'s timing was not recorded.')
    block['columns'] = {
        'record': 'index of the record in pressure.bin (0-based)',
        't_ns': 'arrival time, as in pressure.bin',
        't_sample_ns': 'when the scan of this frame started, take clock (ns since take start)',
        'scan_ns': 'scan duration; row r of R was read between t_sample_ns + r*scan_ns/R and '
                   't_sample_ns + (r+1)*scan_ns/R',
        'board_seq': "the board's frame number (empty without board timing)",
        'segment': 'board boot within the take (0, 1, ... after a board restart)',
        'quality': 'precise | relative | approximate | none, per row',
    }
    q = block['quality']
    for r in rows:
        if r[6] is None:
            r[6] = q
    return block, rows


def _atomic_write(path, text):
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8', newline='') as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _default_update_manifest(folder, fn):
    path = Path(folder) / 'take.json'
    m = json.loads(path.read_text(encoding='utf-8'))
    fn(m)
    _atomic_write(path, json.dumps(m, indent=2) + '\n')
    return m


def apply(manifest, block):
    """Put block into a take.json dict: "mat_time", and the approximate-timing warning (replacing an older one)."""
    manifest['mat_time'] = block
    warnings = [w for w in manifest.get('warnings') or [] if not str(w).startswith(WARNING_PREFIX)]
    if block.get('quality') == 'approximate':
        warnings.append(block['summary'])
    manifest['warnings'] = warnings


def compute_and_write(folder, update_manifest=None):
    """Compute, write pressure_time.csv, and merge the block into take.json (through update_manifest(folder, fn),
    e.g. transfers.update_manifest inside the recorder, so it never races the clip copier). Returns the block."""
    folder = Path(folder)
    block, rows = compute(folder)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(COLUMNS)
    w.writerows(rows)
    _atomic_write(folder / FILE, buf.getvalue())
    (update_manifest or _default_update_manifest)(folder, lambda m: apply(m, block))
    return block


def read_file(folder, count=None):
    """pressure_time.csv -> dict of lists (t_sample_ns, scan_ns as ints or None; board_seq; quality), or None if
    missing or not one row per record."""
    path = Path(folder) / FILE
    if not path.exists():
        return None
    with open(path, newline='', encoding='utf-8') as f:
        rows = list(csv.reader(f))
    if not rows or rows[0] != COLUMNS:
        return None
    body = rows[1:]
    if count is not None and len(body) != count:
        return None
    to_int = lambda v: int(v) if v not in ('', None) else None
    return {'t_sample_ns': [to_int(r[2]) for r in body], 'scan_ns': [to_int(r[3]) for r in body],
            'board_seq': [to_int(r[4]) for r in body], 'segment': [to_int(r[5]) for r in body],
            'quality': [r[6] for r in body]}


def check_fallback(folder):
    """On a take with board timing: how far the arrival-only fit (what older takes get) lands from the board
    clock's times. Returns a dict in ms (offset = median error; frame_to_frame = errors about that offset)."""
    m = _manifest(folder)
    rec = read_records(folder, m)
    if rec['board_us'] is None:
        raise ValueError('this take has no board timing to check against')
    block, rows = compute(folder, m)
    _, info = read_status(folder, m)
    link = (m.get('devices') or {}).get('mat', {}).get('link') or 'usb'
    est, _ = _arrival_fit(dict(rec, board_seq=None, board_us=None, scan_us=None), info, link)
    err = sorted((e[2] - r[2]) / 1e6 for e, r in zip(est, rows) if r[6] == block['quality'])
    off = statistics.median(err)
    rel = sorted(abs(x - off) for x in err)
    return {'link': link, 'frames': len(err), 'offset_ms': round(off, 2), 'frame_to_frame_ms':
            {'p50': round(_q(rel, .5), 2), 'p95': round(_q(rel, .95), 2), 'max': round(rel[-1], 2)},
            'claimed_ms': APPROX_ACCURACY_MS['ble' if link == 'ble' else 'usb']}


def main(argv=None):
    ap = argparse.ArgumentParser(description='Work out mat frame sample times for takes (pressure_time.csv).')
    ap.add_argument('takes', nargs='*', type=Path, help='take folders')
    ap.add_argument('--all', type=Path, metavar='SESSIONS', help='every take folder directly inside SESSIONS')
    ap.add_argument('--dry-run', action='store_true', help='print what would be written, write nothing')
    ap.add_argument('--check-fallback', action='store_true',
                    help='on takes with board timing: how accurate the arrival-only fit (older takes) would '
                         'have been; writes nothing')
    args = ap.parse_args(argv)
    if args.check_fallback:
        for folder in list(args.takes) + (sorted(p for p in args.all.iterdir() if (p / 'take.json').is_file())
                                          if args.all else []):
            try:
                print(f'{folder.name}: {json.dumps(check_fallback(folder))}')
            except Exception as e:
                print(f'{folder.name}: {e}')
        return 0
    folders = list(args.takes)
    if args.all:
        folders += sorted(p for p in args.all.iterdir() if (p / 'take.json').is_file())
    if not folders:
        ap.error('give take folders or --all SESSIONS')
    status = 0
    for folder in folders:
        try:
            m = _manifest(folder)
            if m.get('stopped_at') is None:
                print(f'{folder.name}: skipped (still recording, or not stopped cleanly)')
                continue
            if args.dry_run:
                block, _ = compute(folder, m)
            else:
                block = compute_and_write(folder)
            print(f'{folder.name}: {block["method"]}, {block["quality"]}: {block["summary"]}')
        except Exception as e:                     # one bad take must not stop the others
            status = 1
            print(f'{folder.name}: FAILED: {e!r}')
    return status


if __name__ == '__main__':
    sys.exit(main())
