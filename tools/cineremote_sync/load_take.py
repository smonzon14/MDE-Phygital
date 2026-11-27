#!/usr/bin/env python3
"""Load a take recorded by session_server.py. The format is in docs/session_format.md.

    from load_take import load_take
    take = load_take('sessions/T0001_20261124_145403')
    take.pressure        # (frames, rows, cols) uint16, in take.units (mV)
    take.t_s             # (frames,) seconds since take start; take.t_ns is the exact int64: ARRIVAL times
    take.t_sample_ns     # (frames,) int64: when each frame's scan started, take clock (pressure_time.csv /
                         #   mat_time.py). Use these, not t_ns, to line the mat up with the cameras / pose3d.
    take.scan_ns         # (frames,) scan durations: take.row_t_ns() gives each row's own time
    take.time_quality    # (frames,) str per frame: 'precise' | 'relative' | 'approximate' | 'none'
    take.mat_time        # how they were worked out (take.json "mat_time"): method, quality, accuracy_ms, ...
    take.board_seq, take.board_us, take.scan_us   # the board's own timing per frame (None before schema 2)
    take.hr              # dict of arrays, one entry per notification: t_ns, t_s, bpm, rr_ms, ...
    take.beats           # dict of arrays, one entry per beat interval: t_ns, t_s, rr_ms, rejected
    take.env             # dict of arrays: t_ns, t_s, temp_c, humidity_pct (NaN where not sent)
    take.events          # list of dicts: t_ns, t_s, event, source, label
    take.mat_info        # dict of arrays from the board's I lines: t_ns, t_s, fps, scan_ms, ...
    take.manifest        # take.json
    take.warnings        # from the manifest, plus anything odd found while loading
    take.pose2d          # {'camA': {...}, 'camB': {...}} from pose2d_<cam>.csv (pose_worker.py), else {}:
                         #   t_ns, t_s, frame, pts_s, detected (n,), xy (n,33,2) px upright, visibility, presence
                         #   (n,33), names (33 landmark names)
    take.pose3d          # from pose3d.csv, else None: t_ns, t_s, frame_camA, frame_camB, xyz (n,33,3) metres in
                         #   the tag world frame (NaN where dropped), err_px (n,33) (NaN: no two-view error),
                         #   src (n,33) int: 2 two views, 1 one view, 0 interpolated, -1 none; conf (n,33) 0-1;
                         #   src and conf are None for files from before worker 1.1; names
    take.camera_geometry # cameras.json (intrinsics, camera poses, tags, world frame), else None

All times share one clock: ns since take start on the recording Mac. Most are host receipt times; mat sample
times (t_sample_ns) and pose times are when things happened. take.unix_ns(t_ns) converts to Unix time.
pandas users: pd.DataFrame(take.hr), pd.DataFrame(take.events).

Command line:
    python load_take.py sessions/T0001_...                       # summary
    python load_take.py sessions/T0001_... --npz [out.npz]       # all arrays in one .npz
    python load_take.py sessions/T0001_... --frames-csv out.csv  # per-frame sum / active cells / peak

read_manifest, pressure_times_ns and read_csv need only the standard library; the rest needs numpy.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path
import re
import struct
import sys

FORMAT = 'mde-take'
SUPPORTED_SCHEMA = 2
BOARD_FIELDS = ('board_seq', 'board_us', 'scan_us')     # schema 2: after the values in every record


class TakeFormatError(ValueError):
    pass


# ---- stdlib-only helpers --------------------------------------------------------------

def read_manifest(folder):
    folder = Path(folder)
    path = folder / 'take.json'
    if not path.is_file():
        if (folder / 'session.json').is_file():
            raise TakeFormatError(f'{folder} is an old-format take (session.json + pressure_frames.jsonl); '
                                  'load_take.py reads take.json takes only')
        raise TakeFormatError(f'No take.json in {folder}')
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if manifest.get('format') != FORMAT:
        raise TakeFormatError(f'{path}: format is {manifest.get("format")!r}, expected {FORMAT!r}')
    if int(manifest.get('schema_version', 0)) > SUPPORTED_SCHEMA:
        raise TakeFormatError(f'{path}: schema_version {manifest["schema_version"]} is newer than this loader '
                              f'({SUPPORTED_SCHEMA}); update load_take.py')
    return manifest


def stream_info(manifest, name):
    for entry in manifest.get('streams', []):
        if entry.get('name') == name:
            return entry
    return None


def has_board_timing(entry):
    """True for schema-2 pressure records (t_ns, values, board_seq, board_us, scan_us)."""
    names = [f.get('name') for f in entry.get('fields') or []]
    return all(k in names for k in BOARD_FIELDS)


def pressure_dtype(entry):
    """numpy dtype of one pressure.bin record."""
    import numpy as np
    rows, cols = int(entry['rows']), int(entry['cols'])
    fields = [('t_ns', '<i8'), ('values', '<u2', (rows, cols))]
    if has_board_timing(entry):
        fields += [('board_seq', '<u4'), ('board_us', '<i8'), ('scan_us', '<u4')]
    return np.dtype(fields)


def pressure_file(folder, manifest):
    """(path, rows, cols, record_bytes, complete_records, leftover_bytes)."""
    entry = stream_info(manifest, 'pressure')
    if entry is None:
        raise TakeFormatError('take.json lists no pressure stream')
    rows, cols, record = int(entry['rows']), int(entry['cols']), int(entry['record_bytes'])
    expected = 8 + 2 * rows * cols + (16 if has_board_timing(entry) else 0)
    if record != expected or entry.get('header_bytes', 0) != 0:
        raise TakeFormatError(f'Unexpected pressure layout: {record} bytes per record for {rows}x{cols}')
    path = Path(folder) / entry['file']
    size = path.stat().st_size if path.exists() else 0
    return path, rows, cols, record, size // record, size % record


def pressure_times_ns(folder, manifest=None):
    """t_ns of every complete pressure record, as a list of ints (no numpy needed)."""
    manifest = manifest or read_manifest(folder)
    path, _, _, record, count, _ = pressure_file(folder, manifest)
    out = []
    if count == 0:
        return out
    per_chunk = max(1, (1 << 20) // record)
    with open(path, 'rb') as f:
        while len(out) < count:
            chunk = f.read(record * min(per_chunk, count - len(out)))
            n = len(chunk) // record
            if n == 0:
                break
            out.extend(struct.unpack_from('<q', chunk, i * record)[0] for i in range(n))
    return out


def read_csv(folder, name, manifest=None):
    """(header, rows, problems) for one CSV stream, or None if the take doesn't have it.
    Only complete lines count: a last line cut off by a crash is dropped and reported."""
    manifest = manifest or read_manifest(folder)
    entry = stream_info(manifest, name)
    if entry is None:
        return None
    path = Path(folder) / entry['file']
    problems = []
    if not path.exists():
        return [], [], [f'{entry["file"]} is missing']
    text = path.read_text(encoding='utf-8', errors='replace')
    if text and not text.endswith('\n'):
        text = text[:text.rfind('\n') + 1]
        problems.append(f'{entry["file"]}: incomplete last line ignored')
    rows = list(csv.reader(io.StringIO(text)))
    header, body = (rows[0], rows[1:]) if rows else ([], [])
    good = [r for r in body if len(r) == len(header)]
    if len(good) != len(body):
        problems.append(f'{entry["file"]}: {len(body) - len(good)} malformed row(s) ignored')
    return header, good, problems


def parse_info_line(line):
    out = {}
    for item in line.split(',')[1:]:
        key, sep, value = item.partition('=')
        if sep:
            out[key] = float(value) if re.fullmatch(r'-?\d+(\.\d+)?', value) else value
    return out


# ---- numpy loader ---------------------------------------------------------------------

class Take:
    """Everything in one take folder. Build it with load_take()."""

    def __init__(self, folder, manifest):
        self.folder = Path(folder)
        self.manifest = manifest
        self.take_id = manifest.get('take_id')
        self.warnings = list(manifest.get('warnings') or [])
        self.t_ns = self.t_s = self.pressure = None
        self.t_sample_ns = self.t_sample_s = self.scan_ns = self.time_quality = None
        self.mat_time = None
        self.board_seq = self.board_us = self.scan_us = None
        self.rows = self.cols = self.units = None
        self.hr = self.beats = self.env = self.mat_info = None
        self.events, self.status = [], []
        self.pose2d, self.pose3d, self.camera_geometry = {}, None, None

    @property
    def stopped_cleanly(self):
        return self.manifest.get('stopped_at') is not None

    @property
    def duration_s(self):
        stop = self.manifest.get('clock', {}).get('stop_t_ns')
        if stop is not None:
            return stop / 1e9
        return float(self.t_s[-1]) if self.t_s is not None and len(self.t_s) else 0.0

    def unix_ns(self, t_ns):
        """Unix time (ns) of take times (t_ns): anchor_unix_ns + t_ns."""
        import numpy as np
        return int(self.manifest['clock']['anchor_unix_ns']) + np.asarray(t_ns, dtype=np.int64)

    def row_t_ns(self):
        """(frames, rows) int64: when each row of each frame was read (the middle of its share of the scan).
        The board reads the rows one after another, so in one frame row 18 is ~60 ms younger than row 1."""
        import numpy as np
        r = (np.arange(self.rows) + 0.5) / self.rows
        return (self.t_sample_ns[:, None] + np.round(self.scan_ns[:, None] * r[None, :])).astype(np.int64)

    def __repr__(self):
        n = 0 if self.pressure is None else len(self.pressure)
        return (f'<Take {self.take_id}: {n} frames {self.rows}x{self.cols} {self.units}, '
                f'{0 if self.hr is None else len(self.hr["t_ns"])} HR, {len(self.events)} events>')


def _ints(values):
    import numpy as np
    return np.array([int(v) for v in values], dtype=np.int64)


def _objects(items):
    """1-D object array (one Python list per entry), whatever the list lengths."""
    import numpy as np
    out = np.empty(len(items), dtype=object)
    for i, item in enumerate(items):
        out[i] = item
    return out


def _floats(values):
    import numpy as np
    return np.array([float(v) if v not in ('', None) else np.nan for v in values], dtype=np.float64)


def _landmark_table(path, keys):
    """A pose CSV -> (columns dict, landmark names in column order, number of rows); keys: the per-landmark
    column suffixes, e.g. ('x', 'y', 'vis', 'pres')."""
    with open(path, newline='', encoding='utf-8') as f:
        rows = list(csv.reader(f))
    head, rows = rows[0], rows[1:]
    names = [h[:-2] for h in head if h.endswith('_x') and all(f'{h[:-2]}_{k}' in head for k in keys)]
    cols = {h: [r[i] if i < len(r) else '' for r in rows] for i, h in enumerate(head)}
    return cols, names, len(rows)


def read_pose2d(path):
    """pose2d_<cam>.csv (pose_worker.py) -> dict of numpy arrays; NaN where no person was found."""
    import numpy as np
    cols, names, n = _landmark_table(path, ('x', 'y', 'vis', 'pres'))
    t = _ints(cols['t_ns'])
    xy = np.stack([np.stack([_floats(cols[f'{nm}_x']), _floats(cols[f'{nm}_y'])], axis=-1) for nm in names], axis=1)
    return {'t_ns': t, 't_s': t / 1e9, 'frame': _ints(cols['frame']), 'pts_s': _floats(cols['pts_s']),
            'detected': np.array([v == '1' for v in cols['detected']]), 'xy': xy.reshape(n, len(names), 2),
            'visibility': np.stack([_floats(cols[f'{nm}_vis']) for nm in names], axis=1).reshape(n, len(names)),
            'presence': np.stack([_floats(cols[f'{nm}_pres']) for nm in names], axis=1).reshape(n, len(names)),
            'names': names}


def read_pose3d(path):
    """pose3d.csv (pose_worker.py) -> dict of numpy arrays; NaN where a point was dropped. Columns are found by
    name; src / conf (worker 1.1+) are None for older files."""
    import numpy as np
    cols, names, n = _landmark_table(path, ('x', 'y', 'z', 'err_px'))
    t = _ints(cols['t_ns'])
    xyz = np.stack([np.stack([_floats(cols[f'{nm}_{k}']) for k in 'xyz'], axis=-1) for nm in names], axis=1)
    xyz = xyz.reshape(n, len(names), 3)
    src = conf = None
    if names and all(f'{nm}_src' in cols and f'{nm}_conf' in cols for nm in names):
        have = np.isfinite(xyz[..., 0])
        s = np.stack([_floats(cols[f'{nm}_src']) for nm in names], axis=1).reshape(n, len(names))
        src = np.where(have & np.isfinite(s), np.nan_to_num(s, nan=-1), -1).astype(np.int8)
        conf = np.where(have, np.stack([_floats(cols[f'{nm}_conf']) for nm in names], axis=1).reshape(n, len(names)),
                        np.nan)
    return {'t_ns': t, 't_s': t / 1e9,
            'frame_camA': np.array([int(v) if v else -1 for v in cols['frame_camA']]),
            'frame_camB': np.array([int(v) if v else -1 for v in cols['frame_camB']]),
            'xyz': xyz,
            'err_px': np.stack([_floats(cols[f'{nm}_err_px']) for nm in names], axis=1).reshape(n, len(names)),
            'src': src, 'conf': conf, 'names': names}


TIME_COLUMNS = ['record', 't_ns', 't_sample_ns', 'scan_ns', 'board_seq', 'segment', 'quality']


def read_time_file(folder, count):
    """pressure_time.csv -> list of rows [record, t_ns, t_sample_ns, scan_ns, board_seq, segment, quality] with
    ints where present ('' -> None), or None if missing or not one row per pressure record."""
    path = Path(folder) / 'pressure_time.csv'
    if not path.exists():
        return None
    with open(path, newline='', encoding='utf-8') as f:
        rows = list(csv.reader(f))
    if not rows or rows[0] != TIME_COLUMNS or len(rows) - 1 != count:
        return None
    conv = lambda v: int(v) if v not in ('', None) else None
    return [[conv(r[0]), conv(r[1]), conv(r[2]), conv(r[3]), conv(r[4]), conv(r[5]), r[6]] for r in rows[1:]]


def _load_sample_times(take, count):
    """take.t_sample_ns / scan_ns / time_quality / mat_time: from pressure_time.csv when it matches the current
    method version, else worked out now with mat_time.py (not saved). Anything short of precise gets a warning,
    so approximate times are never taken for measured ones."""
    import numpy as np
    try:
        import mat_time
    except ImportError:
        mat_time = None
    block = take.manifest.get('mat_time')
    rows, note = None, ''
    if block is not None and (mat_time is None or block.get('version') == mat_time.VERSION):
        rows = read_time_file(take.folder, count)
    if rows is None and mat_time is not None:
        block, rows = mat_time.compute(take.folder, take.manifest)
        rows = [[None if v == '' else v for v in r] for r in rows]
        note = ' (worked out while loading; run mat_time.py on the take to save pressure_time.csv)'
    if rows is None:
        take.warnings.append('No mat sample times (pressure_time.csv missing, mat_time.py not found): '
                             't_ns are arrival times only.')
        return
    take.mat_time = block
    t_ns = take.t_ns.tolist()
    fallback_scan = int(round(np.median([r[3] for r in rows if r[3] is not None]))) if any(
        r[3] is not None for r in rows) else 0
    take.t_sample_ns = np.array([r[2] if r[2] is not None else t for r, t in zip(rows, t_ns)], dtype=np.int64)
    take.scan_ns = np.array([r[3] if r[3] is not None else fallback_scan for r in rows], dtype=np.int64)
    take.time_quality = np.array([r[6] for r in rows], dtype=str)
    take.t_sample_s = take.t_sample_ns / 1e9
    quality = (block or {}).get('quality')
    if quality in ('approximate', 'relative'):
        text = block.get('summary', f'Mat sample times are {quality}.') + note
        if block.get('summary') not in take.warnings:
            take.warnings.append(text)
    elif note:
        take.warnings.append('Mat sample times' + note)


def load_take(folder, mmap=False):
    """Read a take folder. With mmap=True the pressure array is a read-only memory map
    (useful for long takes); otherwise it is an ordinary in-memory array."""
    import numpy as np
    folder = Path(folder)
    manifest = read_manifest(folder)
    take = Take(folder, manifest)
    if not take.stopped_cleanly:
        take.warnings.append('Take was not stopped cleanly (no stop time in take.json); '
                             'counts come from the files.')

    # pressure
    path, rows, cols, record, count, leftover = pressure_file(folder, manifest)
    entry = stream_info(manifest, 'pressure')
    take.rows, take.cols, take.units = rows, cols, entry.get('units')
    dtype = pressure_dtype(entry)
    assert dtype.itemsize == record
    if leftover:
        take.warnings.append(f'{path.name} ends with a partial record ({leftover} bytes ignored).')
    if entry.get('count') is not None and entry['count'] != count:
        take.warnings.append(f'take.json says {entry["count"]} pressure frames, {path.name} holds {count}.')
    if count == 0:
        records = np.zeros(0, dtype=dtype)
    elif mmap:
        records = np.memmap(path, dtype=dtype, mode='r', shape=(count,))
    else:
        records = np.fromfile(path, dtype=dtype, count=count)
    take.t_ns = records['t_ns'] if mmap else records['t_ns'].copy()
    take.pressure = records['values'] if mmap else np.ascontiguousarray(records['values'])
    take.t_s = take.t_ns / 1e9
    if has_board_timing(entry):
        take.board_seq, take.board_us, take.scan_us = (np.array(records[k]) for k in BOARD_FIELDS)
    _load_sample_times(take, count)

    def table(name):
        result = read_csv(folder, name, manifest)
        if result is None:
            return None, None
        header, rows_, problems = result
        take.warnings.extend(problems)
        entry_ = stream_info(manifest, name)
        if entry_.get('count') is not None and entry_['count'] != len(rows_):
            take.warnings.append(f'take.json says {entry_["count"]} rows in {entry_["file"]}, '
                                 f'found {len(rows_)}.')
        cols_ = {h: [r[i] for r in rows_] for i, h in enumerate(header)}
        return cols_, len(rows_)

    # heart rate: one entry per notification, and one per beat interval
    cols_, n = table('hr')
    if cols_ is not None:
        def split(text, conv):
            return [conv(x) for x in text.split(';')] if text else []
        rr = [split(x, float) for x in cols_['rr_ms']]
        bad = [split(x, lambda v: v == '1') for x in cols_['rr_rejected']]
        t = _ints(cols_['t_ns'])
        take.hr = {
            't_ns': t, 't_s': t / 1e9, 'bpm': _ints(cols_['bpm']),
            'rr_ms': _objects(rr), 'rr_rejected': _objects(bad),
            'flags': np.array([int(x, 16) for x in cols_['flags']], dtype=np.int64),
            'contact': np.array(cols_['contact'], dtype=str), 'energy_kj': _floats(cols_['energy_kj']),
            'raw_hex': np.array(cols_['raw_hex'], dtype=str),
        }
        # The last interval in a notification ends (about) when it arrived; earlier ones count back from it
        # (the tools/hr_monitor rule). These beat times are estimates.
        beat_t, beat_rr, beat_bad, beat_row = [], [], [], []
        for row, (t_end, intervals, rejected) in enumerate(zip(t.tolist(), rr, bad)):
            tb, items = t_end, []
            for ms, is_bad in zip(reversed(intervals), reversed(rejected)):
                items.append((tb, ms, is_bad))
                tb -= int(round(ms * 1e6))
            for tb_, ms, is_bad in reversed(items):
                beat_t.append(tb_)
                beat_rr.append(ms)
                beat_bad.append(is_bad)
                beat_row.append(row)
        bt = np.array(beat_t, dtype=np.int64)
        take.beats = {'t_ns': bt, 't_s': bt / 1e9, 'rr_ms': np.array(beat_rr, dtype=np.float64),
                      'rejected': np.array(beat_bad, dtype=bool), 'hr_row': np.array(beat_row, dtype=np.int64)}

    # environment
    cols_, n = table('env')
    if cols_ is not None:
        t = _ints(cols_['t_ns'])
        take.env = {'t_ns': t, 't_s': t / 1e9, 'temp_c': _floats(cols_['temp_c']),
                    'humidity_pct': _floats(cols_['humidity_pct'])}

    # events
    cols_, n = table('events')
    if cols_ is not None:
        take.events = [{'t_ns': int(t), 't_s': int(t) / 1e9, 'event': e, 'source': s, 'label': l}
                       for t, e, s, l in zip(cols_['t_ns'], cols_['event'], cols_['source'], cols_['label'])]

    # mat status lines (I, C, ...) verbatim, plus the I lines as columns
    cols_, n = table('mat_status')
    if cols_ is not None:
        take.status = [{'t_ns': int(t), 't_s': int(t) / 1e9, 'line': line}
                       for t, line in zip(cols_['t_ns'], cols_['line'])]
        info = [(s['t_ns'], parse_info_line(s['line'])) for s in take.status if s['line'].startswith('I,')]
        keys = sorted({k for _, d in info for k in d})
        t = np.array([ti for ti, _ in info], dtype=np.int64)
        take.mat_info = {'t_ns': t, 't_s': t / 1e9}
        for k in keys:
            values = [d.get(k) for _, d in info]
            if all(isinstance(v, float) or v is None for v in values):
                take.mat_info[k] = np.array([np.nan if v is None else v for v in values], dtype=np.float64)
            else:
                take.mat_info[k] = np.array(['' if v is None else str(v) for v in values], dtype=str)

    # 2D / 3D skeleton and camera geometry (pose_worker.py), when the take has been processed
    for slot in ('camA', 'camB'):
        path = folder / f'pose2d_{slot}.csv'
        if path.exists():
            try:
                take.pose2d[slot] = read_pose2d(path)
            except (OSError, ValueError, KeyError) as e:
                take.warnings.append(f'{path.name} unreadable: {e}')
    if (folder / 'pose3d.csv').exists():
        try:
            take.pose3d = read_pose3d(folder / 'pose3d.csv')
        except (OSError, ValueError, KeyError) as e:
            take.warnings.append(f'pose3d.csv unreadable: {e}')
    if (folder / 'cameras.json').exists():
        try:
            take.camera_geometry = json.loads((folder / 'cameras.json').read_text(encoding='utf-8'))
        except (OSError, ValueError) as e:
            take.warnings.append(f'cameras.json unreadable: {e}')
    return take


# ---- exports --------------------------------------------------------------------------

def frame_summary(take, threshold=50):
    """Per frame: sum of values, cells above threshold, peak (what pressure_summary.csv used to hold)."""
    import numpy as np
    flat = take.pressure.reshape(len(take.pressure), -1)
    out = {'frame': np.arange(len(flat)), 't_ns': take.t_ns}
    if take.t_sample_ns is not None:
        out.update(t_sample_ns=take.t_sample_ns, time_quality=take.time_quality)
    return {**out,
            'sum': flat.sum(axis=1, dtype=np.int64), f'cells_gt_{threshold}': (flat > threshold).sum(axis=1),
            'peak': flat.max(axis=1) if len(flat) else np.zeros(0, dtype=np.uint16)}


def export_npz(take, path):
    """Every stream as plain arrays in one compressed .npz (np.load needs no allow_pickle)."""
    import numpy as np
    arrays = {'pressure': np.asarray(take.pressure), 't_ns': np.asarray(take.t_ns),
              'manifest_json': np.array(json.dumps(take.manifest))}
    if take.t_sample_ns is not None:
        arrays.update(t_sample_ns=take.t_sample_ns, scan_ns=take.scan_ns, time_quality=take.time_quality,
                      mat_time_json=np.array(json.dumps(take.mat_time)))
    if take.board_us is not None:
        arrays.update(board_seq=take.board_seq, board_us=take.board_us, scan_us=take.scan_us)
    if take.hr is not None:
        arrays.update(hr_t_ns=take.hr['t_ns'], hr_bpm=take.hr['bpm'], beat_t_ns=take.beats['t_ns'],
                      beat_rr_ms=take.beats['rr_ms'], beat_rejected=take.beats['rejected'])
    if take.env is not None:
        arrays.update(env_t_ns=take.env['t_ns'], env_temp_c=take.env['temp_c'],
                      env_humidity_pct=take.env['humidity_pct'])
    arrays.update(event_t_ns=np.array([e['t_ns'] for e in take.events], dtype=np.int64),
                  event_name=np.array([e['event'] for e in take.events], dtype=str),
                  event_source=np.array([e['source'] for e in take.events], dtype=str),
                  event_label=np.array([e['label'] for e in take.events], dtype=str))
    for slot, p2 in take.pose2d.items():
        arrays.update({f'pose2d_{slot}_t_ns': p2['t_ns'], f'pose2d_{slot}_xy': p2['xy'],
                       f'pose2d_{slot}_visibility': p2['visibility'], f'pose2d_{slot}_presence': p2['presence']})
    if take.pose3d is not None:
        arrays.update(pose3d_t_ns=take.pose3d['t_ns'], pose3d_xyz=take.pose3d['xyz'], pose3d_err_px=take.pose3d['err_px'])
        if take.pose3d.get('src') is not None:
            arrays.update(pose3d_src=take.pose3d['src'], pose3d_conf=take.pose3d['conf'])
    if take.pose2d or take.pose3d is not None:
        names = (take.pose3d or next(iter(take.pose2d.values())))['names']
        arrays['pose_landmark_names'] = np.array(names, dtype=str)
    np.savez_compressed(path, **arrays)


def summary(take):
    import numpy as np
    m = take.manifest
    lines = [f'{take.take_id}  ({"stopped cleanly" if take.stopped_cleanly else "NOT stopped cleanly"})',
             f'  started {m.get("started_at")}, {take.duration_s:.1f} s, started by {m.get("record_source")}']
    n = len(take.t_ns)
    if n > 1:
        dt = np.diff(take.t_ns) / 1e6
        lines.append(f'  pressure: {n} frames {take.rows}x{take.cols} {take.units}, '
                     f'{(n - 1) / ((take.t_ns[-1] - take.t_ns[0]) / 1e9):.1f} fps '
                     f'(median interval {np.median(dt):.1f} ms, longest {dt.max():.0f} ms)')
    else:
        lines.append(f'  pressure: {n} frames')
    mt = take.mat_time
    if mt:
        acc = mt.get('accuracy_ms') or {}
        text = f'  mat sample times: {mt.get("method")}, {mt.get("quality")}'
        if acc.get('absolute') is not None:
            text += f' (±{acc["absolute"]} ms against the take clock)'
        if mt.get('skipped_frames'):
            text += f', {mt["skipped_frames"]} frame(s) skipped by the board'
        lines.append(text)
    if take.hr is not None:
        bpm = take.hr['bpm']
        text = f'  heart rate: {len(bpm)} notifications'
        if len(bpm):
            text += (f', {bpm.min()}-{bpm.max()} bpm (mean {bpm.mean():.1f}), {len(take.beats["rr_ms"])} beat '
                     f'intervals ({int(take.beats["rejected"].sum())} rejected)')
        lines.append(text)
    if take.env is not None and len(take.env['t_ns']):
        temp, hum = take.env['temp_c'], take.env['humidity_pct']
        parts = []
        if np.isfinite(temp).any():
            parts.append(f'{np.nanmin(temp):.2f}-{np.nanmax(temp):.2f} C')
        if np.isfinite(hum).any():
            parts.append(f'{np.nanmin(hum):.1f}-{np.nanmax(hum):.1f} %RH')
        lines.append(f'  environment: {len(take.env["t_ns"])} rows' + (', ' + ', '.join(parts) if parts else ''))
    lines.append(f'  mat status lines: {len(take.status)}')
    lines.append('  events: ' + ', '.join(f'{e["event"]}@{e["t_s"]:.2f}s' + (f' "{e["label"]}"' if e['event'] == 'marker' else '')
                                         for e in take.events))
    for slot, p2 in take.pose2d.items():
        lines.append(f'  pose 2D {slot}: {len(p2["t_ns"])} frames, person in {100 * p2["detected"].mean():.0f}%')
    if take.pose3d is not None:
        ok = np.isfinite(take.pose3d['xyz'][..., 0])
        text = (f'  pose 3D: {len(take.pose3d["t_ns"])} frames, {int(ok.any(axis=1).sum())} with points, '
                f'{100 * ok.mean():.0f}% of landmarks')
        src = take.pose3d.get('src')
        if src is not None and ok.any():
            text += ' (' + ', '.join(f'{100 * (src == v).sum() / ok.sum():.0f}% {k}' for v, k in
                                     ((2, 'two views'), (1, 'one view'), (0, 'interpolated'))) + ')'
        lines.append(text)
    for w in take.warnings:
        lines.append(f'  WARNING: {w}')
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description='Summarize or export a take recorded by session_server.py')
    ap.add_argument('take', type=Path, help='take folder (holds take.json)')
    ap.add_argument('--npz', nargs='?', const='', metavar='OUT', help='export every stream to .npz '
                    '(default: <take>/<take_id>.npz)')
    ap.add_argument('--frames-csv', type=Path, metavar='OUT', help='per-frame sum / active cells / peak as CSV')
    ap.add_argument('--threshold', type=int, default=50, help='active-cell threshold for --frames-csv (default 50)')
    args = ap.parse_args(argv)
    try:
        take = load_take(args.take)
    except TakeFormatError as e:
        ap.error(str(e))
    print(summary(take))
    if args.npz is not None:
        out = Path(args.npz) if args.npz else take.folder / f'{take.take_id}.npz'
        export_npz(take, out)
        print(f'Wrote {out}')
    if args.frames_csv:
        table = frame_summary(take, args.threshold)
        with args.frames_csv.open('w', newline='') as f:
            w = csv.writer(f, lineterminator='\n')
            w.writerow(list(table))
            w.writerows(zip(*(v.tolist() for v in table.values())))
        print(f'Wrote {args.frames_csv}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
