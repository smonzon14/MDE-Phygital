"""Playback of a past take in the dashboard: one take's data over HTTP, for static/playback.js.

GET /api/playback/<take_id>/summary               everything small, as JSON (see Playback.summary)
GET /api/playback/<take_id>/pose3d.bin            the 3D skeleton, binary (POSE3D_LAYOUT)
GET /api/playback/<take_id>/pressure_index.bin    float64 little-endian: sample time (t_s) of every pressure record
GET /api/playback/<take_id>/file/<name>           pressure.bin and the take's clips, with HTTP Range
GET /api/playback/<take_id>/prediction?id=<path>  a model's predicted skeleton for the take (ml/runs, see
                                                  ml/mat2pose/predictions.py); listed in the summary

Take ids are checked like Orchestrator.reveal: letters, digits, '_', '-', '.'; a folder directly inside the
sessions folder, not a symlink. The file endpoint serves an allow-list only (FILE_RE), never anything else in
the take folder (take.json, CSVs) and never anything outside it.
"""
from __future__ import annotations

import csv
from array import array
import json
from pathlib import Path
import re
import struct
import sys
import threading
from urllib.parse import quote, unquote

import load_take
import matreg

TAKE_ID_RE = re.compile(r'[A-Za-z0-9_.-]{1,80}')
SLOTS = ('camA', 'camB')
CHUNK = 256 * 1024
POSE3D_MAGIC = b'MDEP3D2\0'
POSE3D_LAYOUT = ('little-endian: 8 bytes magic "MDEP3D2\\0", uint32 n (frames), uint32 m (landmarks); '
                 'float64 t_s[n] at 16; float32 xyz[n][m][3] (m, NaN = dropped) at 16 + 8n; float32 err_px[n][m] '
                 '(NaN = dropped) at 16 + 8n + 12nm; uint8 src[n][m] (2 two cameras, 1 one camera, 0 interpolated, '
                 '255 unknown) at 16 + 8n + 16nm; float32 conf[n][m] (NaN unknown) at 16 + 8n + 17nm')
PRESSURE_INDEX_LAYOUT = ('little-endian float64 t_s[count]: every complete record\'s sample time (scan start, '
                         'pressure_time.csv) on the take clock, or its arrival time when unknown')
CAM_COLORS = {'camA': '#fca50a', 'camB': '#4cc9f0'}


class HttpError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def file_re(take_id):
    """The files the file endpoint may serve for a take."""
    t = re.escape(take_id)
    return re.compile(rf'(pressure\.bin|{t}_cam[AB](_[0-9]{{1,3}})?\.(mov|mp4|m4v)|overlay_cam[AB]\.mp4)')


def parse_range(header, size):
    """'bytes=a-b' -> (start, end) inclusive, clamped to the file; None for no header. Raises HttpError(416)
    for anything else: several ranges, bad syntax, or a start beyond the end."""
    if header is None:
        return None
    m = re.fullmatch(r'\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*', header)
    if not m or (not m.group(1) and not m.group(2)):
        raise HttpError(416, 'unsupported Range (one byte range only)')
    if not m.group(1):                                   # suffix: the last n bytes
        n = int(m.group(2))
        if n == 0 or size == 0:
            raise HttpError(416, 'empty range')
        return max(0, size - n), size - 1
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else size - 1
    if start >= size or end < start:
        raise HttpError(416, 'range outside the file')
    return start, min(end, size - 1)


def _floats(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


class Playback:
    name = 'playback'
    prefixes = ('/api/playback/',)

    def __init__(self, output, here, ml_runs=None):
        self.output = Path(output)
        self.here = Path(here)
        self.ml_runs = Path(ml_runs) if ml_runs else Path(here).resolve().parents[1] / 'ml' / 'runs'
        self._cache = {}                 # (kind, path) -> (mtime_ns, size, value)
        self._lock = threading.Lock()

    # -- extension protocol
    def start(self):
        pass

    def close(self):
        pass

    def status(self):
        return None

    def handle(self, h, method, path, query, body):
        m = re.fullmatch(r'/api/playback/([^/]+)/(summary|pose3d\.bin|pressure_index\.bin|prediction|'
                         r'prediction_posture|file/([^/]+))', path)
        if not m or method != 'GET':
            return False
        try:
            folder = self.take_folder(unquote(m.group(1)))
            what = m.group(2)
            if what == 'summary':
                h._reply(200, self.summary(folder))
            elif what == 'pose3d.bin':
                self._send_bytes(h, self.pose3d_bin(folder))
            elif what == 'pressure_index.bin':
                self._send_bytes(h, self.pressure_index(folder))
            elif what == 'prediction':
                self._send_bytes(h, self.prediction_path(folder.name, (query.get('id') or [''])[0]).read_bytes())
            elif what == 'prediction_posture':
                path = self.prediction_path(folder.name, (query.get('id') or [''])[0])
                doc = self._read_posture(path.with_name(f'{folder.name}.posture.json'))
                if doc is None:
                    raise HttpError(404, 'no posture labels for this prediction (python -m mat2pose.posture --run)')
                h._reply(200, doc)
            else:
                self._send_file(h, folder, unquote(m.group(3)))
        except HttpError as e:
            if e.code == 416 and getattr(e, 'size', None) is not None:
                h.send_response(416)
                h.send_header('Content-Range', f'bytes */{e.size}')
                h.send_header('Content-Length', '0')
                h.end_headers()
            else:
                h._reply(e.code, {'ok': False, 'message': str(e)})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            pass
        return True

    # -- which folder, which file
    def take_folder(self, take_id):
        if not TAKE_ID_RE.fullmatch(take_id or '') or take_id in ('.', '..'):
            raise HttpError(400, 'invalid take id')
        root = self.output.resolve()
        target = root / take_id
        try:
            real = target.resolve(strict=True)
        except (OSError, RuntimeError):
            raise HttpError(404, f'no take {take_id}') from None
        if real.parent != root or target.is_symlink() or not real.is_dir() or not (real / 'take.json').is_file():
            raise HttpError(404, f'no take {take_id}')
        return real

    # -- model predictions (ml/runs/<run>/[fold_<x>/]predictions/<take_id>.bin + .json)
    def predictions(self, take_id):
        """The models that have predictions for this take, newest first."""
        root = self.ml_runs
        if not root.is_dir():
            return []
        out = []
        for meta_path in list(root.glob(f'*/predictions/{take_id}.json')) + list(root.glob(f'*/*/predictions/{take_id}.json')):
            try:
                meta = json.loads(meta_path.read_text(encoding='utf-8'))
                rel = meta_path.with_suffix('.bin').relative_to(root).as_posix()
                self.prediction_path(take_id, rel)
            except (OSError, ValueError, HttpError):
                continue
            m = meta.get('metrics') or {}
            out.append({'id': rel, 'run': meta.get('run') or rel.split('/predictions/')[0],
                        'in_training': bool(meta.get('in_training')), 'joints': meta.get('joints') or [],
                        'frames': meta.get('frames'), 'mpjpe_mm': m.get('mpjpe_mm'),
                        'pa_mpjpe_mm': m.get('pa_mpjpe_mm'), 'pck_150': m.get('pck@150mm'),
                        'per_joint_mm': m.get('per_joint_mm'), 'trained_in_frame': meta.get('trained_in_frame'),
                        'off_mat_s': meta.get('off_mat_s') or [],
                        'has_posture': meta_path.with_name(f'{take_id}.posture.json').is_file(),
                        'created_at': meta.get('created_at') or ''})
        out.sort(key=lambda d: d['created_at'], reverse=True)
        return out

    def prediction_path(self, take_id, rel):
        """A predictions file of this take inside ml/runs, or HttpError: only <run>/[fold/]predictions/<take>.bin."""
        parts = (rel or '').split('/')
        if not (3 <= len(parts) <= 4 and parts[-2] == 'predictions' and parts[-1] == f'{take_id}.bin'
                and all(re.fullmatch(r'[A-Za-z0-9_.-]{1,120}', x) and x not in ('.', '..') for x in parts)):
            raise HttpError(404, 'not a prediction of this take')
        root = self.ml_runs.resolve()
        path = (root / rel)
        try:
            real = path.resolve(strict=True)
        except (OSError, RuntimeError):
            raise HttpError(404, 'no such prediction') from None
        if root not in real.parents or not real.is_file():
            raise HttpError(404, 'no such prediction')
        return real

    @staticmethod
    def _read_posture(path):
        """A posture.json (ml/mat2pose/posture.py) cut to what the timeline draws, or None."""
        try:
            doc = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        if not isinstance(doc, dict) or doc.get('format') != 'mde-posture':
            return None
        return {k: doc.get(k) for k in ('source', 'colors', 'segments', 'events', 'summary')}

    def _file(self, folder, name):
        if not file_re(folder.name).fullmatch(name or ''):
            raise HttpError(404, 'not a playable file of this take')
        path = folder / name
        if path.is_symlink() or not path.is_file() or path.resolve().parent != folder:
            raise HttpError(404, f'{name} is not in the take folder')
        return path

    # -- responses
    def _send_bytes(self, h, data, content_type='application/octet-stream'):
        h.send_response(200)
        h.send_header('Content-Type', content_type)
        h.send_header('Content-Length', str(len(data)))
        h.send_header('Cache-Control', 'no-store')
        h.end_headers()
        h.wfile.write(data)

    def _send_file(self, h, folder, name):
        path = self._file(folder, name)
        size = path.stat().st_size
        try:
            rng = parse_range(h.headers.get('Range'), size)
        except HttpError as e:
            e.size = size
            raise
        ctype = 'video/mp4' if name.lower().endswith(('.mov', '.mp4', '.m4v')) else 'application/octet-stream'
        start, end = rng if rng else (0, size - 1)
        length = max(0, end - start + 1)
        h.send_response(206 if rng else 200)
        h.send_header('Content-Type', ctype)
        h.send_header('Accept-Ranges', 'bytes')
        h.send_header('Content-Length', str(length))
        if rng:
            h.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        h.send_header('Cache-Control', 'no-store')
        h.end_headers()
        h.close_connection = True
        with open(path, 'rb') as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    break
                h.wfile.write(chunk)
                left -= len(chunk)

    # -- cached readers
    def _cached(self, kind, path, build):
        try:
            st = path.stat()
        except OSError:
            return None
        key = (kind, str(path))
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
                return hit[2]
        value = build()
        with self._lock:
            if len(self._cache) > 16:
                self._cache.clear()
            self._cache[key] = (st.st_mtime_ns, st.st_size, value)
        return value

    def pose3d_bin(self, folder):
        path = folder / 'pose3d.csv'
        if not path.is_file():
            raise HttpError(404, 'this take has no 3D skeleton (pose3d.csv)')
        return self._cached('pose3d', path, lambda: self._pose3d(path))

    @staticmethod
    def _pose3d(path):
        with open(path, newline='', encoding='utf-8') as f:
            rows = list(csv.reader(f))
        head, rows = rows[0], rows[1:]
        names = [c[:-2] for c in head if c.endswith('_x') and f'{c[:-2]}_err_px' in head]
        idx = {c: i for i, c in enumerate(head)}
        it = idx['t_ns']
        cols = [(idx[f'{n}_x'], idx[f'{n}_y'], idx[f'{n}_z'], idx[f'{n}_err_px'], idx.get(f'{n}_src'),
                 idx.get(f'{n}_conf')) for n in names]
        nan = float('nan')
        t, xyz, err, src, conf = array('d'), array('f'), array('f'), array('B'), array('f')

        def num(row, i):
            try:
                v = row[i]
                return float(v) if v != '' else nan
            except (IndexError, ValueError):
                return nan
        good = 0
        for r in rows:
            if len(r) != len(head):
                continue                                   # a row cut off by a crash
            try:
                t.append(int(r[it]) / 1e9)
            except ValueError:
                continue
            for ix, iy, iz, ie, isrc, iconf in cols:
                xyz.extend((num(r, ix), num(r, iy), num(r, iz)))
                err.append(num(r, ie))
                v = num(r, isrc) if isrc is not None else nan
                src.append(int(v) if v == v and 0 <= v <= 2 else 255)
                conf.append(num(r, iconf) if iconf is not None else nan)
            good += 1
        if sys.byteorder != 'little':
            for a in (t, xyz, err, conf):
                a.byteswap()
        return (POSE3D_MAGIC + struct.pack('<II', good, len(names)) + t.tobytes() + xyz.tobytes() + err.tobytes()
                + src.tobytes() + conf.tobytes())

    def pressure_index(self, folder):
        manifest = load_take.read_manifest(folder)
        try:
            path, _, _, record, count, _ = load_take.pressure_file(folder, manifest)
        except (load_take.TakeFormatError, OSError) as e:
            raise HttpError(404, f'no pressure frames: {e}') from None
        timefile = folder / 'pressure_time.csv'
        key = timefile if timefile.exists() else path      # rebuilt when the sample times are (re)written
        return self._cached('pressure_index', key,
                            lambda: self._pressure_index(folder, manifest, path, record, count))

    @staticmethod
    def _pressure_index(folder, manifest, path, record, count):
        """Each record's sample time (scan start) when known, else its arrival time; never decreasing."""
        times = None
        rows = load_take.read_time_file(folder, count)
        if rows is None:
            try:
                import mat_time
                _, rows = mat_time.compute(folder, manifest)
            except Exception:
                rows = None
        if rows is not None and len(rows) == count and all(r[2] not in (None, '') for r in rows):
            times = [int(r[2]) for r in rows]
        if times is None:
            times = []
            per = max(1, (1 << 20) // record)
            with open(path, 'rb') as f:
                while len(times) < count:
                    chunk = f.read(record * min(per, count - len(times)))
                    n = len(chunk) // record
                    if n == 0:
                        break
                    times.extend(struct.unpack_from('<q', chunk, i * record)[0] for i in range(n))
        out = array('d')
        last = float('-inf')
        for t in times:
            last = max(last, t / 1e9)
            out.append(last)
        if sys.byteorder != 'little':
            out.byteswap()
        return out.tobytes()

    # -- the summary
    def summary(self, folder):
        m = load_take.read_manifest(folder)
        take_id = m.get('take_id') or folder.name
        anchor = m['clock']['anchor_unix_ns']
        warnings = []
        cam_json = None
        if (folder / 'cameras.json').is_file():
            try:
                cam_json = json.loads((folder / 'cameras.json').read_text(encoding='utf-8'))
            except (OSError, ValueError) as e:
                warnings.append(f'cameras.json unreadable: {e}')
        base = f'/api/playback/{take_id}'
        out = {
            'take_id': take_id, 'started_at': m.get('started_at'), 'stopped_at': m.get('stopped_at'),
            'duration_s': m.get('duration_s'), 'anchor_unix_ns': anchor, 'record_source': m.get('record_source'),
            'complete': m.get('stopped_at') is not None,
            'counts': {s.get('name'): s.get('count') for s in m.get('streams') or []},
            'warnings': list(m.get('warnings') or []),
            'reveal_url': f'/api/takes/{take_id}/reveal',
        }
        # pressure
        try:
            path, rows, cols, record, count, _ = load_take.pressure_file(folder, m)
            entry = load_take.stream_info(m, 'pressure') or {}
            mt = m.get('mat_time') or {}
            out['pressure'] = {'rows': rows, 'cols': cols, 'record_bytes': record, 'count': count,
                               'header_bytes': 0, 'units': entry.get('units'),
                               'saturation_mv': entry.get('saturation_mv'),
                               'time_method': mt.get('method'), 'time_quality': mt.get('quality'),
                               'time_summary': mt.get('summary'),
                               'layout': 'little-endian records: int64 t_ns, then uint16 values[rows][cols] '
                                         '(schema 2: then uint32 board_seq, int64 board_us, uint32 scan_us)',
                               'url': f'{base}/file/{path.name}', 'index_url': f'{base}/pressure_index.bin',
                               'index_layout': PRESSURE_INDEX_LAYOUT, 'size': path.stat().st_size}
        except (load_take.TakeFormatError, OSError):
            out['pressure'] = None
        # 3D skeleton
        p3 = folder / 'pose3d.csv'
        if p3.is_file():
            with open(p3, newline='', encoding='utf-8') as f:
                head = next(csv.reader(f), [])
            names = [c[:-2] for c in head if c.endswith('_x') and f'{c[:-2]}_err_px' in head]
            out['pose3d'] = {'url': f'{base}/pose3d.bin', 'layout': POSE3D_LAYOUT, 'landmarks': names}
            out['predictions'] = [dict(p, url=f'{base}/prediction?id={quote(p["id"])}',
                                       posture_url=f'{base}/prediction_posture?id={quote(p["id"])}'
                                       if p.get('has_posture') else None)
                                  for p in self.predictions(take_id)]
        else:
            out['pose3d'] = None
            out['predictions'] = []
        # postures and movement events from the camera skeleton (ml: python -m mat2pose.posture)
        out['posture'] = self._read_posture(folder / 'posture.json')
        out['pose'] = {k: (m.get('pose') or {}).get(k) for k in ('status', 'model', 'finished_at')} \
            if m.get('pose') else None
        # videos
        out['videos'] = self._videos(folder, m, cam_json, base, warnings)
        # heart rate, environment, events
        out['hr'], out['env'], out['events'] = self._hr(folder, m), self._env(folder, m), self._events(folder, m)
        # the 3D scene
        out['scene'] = self._scene(cam_json, warnings, folder)
        ends = [out['duration_s'] or 0.0]
        for v in out['videos']:
            if v.get('start_t_s') is not None and v.get('duration_s'):
                ends.append(v['start_t_s'] + v['duration_s'])
        out['end_t_s'] = max(ends)
        out['warnings'] += warnings
        return out

    def _videos(self, folder, m, cam_json, base, warnings):
        anchor_s = m['clock']['anchor_unix_ns'] / 1e9
        align = ((m.get('pose') or {}).get('time_alignment') or {})
        cj = (cam_json or {}).get('cameras') or {}
        out = []
        pattern = file_re(folder.name)
        for slot in SLOTS:
            c = (m.get('cameras') or {}).get(slot) or {}
            name = c.get('file') or f'{folder.name}_{slot}.mov'
            extra = sorted(p.name for p in folder.glob(f'{folder.name}_{slot}_*.*')
                           if pattern.fullmatch(p.name) and not p.name.endswith('.part'))
            present = (folder / name).is_file() and pattern.fullmatch(name)
            if not present and not c.get('enabled'):
                continue
            start, source = None, None
            for cand, src in (((align.get(slot) or {}).get('clip_start_unix_s'), 'pose time alignment'),
                              (((cj.get(slot) or {}).get('time') or {}).get('clip_start_unix_s'), 'cameras.json'),
                              ((c.get('phone_start') or {}).get('unix_s'), "the phone's start time (take.json)")):
                if isinstance(cand, (int, float)):
                    start, source = cand - anchor_s, src
                    break
            if start is None and (c.get('start') or {}).get('sent_t_ns') is not None:
                start, source = c['start']['sent_t_ns'] / 1e9, 'start command (approximate)'
            info = cj.get(slot) or {}
            fr = c.get('frame_rate') or {}
            rf = c.get('recording_format') or {}
            fps = info.get('fps') or (align.get(slot) or {}).get('fps') or fr.get('fps')
            frames = info.get('frames') or (align.get(slot) or {}).get('frames')
            v = {'slot': slot, 'file': name, 'present': bool(present),
                 'url': f'{base}/file/{name}' if present else None,
                 'size': (folder / name).stat().st_size if present else None,
                 'start_t_s': round(start, 6) if start is not None else None, 'start_source': source,
                 'fps': fps, 'frames': frames,
                 'duration_s': (frames / fps) if fps and frames else c.get('recorded_duration_s'),
                 'width': info.get('width') or rf.get('width'), 'height': info.get('height') or rf.get('height'),
                 'display_rotation_deg': info.get('display_rotation_deg'),
                 'device_name': (c.get('device') or {}).get('name'),
                 'extra_clips': [{'file': x, 'url': f'{base}/file/{x}'} for x in extra]}
            if present and start is None:
                warnings.append(f'{slot}: the clip\'s start time is unknown; it is shown from the take start')
            out.append(v)
        return out

    def _csv(self, folder, m, name):
        r = load_take.read_csv(folder, name, m)
        if r is None:
            return None, []
        header, rows, _problems = r
        return header, rows

    def _hr(self, folder, m):
        header, rows = self._csv(folder, m, 'hr')
        if header is None:
            return None
        i = {h: k for k, h in enumerate(header)}
        out = []
        for r in rows:
            try:
                t = int(r[i['t_ns']]) / 1e9
                bpm = int(r[i['bpm']])
            except (ValueError, KeyError):
                continue
            rr = [float(x) for x in r[i['rr_ms']].split(';') if x] if r[i['rr_ms']] else []
            rej = [x == '1' for x in r[i['rr_rejected']].split(';') if x] if r[i['rr_rejected']] else []
            out.append({'t_s': round(t, 4), 'bpm': bpm, 'rr_ms': rr, 'rr_rejected': rej})
        return out

    def _env(self, folder, m):
        header, rows = self._csv(folder, m, 'env')
        if header is None:
            return None
        i = {h: k for k, h in enumerate(header)}
        out = []
        for r in rows:
            try:
                t = int(r[i['t_ns']]) / 1e9
            except (ValueError, KeyError):
                continue
            out.append({'t_s': round(t, 4), 'temp_c': _floats(r[i['temp_c']]),
                        'humidity_pct': _floats(r[i['humidity_pct']])})
        return out

    def _events(self, folder, m):
        header, rows = self._csv(folder, m, 'events')
        if header is None:
            return []
        i = {h: k for k, h in enumerate(header)}
        out = []
        for r in rows:
            try:
                out.append({'t_s': round(int(r[i['t_ns']]) / 1e9, 4), 'event': r[i['event']],
                            'source': r[i['source']], 'label': r[i['label']]})
            except (ValueError, KeyError):
                continue
        return out

    def _scene(self, cam_json, warnings, folder=None):
        if not cam_json:
            return None
        cams = []
        for slot, c in sorted((cam_json.get('cameras') or {}).items()):
            ex, k = c.get('extrinsics') or {}, c.get('intrinsics') or {}
            if not ex.get('R_world_to_cam') or not ex.get('position_m') or not k.get('fx'):
                continue
            cams.append({'name': slot, 'position': ex['position_m'], 'R': ex['R_world_to_cam'],
                         'K': {'fx': k['fx'], 'fy': k.get('fy', k['fx']), 'cx': k.get('cx'), 'cy': k.get('cy')},
                         'size': [c.get('width'), c.get('height')], 'color': CAM_COLORS.get(slot)})
        size = ((cam_json.get('tag') or {}).get('size_m')) or 0.1
        tags = [{'id': int(tid), 'R': t['R'], 'centre': t['centre_m'], 'size_m': size}
                for tid, t in sorted((cam_json.get('tags_world') or {}).items(), key=lambda kv: int(kv[0]))
                if t.get('R') and t.get('centre_m')]
        mat = None
        try:
            reg = matreg.load(self.here / 'calibration', folder)
            mat = matreg.to_world(reg, cam_json)
            if reg and mat is None:
                warnings.append(f"{Path(reg['path']).parent.name}/mat.json refers to tag {reg['tag_id']}, which this "
                                "take's cameras.json doesn't know: the mat isn't drawn in 3D")
        except (ValueError, KeyError, TypeError, OSError) as e:
            warnings.append(f'mat.json: {e}')
        if not cams and not tags:
            return None
        return {'cameras': cams, 'tags': tags, 'mat': mat, 'world': (cam_json.get('world') or {}).get('definition'),
                'world_tag': (cam_json.get('world') or {}).get('tag_id')}


def add_arguments(parser):
    parser.add_argument('--no-playback', action='store_true', help='no ▶ playback of past takes in the dashboard')


def create(args, capture, cameras, orch, here):
    if getattr(args, 'no_playback', False):
        return None
    return Playback(capture.output, here)
