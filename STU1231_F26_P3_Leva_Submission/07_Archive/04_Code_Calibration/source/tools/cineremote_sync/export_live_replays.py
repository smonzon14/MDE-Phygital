#!/usr/bin/env python3
"""Save the Live page's movement replays to disk, and export them as 3D coordinates, mat pressure and videos.

The recorder keeps the Live page's movements (and their replays) only in memory, and only the latest 40
(live_infer.EVENTS_MAX): a newer movement pushes the oldest out, and restarting the recorder loses them all.
`snapshot` copies what the running recorder holds (read-only GETs, the same ones the page makes); `export` turns a
snapshot into files that last.

    .venv/bin/python export_live_replays.py snapshot --out sessions/live_replays_20261211
    .venv/bin/python export_live_replays.py export sessions/live_replays_20261211

A snapshot folder:   raw/view.json (GET /api/live_infer), raw/events/event_<id>.json (GET /api/live_infer/event?id=N)
An export adds:
  README.md                      what everything is (coordinate frame, columns, timing)
  movements.csv                  one row per movement, in time order
  movements/<time>_<type>_id<N>/ skeleton_3d.csv, mat_pressure.csv / .npy, trace.csv, replay.json,
                                 video.mp4 (as the Live replay shows it, with a title bar), video_clean.mp4 and
                                 video_clean_light.mp4 (no text; dark and light theme)
  session/                       every kept frame merged into one timeline (the movements' replays overlap):
                                 timeline_skeleton_3d.csv, timeline_mat_pressure.npy, and one video per stretch of
                                 continuous replay (segment_<n>_<from>-<to>.mp4 / _clean.mp4 / _clean_light.mp4)

Videos are drawn by static/view3d.js (the Live page's own 3D view) in headless Chromium, one frame at a time, and
encoded with PyAV (H.264). Each MP4 carries a time-of-day timecode (the Mac's clock), so an editor can line it up
with camera footage that records time-of-day timecode.
"""
from __future__ import annotations

import argparse
import base64
import csv
import io
from datetime import datetime, timezone
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

import numpy as np

HERE = Path(__file__).resolve().parent

LANDMARKS = [
    'nose', 'left_eye_inner', 'left_eye', 'left_eye_outer', 'right_eye_inner', 'right_eye', 'right_eye_outer',
    'left_ear', 'right_ear', 'mouth_left', 'mouth_right', 'left_shoulder', 'right_shoulder', 'left_elbow',
    'right_elbow', 'left_wrist', 'right_wrist', 'left_pinky', 'right_pinky', 'left_index', 'right_index',
    'left_thumb', 'right_thumb', 'left_hip', 'right_hip', 'left_knee', 'right_knee', 'left_ankle', 'right_ankle',
    'left_heel', 'right_heel', 'left_foot_index', 'right_foot_index',
]   # posekit.LANDMARKS (MediaPipe pose order): the replays' 'points' are 33 of these, null where the model has none

# --- the Live page's names for postures and movements (live.html POSTURES / EVENTS / spec phases) ---
POSTURES = {'back': 'Lying on back', 'left side': 'Lying on left side', 'right side': 'Lying on right side',
            'stomach': 'Lying on stomach', 'reclined': 'Reclined', 'sitting in bed': 'Sitting in bed',
            'sitting at edge': 'Sitting at the edge', 'standing': 'Standing', 'off the mat': 'Off the mat',
            'unknown': 'Not sure yet'}
ALERT_TYPES = {'stand_up', 'exit', 'rise_attempt', 'rise_attempt_possible'}


def num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def label(p):
    return POSTURES.get(p, p or '—')


def js_round(v):
    return math.floor(v + 0.5)


def secs(v):
    return (f'{v:.1f} s' if v < 10 else f'{js_round(v)} s') if num(v) else ''


def fx(v, d, unit):
    return f'{v:.{d}f}{unit}' if num(v) else None


def join(*bits):
    return ' · '.join(b for b in bits if b)


def fmt_for(s):
    if not num(s) or s < 0:
        return ''
    if s < 60:
        return f'{math.floor(s)} s'
    if s < 3600:
        return f'{math.floor(s / 60)} min {math.floor(s % 60):02d} s'
    return f'{math.floor(s / 3600)} h {math.floor((s % 3600) / 60)} min'


def arms_text(e):
    if not e.get('hands') and not e.get('forearms'):
        return None

    def one(v, what):
        return f'both {what}s' if v == 'both' else f'{v} {what}' if v in ('left', 'right') else None
    parts = [p for p in (one(e.get('hands'), 'hand'), one(e.get('forearms'), 'forearm')) if p]
    return ' + '.join(parts) if parts else 'none'


def title_detail(e):
    """(title, detail, alert) as the Live page's movement list shows it."""
    t = e.get('type')
    a = arms_text(e)
    if t == 'turn':
        return 'Turned', f"{label(e.get('from'))} → {label(e.get('to')).lower()}", False
    if t == 'sit_up':
        return 'Sat up', join(secs(e.get('duration_s')), 'rolled to the side first' if e.get('rolled_first') else '',
                              f'pushed with {a}' if a and a != 'none' else ''), False
    if t == 'sit_up_attempt':
        return 'Tried to sit up', fx(e.get('peak_trunk_deg'), 0, '° trunk at most') or '', False
    if t == 'lie_down':
        return 'Lay down', secs(e.get('duration_s')), False
    if t == 'edge_sit':
        d = e.get('duration_s')
        return 'Sat at the edge', join(num(d) and f'for {fmt_for(d)}', fx(e.get('sway_cm'), 1, ' cm sway')), False
    if t == 'stand_up':
        return 'Stood up', join(e.get('lean_phase_s') is not None and f"{secs(e.get('lean_phase_s'))} lean",
                                fx(e.get('peak_lean_deg'), 0, '° forward'),
                                'no hands' if a == 'none' else a and f'pushed with {a}'), True
    if t == 'sit_down':
        return 'Sat back down', join(e.get('stood_s') is not None and f"after {secs(e.get('stood_s'))} standing",
                                     e.get('load_rise_s') is not None and f"weight on in {secs(e.get('load_rise_s'))}",
                                     f'lowered with {a}' if a and a != 'none' else ''), False
    if t == 'exit':
        return 'Left the bed', '', True
    if t == 'return':
        to = e.get('to')
        return 'Back on the mat', f'into {label(to).lower()}' if to and to != 'unknown' else '', False
    if t == 'rise_attempt':
        return 'Tried to stand', 'hips lifted and the load dropped, then came back', True
    if t == 'rise_attempt_possible':
        return 'May have tried to stand', 'one sign only', True
    return (t or 'movement').replace('_', ' '), '', False


def phases(e):
    """[[from, to, text]]: what the Live replay's 3D view says during the movement (live.html spec().phases)."""
    t, typ = e.get('t'), e.get('type')
    at = lambda v: t + v if num(v) else None
    out = {
        'stand_up': [[e.get('onset'), t, 'Leaning forward'], [t, e.get('end'), 'Rising']],
        'sit_up': [[t, e.get('end'), 'Sitting up']],
        'sit_down': [[t - e['descent_s'] if num(e.get('descent_s')) else None, t, 'Sitting down'],
                     [t, at(e.get('load_rise_s')), 'Taking the weight']],
        'rise_attempt': [[t, e.get('end'), 'Trying to stand']],
        'rise_attempt_possible': [[t, e.get('end'), 'Trying to stand']],
        'sit_up_attempt': [[t, e.get('end'), 'Trying to sit up']],
        'lie_down': [[t, e.get('end'), 'Lying down']],
    }.get(typ, [])
    return [p for p in out if num(p[0]) and num(p[1])]


def local(t, ms=True):
    d = datetime.fromtimestamp(t).astimezone()
    return d.strftime('%Y-%m-%d %H:%M:%S') + (f'.{int(round((t % 1) * 1000)) % 1000:03d}' if ms else '')


# ---------------------------------------------------------------- snapshot
def get_json(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, r.read()


def snapshot(server, out):
    raw = Path(out) / 'raw'
    (raw / 'events').mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    _, body = get_json(f'{server}/api/live_infer')
    (raw / f'view_{stamp}.json').write_bytes(body)
    view = json.loads(body)
    events = view.get('events') or []
    print(f'{len(events)} movements kept by the recorder', file=sys.stderr)
    bad = []
    for e in events:
        if e.get('id') is None:
            continue
        status, body = get_json(f"{server}/api/live_infer/event?id={e['id']}")
        j = json.loads(body)
        dest = raw / 'events' / f"event_{e['id']}.json"
        if dest.exists() and dest.read_bytes() != body:
            dest = dest.with_name(f"event_{e['id']}_{stamp}.json")   # never overwrite an earlier copy
        dest.write_bytes(body)
        ok = status == 200 and j.get('ok') and j.get('complete') and j.get('n')
        print(f"  {e['id']:>5} {e.get('type'):<14} {local(e['t'], False)}  n={j.get('n')} complete={j.get('complete')}",
              file=sys.stderr)
        if not ok:
            bad.append(e['id'])
    if bad:
        print(f'Not complete (still recording, or no frames): {bad}', file=sys.stderr)
    return raw


# ---------------------------------------------------------------- loading and geometry
def load_clips(raw):
    clips = []
    for f in sorted((Path(raw) / 'events').glob('event_*.json')):
        j = json.loads(f.read_text(encoding='utf-8'))
        if not j.get('ok') or not j.get('n'):
            print(f'skip {f.name}: {j.get("message") or "no frames"}', file=sys.stderr)
            continue
        n, R, C = j['n'], j['rows'], j['cols']
        j['mat'] = np.frombuffer(base64.b64decode(j['mat_b64']), '<u2').reshape(n, R, C)
        j['t'] = np.asarray(j['t'], float)
        t = j['t']
        j['tEnd'] = max(t[-1], min(j['t1'], t[-1] + 0.5)) if j['complete'] else t[-1]   # live.html loadReplay
        j['file'] = f.name
        clips.append(j)
    seen, keep = set(), []
    for j in sorted(clips, key=lambda c: (c['event']['t'], c['event']['id'])):
        if j['event']['id'] in seen:      # a later snapshot of the same movement: keep the first
            continue
        seen.add(j['event']['id'])
        keep.append(j)
    return keep


def unit(v):
    v = np.asarray(v, float)
    return v / (np.linalg.norm(v) or 1.0)


def mat_frame(scene):
    """Origin (tag frame) and rotation (rows: the mat frame's x, y, z in the tag frame) of a frame on the mat:
    origin at the centre of its top surface, x along its length (column 1 -> 64), z its normal (up),
    y = z x x (right-handed)."""
    c = np.asarray(scene['mat']['corners'], float)          # r1c1, r1cN, rRcN, rRc1 (top surface)
    origin = c.mean(axis=0)
    x = unit((c[1] - c[0]) + (c[2] - c[3]))
    up = np.asarray(scene['mat'].get('up') or scene.get('up'), float)
    z = unit(up - up.dot(x) * x)
    y = np.cross(z, x)
    return origin, np.stack([x, y, z])


def to_mat(points, origin, Rm):
    return [None if p is None else (Rm @ (np.asarray(p, float) - origin)).tolist() for p in points]


def joints_used(clips):
    used = set()
    for j in clips:
        for pts in j['points']:
            for i, p in enumerate(pts or []):
                if p is not None:
                    used.add(i)
    return sorted(used)


# ---------------------------------------------------------------- file outputs
def write_skeleton_csv(path, t, pts_list, extra, joints, origin, Rm, t_ref=None):
    """One row per mat frame: time, the model's posture signals, then joint x/y/z in the mat frame (metres)."""
    t0 = t[0]
    with open(path, 'w', newline='', encoding='utf-8') as fh:
        w = csv.writer(fh)
        head = ['frame', 't_unix', 'time_local', 't_from_start_s'] + (['t_from_event_s'] if t_ref is not None else [])
        head += list(extra.keys()) + ['skeleton']
        head += [f'{LANDMARKS[i]}_{a}' for i in joints for a in 'xyz']
        w.writerow(head)
        for k, tk in enumerate(t):
            pts = pts_list[k]
            mp = to_mat(pts, origin, Rm) if pts else None
            row = [k, f'{tk:.3f}', local(tk), f'{tk - t0:.3f}'] + ([f'{tk - t_ref:.3f}'] if t_ref is not None else [])
            row += ['' if v[k] is None else v[k] for v in extra.values()] + [1 if pts else 0]
            for i in joints:
                p = mp[i] if mp else None
                row += ['', '', ''] if p is None else [f'{p[0]:.4f}', f'{p[1]:.4f}', f'{p[2]:.4f}']
            w.writerow(row)


def write_mat_csv(path, t, mat):
    n, R, C = mat.shape
    with open(path, 'w', newline='', encoding='utf-8') as fh:
        w = csv.writer(fh)
        w.writerow(['frame', 't_unix', 'time_local'] + [f'r{r + 1:02d}c{c + 1:02d}' for r in range(R) for c in range(C)])
        for k in range(n):
            w.writerow([k, f'{t[k]:.3f}', local(t[k])] + mat[k].reshape(-1).tolist())


def write_trace_csv(path, trace):
    if not isinstance(trace, dict) or not trace.get('t'):
        return False
    keys = [k for k in ('trunk_deg', 'hip_cm', 'load', 'hands', 'forearms') if k in trace]
    with open(path, 'w', newline='', encoding='utf-8') as fh:
        w = csv.writer(fh)
        w.writerow(['t_unix', 'time_local'] + keys)
        for i, tk in enumerate(trace['t']):
            w.writerow([f'{tk:.3f}', local(tk)] + ['' if trace[k][i] is None else trace[k][i] for k in keys])
    return True


def extras(j):
    return {'posture': j.get('posture') or [None] * j['n'], 'contact': j.get('contact') or [None] * j['n'],
            'load': j.get('load') or [None] * j['n'], 'trunk_deg': j.get('trunk_deg') or [None] * j['n'],
            'hip_cm': j.get('hip_cm') or [None] * j['n']}


def folder_name(j):
    e = j['event']
    return f"{datetime.fromtimestamp(e['t']).astimezone().strftime('%Y%m%d_%H%M%S')}_{e['type']}_id{e['id']}"


# One real movement is sometimes reported as several: the live detector finds each step on its own. Getting out of
# bed comes as sit_up -> edge_sit -> stand_up -> exit within seconds; a stand-up and the exit, or a sit-down and
# sitting at the edge, come at the same moment. Those become one movement, labelled by its outcome (LABEL_FIRST).
CHAIN = {'sit_up': 1, 'edge_sit': 2, 'stand_up': 3, 'exit': 4}   # the steps of getting out of bed, in order
CHAIN_GAP_S = 3.0             # each step at most this long after the one before
SAME_S = 0.5                  # any two reports this close: the same moment
LABEL_FIRST = ['exit', 'stand_up', 'rise_attempt', 'rise_attempt_possible', 'sit_down', 'lie_down', 'sit_up',
               'sit_up_attempt', 'edge_sit', 'return', 'turn']


def label_rank(e):
    return LABEL_FIRST.index(e.get('type')) if e.get('type') in LABEL_FIRST else len(LABEL_FIRST)


def group_movements(clips, merge=True):
    """[[clip, ...], ...]: the replays of one real movement together (see CHAIN), in time order."""
    groups = []
    for j in sorted(clips, key=lambda c: (c['event']['t'], CHAIN.get(c['event']['type'], 0))):
        e = j['event']
        if merge and groups:
            g = groups[-1]
            dt = e['t'] - max(x['event']['t'] for x in g)
            types = [x['event']['type'] for x in g]
            chain = (e['type'] in CHAIN and all(t in CHAIN for t in types)
                     and CHAIN[e['type']] >= max(CHAIN[t] for t in types) and dt <= CHAIN_GAP_S)
            if dt <= SAME_S or chain:
                g.append(j)
                continue
        groups.append([j])
    return groups


def merge_traces(g, a, b):
    rows, keys = {}, None
    for c in g:
        tr = c.get('trace')
        if not isinstance(tr, dict) or not tr.get('t'):
            continue
        keys = keys or [k for k in tr if k != 't']
        for i, tk in enumerate(tr['t']):
            if a - 1e-6 <= tk <= b + 1e-6:
                rows.setdefault(round(tk, 3), {k: tr[k][i] if k in tr else None for k in keys})
    if not rows:
        return None
    ts = sorted(rows)
    return {'t': ts, **{k: [rows[t][k] for t in ts] for k in keys}}


def combine(g):
    """One movement from the replays of its steps: labelled by the outcome, its frames the union of theirs (each
    once), from the first one's start to the last one's end (an exit's end: nothing after it is the movement)."""
    lab = min(g, key=lambda c: label_rank(c['event']))
    if len(g) == 1:
        return dict(lab, members=g)
    a = min(float(c['t'][0]) for c in g)
    ex = next((c for c in g if c['event']['type'] == 'exit'), None)
    b = float(ex['tEnd']) if ex else max(float(c['tEnd']) for c in g)
    frames = {}
    for c in g:
        for k, tk in enumerate(c['t']):
            if a - 1e-6 <= tk <= b + 1e-6:
                frames.setdefault((round(float(tk), 3), c['mat'][k].tobytes()), (float(tk), c, k))
    rows = sorted(frames.values(), key=lambda r: r[0])
    pick = lambda name: [(r[1].get(name) or [None] * r[1]['n'])[r[2]] for r in rows]
    return {'event': lab['event'], 'members': g, 't': np.array([r[0] for r in rows]),
            'mat': np.stack([r[1]['mat'][r[2]] for r in rows]), 'points': pick('points'), 'posture': pick('posture'),
            'contact': pick('contact'), 'load': pick('load'), 'trunk_deg': pick('trunk_deg'), 'hip_cm': pick('hip_cm'),
            'camera': pick('camera') if any(c.get('camera') for c in g) else None, 'n': len(rows),
            'rows': lab['rows'], 'cols': lab['cols'], 'saturation_mv': lab.get('saturation_mv'),
            't0': min(c['t0'] for c in g), 't1': max(c['t1'] for c in g), 'tEnd': b,
            'complete': all(c['complete'] for c in g), 'trace': merge_traces(g, a, b), 'scene': lab['scene'],
            'file': ', '.join(c['file'] for c in g)}


def movement_title(m):
    """(title, detail, alert) of a movement: its label's, with the details of another step when the label has none
    (an exit's: the stand-up's lean and hands)."""
    e = m['event']
    title, detail, alert = title_detail(e)
    others = sorted((c['event'] for c in m['members'] if c['event'] is not e), key=label_rank)
    if not detail:
        for o in others:
            t2, d2, _ = title_detail(o)
            if d2:
                detail = f'{t2.lower()}: {d2}'
                break
    return title, detail, alert or any(title_detail(o)[2] for o in others)


def session_merge(clips):
    """Every kept frame once (the replays overlap), in time order, and the stretches of continuous replay."""
    frames = {}
    for j in clips:
        for k, tk in enumerate(j['t']):
            key = (round(float(tk), 3), j['mat'][k].tobytes())
            if key not in frames:
                frames[key] = (float(tk), j['mat'][k], j['points'][k], {a: v[k] for a, v in extras(j).items()},
                               (j.get('camera') or [None] * j['n'])[k])
    rows = sorted(frames.values(), key=lambda r: r[0])
    segs = []
    for j in sorted(clips, key=lambda c: c['t'][0]):
        a, b = float(j['t'][0]), float(j['tEnd'])
        if segs and a <= segs[-1]['b'] + 0.25:
            segs[-1]['b'] = max(segs[-1]['b'], b)
            segs[-1]['clips'].append(j)
        else:
            segs.append({'a': a, 'b': b, 'clips': [j]})
    return rows, segs


# ---------------------------------------------------------------- video rendering
class Renderer:
    """A tiny local server for live_replay_render.html: hands it jobs, receives raw RGBA frames, encodes MP4s."""

    def __init__(self, jobs, theme, fps, crf):
        self.jobs, self.theme, self.fps, self.crf = jobs, theme, fps, crf
        self.lock = threading.Lock()
        self.cur = None            # (job index, container, stream, last VideoFrame, next frame index)
        self.finished = threading.Event()
        self.errors = []
        self.done_jobs = set()
        self.progress_at = time.time()
        self.started = time.time()

    # -- encoding
    def _open(self, ji, w, h):
        import av
        job = self.jobs[ji]
        out = Path(job['out'])
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_suffix('.part.mp4')
        c = av.open(str(part), 'w', format='mp4', options={'movflags': '+faststart'})
        c.metadata['title'] = job['title_meta']
        c.metadata['comment'] = job['comment']
        c.metadata['creation_time'] = datetime.fromtimestamp(job['t_start'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
        s = c.add_stream('libx264', rate=Fraction(self.fps, 1))
        s.width, s.height, s.pix_fmt = w, h, 'yuv420p'
        s.codec_context.time_base = Fraction(1, self.fps)
        s.options = {'crf': str(self.crf), 'preset': 'medium', 'tune': 'animation', 'profile': 'high',
                     'x264-params': 'colorprim=bt709:transfer=bt709:colormatrix=bt709'}
        for k, v in (('colorspace', 1), ('color_primaries', 1), ('color_trc', 1), ('color_range', 1)):
            try:
                setattr(s.codec_context, k, v)       # BT.709, limited range: the 'colr' atom editors read
            except (AttributeError, TypeError, ValueError):
                pass
        s.metadata['timecode'] = job['timecode']
        self.cur = [ji, c, s, None, 0, part, out]

    def _emit(self, vf, upto):
        ji, c, s, last, nxt, part, out = self.cur
        vf.time_base = Fraction(1, self.fps)          # a decoded PNG comes with its reader's 1/25
        while nxt < upto:
            vf.pts = nxt
            for p in s.encode(vf):
                c.mux(p)
            nxt += 1
        self.cur[3], self.cur[4] = vf, nxt

    def frame(self, ji, i, w, h, body):
        import av
        from av.video.reformatter import Colorspace, ColorRange
        with self.lock:
            self.progress_at = time.time()
            if self.cur is None or self.cur[0] != ji:
                self._close()
                self._open(ji, w, h)
            if self.cur[3] is not None:
                self._emit(self.cur[3], i)                    # frames that didn't change: the last one again
            with av.open(io.BytesIO(body), format='png_pipe') as png:       # the page sends lossless PNGs
                img = next(png.decode(video=0))
            if (img.width, img.height) != (w, h):
                raise ValueError(f'frame {i} is {img.width}x{img.height}, expected {w}x{h}')
            vf = img.reformat(format='yuv420p', dst_colorspace=Colorspace.ITU709, dst_color_range=ColorRange.MPEG)
            self._emit(vf, i + 1)

    def done(self, ji, n_out):
        with self.lock:
            if self.cur is not None and self.cur[0] == ji and self.cur[3] is not None:
                self._emit(self.cur[3], n_out)
            self._close()
            self.done_jobs.add(ji)
            self.progress_at = time.time()
            job = self.jobs[ji]
            el = time.time() - self.started
            print(f'  [{ji + 1}/{len(self.jobs)}] {Path(job["out"]).relative_to(job["root"])}  ({el:.0f} s)', file=sys.stderr,
                  flush=True)

    def _close(self):
        if self.cur is None:
            return
        ji, c, s, last, nxt, part, out = self.cur
        for p in s.encode():
            c.mux(p)
        c.close()
        part.replace(out)
        self.cur = None

    def abort(self):
        """Drop a half-written video (its browser died or stalled): the .part file goes, the job runs again."""
        with self.lock:
            if self.cur is None:
                return
            part = self.cur[5]
            try:
                self.cur[1].close()
            except Exception:                                      # noqa: BLE001
                pass
            part.unlink(missing_ok=True)
            self.cur = None

    # -- HTTP
    def handler(self):
        r = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype='application/json'):
                b = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(b)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                if u.path == '/':
                    return self._send(200, (HERE / 'live_replay_render.html').read_bytes(), 'text/html; charset=utf-8')
                if u.path in ('/static/view3d.js', '/static/heatscale.js'):
                    return self._send(200, (HERE / u.path.lstrip('/')).read_bytes(), 'text/javascript; charset=utf-8')
                if u.path == '/config':
                    return self._send(200, {'theme': r.theme, 'fps': r.fps, 'jobs': len(r.jobs)})
                if u.path.startswith('/job/'):
                    job = r.jobs[int(u.path.split('/')[-1])]
                    return self._send(200, {k: v for k, v in job.items() if k not in ('out', 'root')})
                return self._send(404, {'error': 'not found'})

            def do_POST(self):
                u = urllib.parse.urlparse(self.path)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                try:
                    if u.path == '/frame':
                        r.frame(int(q['job']), int(q['i']), int(q['w']), int(q['h']), body)
                    elif u.path == '/done':
                        r.done(int(q['job']), int(q['n']))
                    elif u.path == '/finished':
                        r.finished.set()
                    elif u.path == '/log':
                        msg = body.decode('utf-8', 'replace')
                        print(f'  page: {msg}', file=sys.stderr)
                        if msg.startswith('ERROR'):
                            r.errors.append(msg)
                            r.finished.set()
                except Exception as exc:                          # noqa: BLE001 (report, stop the page)
                    r.errors.append(repr(exc))
                    r.finished.set()
                    return self._send(500, {'error': repr(exc)})
                return self._send(200, {'ok': True})
        return H


def find_chrome(arg):
    if arg:
        return [str(arg)]
    for p in sorted(Path.home().glob('Library/Caches/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell'),
                    reverse=True):
        return [str(p), '--headless']
    mac = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    if mac.exists():
        return [str(mac), '--headless=new']
    raise SystemExit('No headless Chromium found: pass --chrome')


def render(jobs, theme, fps, crf, chrome, stall_s=90, retries=3):
    """Each video in a fresh headless browser (one long-lived page wore out after a few videos and its renderer
    died silently), with a watchdog: no frame for stall_s, or the browser gone, and the video is dropped and drawn
    again. Videos already written and passing the check are kept (a rerun resumes)."""
    todo = [ji for ji, job in enumerate(jobs) if check_video(job) is not None]
    if len(todo) < len(jobs):
        print(f'{len(jobs) - len(todo)} videos already written and checked: kept', file=sys.stderr)
    if not todo:
        return
    rr = Renderer(jobs, theme, fps, crf)
    srv = ThreadingHTTPServer(('127.0.0.1', 0), rr.handler())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{srv.server_address[1]}/'
    base = find_chrome(chrome)
    print(f'Rendering {len(todo)} videos in headless Chromium ...', file=sys.stderr, flush=True)
    failed = []
    try:
        for ji in todo:
            for attempt in range(1, retries + 1):
                why = run_one(rr, base, f'{url}?jobs={ji}', ji, stall_s)
                if why is None:
                    break
                rr.abort()
                print(f'  [{ji + 1}/{len(jobs)}] attempt {attempt} failed: {why}', file=sys.stderr, flush=True)
            else:
                failed.append(ji)
    finally:
        srv.shutdown()
    if failed:
        raise SystemExit('Rendering failed for: ' + ', '.join(jobs[ji]['out'] for ji in failed)
                         + '\n(rerun the same command: finished videos are kept)')


def run_one(rr, base, url, ji, stall_s):
    """None once job ji's video is written, else why not."""
    prof = tempfile.mkdtemp(prefix='replay-render-')
    errlog = Path(prof) / 'chrome-stderr.log'
    cmd = base + ['--force-device-scale-factor=2', '--window-size=1280,1000', f'--user-data-dir={prof}',
                  '--no-first-run', '--no-default-browser-check', '--disable-extensions',
                  '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
                  '--disable-backgrounding-occluded-windows', '--hide-scrollbars', '--mute-audio', url]
    with rr.lock:
        rr.finished.clear()
        rr.errors.clear()
        rr.progress_at = time.time()
    why = None
    with open(errlog, 'wb') as fh:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=fh)
        try:
            while not rr.finished.wait(1.0):
                if proc.poll() is not None:
                    why = f'the browser exited (code {proc.returncode})'
                    break
                if time.time() - rr.progress_at > stall_s:
                    why = f'no frame for {stall_s} s (the page likely crashed)'
                    break
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(10)
    if why is None and rr.errors:
        why = '; '.join(rr.errors)
    if why is None and ji not in rr.done_jobs:
        why = 'the page finished without the video'
    if why:
        tail = errlog.read_text(encoding='utf-8', errors='replace').strip().splitlines()[-3:]
        if tail:
            why += ' | browser: ' + ' / '.join(tail)
    shutil.rmtree(prof, ignore_errors=True)
    return why


def timecode(t_start, fps):
    d = datetime.fromtimestamp(t_start).astimezone()
    ff = int(round((t_start - math.floor(t_start)) * fps)) % fps
    return f'{d:%H:%M:%S}:{ff:02d}'


def video_job(root, out, clean, fps, t_frames, mat, points, camera, scene, full_scale, heads, phs, ref_t, t_end,
              title_meta, right_note='', theme=None):
    t_start = math.floor(t_frames[0] * fps) / fps             # on the timecode's frame grid
    n_out = int(math.floor((t_end - t_start) * fps + 1e-6)) + 1
    job = {
        'root': str(root), 'out': str(out), 'clean': clean, 'fps': fps, 't_start': t_start, 'n_out': n_out,
        'timecode': timecode(t_start, fps), 'title_meta': title_meta,
        't': [round(float(x), 4) for x in t_frames], 'rows': int(mat.shape[1]), 'cols': int(mat.shape[2]),
        'mat_b64': base64.b64encode(np.ascontiguousarray(mat).astype('<u2').tobytes()).decode('ascii'),
        'points': points, 'camera': camera, 'scene': scene, 'full_scale': full_scale,
        'heads': heads, 'phases': phs, 'ref_t': ref_t, 'right_note': right_note,
        'W': 960, 'H': 540, 'header': 52,
    }
    if theme:
        job['theme'] = theme              # this video's own theme (else the run's --theme)
    # what the video shows, as a fingerprint in its comment: a rerun keeps a video only if it would draw the same
    key = __import__('hashlib').sha1(json.dumps({k: v for k, v in job.items() if k not in ('root', 'out')},
                                                sort_keys=True, default=str).encode()).hexdigest()[:16]
    job['key'] = key
    job['comment'] = ('Leva mat model live replay (mat pressure + skeleton inferred from it); exported by '
                      f'export_live_replays.py [render {key}]')
    return job


# ---------------------------------------------------------------- export
def export(root, *, video=True, segments=True, theme='dark', fps=30, crf=14, full_scale=1000, chrome=None,
           only=None, merge=True, clean_light=True):
    root = Path(root)
    raw = root / 'raw'
    clips = load_clips(raw)
    if only:
        clips = [j for j in clips if j['event']['id'] in only]
    if not clips:
        raise SystemExit(f'No replays in {raw / "events"}')
    views = sorted(raw.glob('view_*.json'))
    view = json.loads(views[-1].read_text(encoding='utf-8')) if views else {}
    model = (view.get('model') or {}).get('id') or (view.get('model') or {}).get('name')
    scene = clips[0]['scene']
    origin, Rm = mat_frame(scene)
    joints = joints_used(clips)
    corners_mat = [(Rm @ (np.asarray(c, float) - origin)).round(4).tolist() for c in scene['mat']['corners']]
    frame_info = {
        'description': 'Mat frame: origin at the centre of the mat top surface; x along the mat (column 1 -> 64); '
                       'z the mat normal (up, away from the bed); y = z cross x. Metres.',
        'origin_in_tag_frame_m': origin.round(5).tolist(),
        'R_tag_to_mat': Rm.round(6).tolist(),
        'mat_corners_in_mat_frame_m': {'r1c1': corners_mat[0], 'r1c64': corners_mat[1], 'r18c64': corners_mat[2],
                                       'r18c1': corners_mat[3]},
        'p_mat = R_tag_to_mat @ (p_tag - origin_in_tag_frame_m)': True,
    }
    # (file name suffix, no text, theme): with a title bar; clean; clean in the light theme (for light edits)
    variants = [('', False, None), ('_clean', True, None)]
    if clean_light and theme != 'light':
        variants.append(('_clean_light', True, 'light'))
    mov_dir = root / 'movements'
    mov_dir.mkdir(parents=True, exist_ok=True)
    jobs = []
    index = []
    movements = [combine(g) for g in group_movements(clips, merge)]
    for j in movements:
        e = j['event']
        title, detail, alert = movement_title(j)
        steps = sorted((c['event'] for c in j['members']), key=lambda x: (x['t'], CHAIN.get(x['type'], 0)))
        d = mov_dir / folder_name(j)
        d.mkdir(parents=True, exist_ok=True)
        ex = extras(j)
        write_skeleton_csv(d / 'skeleton_3d.csv', j['t'], j['points'], ex, joints, origin, Rm, t_ref=e['t'])
        write_mat_csv(d / 'mat_pressure.csv', j['t'], j['mat'])
        np.save(d / 'mat_pressure.npy', j['mat'])
        has_trace = write_trace_csv(d / 'trace.csv', j.get('trace'))
        meta = {
            'movement': {'id': e['id'], 'type': e['type'], 'title': title, 'detail': detail, 'alert': alert,
                         'time_local': local(e['t']), 't_unix': e['t']},
            'event': {k: v for k, v in e.items() if k != 'replay'},
            'merged': [{'id': x['id'], 'type': x['type'], 'title': title_detail(x)[0], 'detail': title_detail(x)[1],
                        'time_local': local(x['t']), 'event': {k: v for k, v in x.items() if k != 'replay'}}
                       for x in steps] if len(steps) > 1 else [],
            'clip': {'t0_unix': j['t0'], 't1_unix': j['t1'], 'first_frame_unix': float(j['t'][0]),
                     'last_frame_unix': float(j['t'][-1]), 'end_unix': float(j['tEnd']), 'n_frames': j['n'],
                     'frames_with_skeleton': sum(1 for p in j['points'] if p), 'rows': j['rows'], 'cols': j['cols'],
                     'saturation_mv': j.get('saturation_mv'), 'complete': j['complete']},
            'joints': [LANDMARKS[i] for i in joints],
            'mat_frame': frame_info,
            'scene_tag_frame': scene,
            'model': model,
            'source': ' + '.join(f"recorder /api/live_infer/event?id={c['event']['id']} ({c['file']})" for c in j['members']),
        }
        (d / 'replay.json').write_text(json.dumps(meta, indent=1) + '\n', encoding='utf-8')
        dur = float(j['tEnd'] - j['t'][0])
        row = {'id': e['id'], 'type': e['type'], 'title': title, 'detail': detail, 'alert': int(alert),
               'merged': ' + '.join(f"{x['type']} id{x['id']}" for x in steps) if len(steps) > 1 else '',
               'event_time_local': local(e['t']), 'clip_start_local': local(float(j['t'][0])),
               'clip_end_local': local(float(j['tEnd'])), 'duration_s': f'{dur:.2f}', 'n_frames': j['n'],
               'frames_with_skeleton': meta['clip']['frames_with_skeleton'], 'folder': f'movements/{d.name}',
               'trace': int(has_trace)}
        if video:
            heads = [{'t': -1e18, 'title': title, 'detail': detail, 'alert': alert}]
            phs = [p for x in steps for p in phases(x)]
            for suffix, clean, vtheme in variants:
                out = d / f'video{suffix}.mp4'
                jobs.append(video_job(root, out, clean, fps, j['t'], j['mat'], j['points'], j.get('camera'), scene,
                                      full_scale, heads, phs, e['t'], j['tEnd'], f'{title} ({local(e["t"], False)})',
                                      theme=vtheme))
            row['video'] = f'movements/{d.name}/video.mp4'
            row['timecode'] = jobs[-1]['timecode']
        index.append(row)
    with open(root / 'movements.csv', 'w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=list(index[0].keys()))
        w.writeheader()
        w.writerows(index)
    # folders this script wrote before for movements that are now part of another (merged): their data is in the
    # merged movement's folder, and raw/ still has every replay
    keep = {Path(r['folder']).name for r in index}
    stale = [p for p in mov_dir.iterdir() if p.is_dir() and p.name not in keep and (p / 'replay.json').is_file()
             and re.fullmatch(r'\d{8}_\d{6}_[a-z_]+_id\d+', p.name)]
    for p in stale:
        shutil.rmtree(p)
    if stale:
        print(f'{len(stale)} folders of movements now merged into others removed: '
              + ', '.join(p.name for p in sorted(stale)), file=sys.stderr)

    # the session: every frame once, and the stretches of continuous replay
    rows, segs = session_merge(clips)
    sd = root / 'session'
    sd.mkdir(parents=True, exist_ok=True)
    t_all = np.array([r[0] for r in rows])
    seg_of = np.zeros(len(rows), int)
    for si, s in enumerate(segs):
        seg_of[(t_all >= s['a'] - 1e-6) & (t_all <= s['b'] + 1e-6)] = si + 1
    ex_all = {k: [r[3][k] for r in rows] for k in rows[0][3]}
    ex_all = {'segment': seg_of.tolist(), **ex_all}
    write_skeleton_csv(sd / 'timeline_skeleton_3d.csv', t_all, [r[2] for r in rows], ex_all, joints, origin, Rm)
    np.save(sd / 'timeline_mat_pressure.npy', np.stack([r[1] for r in rows]))
    np.save(sd / 'timeline_t_unix.npy', t_all)
    seg_index = []
    for si, s in enumerate(segs):
        m = (t_all >= s['a'] - 1e-6) & (t_all <= s['b'] + 1e-6)
        idx = np.flatnonzero(m)
        ids = {c['event']['id'] for c in s['clips']}
        movs = [m for m in movements if m['event']['id'] in ids]           # the (merged) movements in it
        evs = sorted((c['event'] for c in s['clips']), key=lambda e: e['t'])
        name = f"segment_{si + 1:02d}_{datetime.fromtimestamp(s['a']).astimezone():%H%M%S}-{datetime.fromtimestamp(s['b']).astimezone():%H%M%S}"
        seg_index.append({'segment': si + 1, 'start_local': local(s['a']), 'end_local': local(s['b']),
                          'duration_s': f"{s['b'] - s['a']:.2f}", 'n_frames': int(len(idx)),
                          'movements': ' | '.join(f"{movement_title(m)[0]} {local(m['event']['t'], False)[11:]} (id{m['event']['id']})"
                                                  for m in movs),
                          'video': f'session/{name}.mp4' if video and segments else ''})
        if video and segments:
            # the title bar names a movement from its first step on
            heads = [{'t': min(c['event']['t'] for c in m['members']),
                      **dict(zip(('title', 'detail', 'alert'), movement_title(m)))} for m in movs]
            heads.sort(key=lambda h: h['t'])
            phs = [p for e in evs for p in phases(e)]
            for suffix, clean, vtheme in variants:
                out = sd / f'{name}{suffix}.mp4'
                jobs.append(video_job(root, out, clean, fps, t_all[idx], np.stack([rows[k][1] for k in idx]),
                                      [rows[k][2] for k in idx],
                                      [rows[k][4] for k in idx] if any(rows[k][4] for k in idx) else None, scene,
                                      full_scale, heads, phs, None, s['b'], f'Segment {si + 1} ({local(s["a"], False)})',
                                      right_note=f'segment {si + 1}/{len(segs)}', theme=vtheme))
    with open(sd / 'segments.csv', 'w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=list(seg_index[0].keys()))
        w.writeheader()
        w.writerows(seg_index)
    (root / 'mat_frame.json').write_text(json.dumps(frame_info, indent=1) + '\n', encoding='utf-8')
    head_dir = head_end(rows, origin, Rm)
    write_readme(root, clips, index, seg_index, joints, frame_info, head_dir, model, theme, fps, full_scale, video, merge)
    print(f'{len(index)} movements (from {len(clips)} replays) and {len(segs)} segments written to {root}', file=sys.stderr)
    if video:
        render(jobs, theme, fps, crf, chrome)
        check_videos(jobs)


def head_end(rows, origin, Rm):
    """Which end of the mat (mat-frame x sign) the head is at while lying, and which side (y sign) the legs go over
    when sitting at the edge, from the skeleton."""
    hx, ey = [], []
    nose, la, ra = LANDMARKS.index('nose'), LANDMARKS.index('left_ankle'), LANDMARKS.index('right_ankle')
    lh, rh = LANDMARKS.index('left_hip'), LANDMARKS.index('right_hip')
    for _, _, pts, ex, _ in rows:
        if not pts:
            continue
        mp = to_mat(pts, origin, Rm)
        post = ex.get('posture')
        if post in ('back', 'left side', 'right side', 'stomach') and mp[nose] and mp[la] and mp[ra]:
            hx.append(mp[nose][0] - (mp[la][0] + mp[ra][0]) / 2)
        if post == 'sitting at edge' and mp[la] and mp[ra] and mp[lh] and mp[rh]:
            ey.append((mp[la][1] + mp[ra][1]) / 2 - (mp[lh][1] + mp[rh][1]) / 2)
    return {'head_x_sign': None if not hx else (1 if np.median(hx) > 0 else -1), 'n_lying': len(hx),
            'edge_y_sign': None if not ey else (1 if np.median(ey) > 0 else -1), 'n_edge': len(ey)}


def check_video(job):
    """None if job's MP4 exists with the expected frame count, size and timecode, else what is wrong."""
    import av
    out = Path(job['out'])
    if not out.is_file():
        return 'missing'
    try:
        with av.open(str(out)) as c:
            v = c.streams.video[0]
            n = v.frames or sum(1 for _ in c.demux(v) if _.size)
            size = (v.codec_context.width, v.codec_context.height)
            tc = v.metadata.get('timecode') or next((s.metadata.get('timecode') for s in c.streams if s.metadata.get('timecode')), None)
            comment = c.metadata.get('comment') or ''
    except Exception as exc:                                       # noqa: BLE001
        return f'unreadable ({exc!r})'
    if f"[render {job['key']}]" not in comment:
        return 'drawn from other settings or labels'
    if n != job['n_out']:
        return f"{n} frames, expected {job['n_out']}"
    if size != (job['W'] * 2, job['H'] * 2):
        return f'{size[0]}x{size[1]}, expected {job["W"] * 2}x{job["H"] * 2}'
    if tc != job['timecode']:
        return f"timecode {tc}, expected {job['timecode']}"
    return None


def check_videos(jobs):
    bad = [f"{job['out']}: {why}" for job in jobs if (why := check_video(job)) is not None]
    if bad:
        print('Video check problems:\n  ' + '\n  '.join(bad), file=sys.stderr)
    else:
        print(f'All {len(jobs)} videos checked: content, frame counts and timecodes as expected', file=sys.stderr)


def write_readme(root, clips, index, seg_index, joints, frame_info, head_dir, model, theme, fps, full_scale, video, merge=True):
    first, last = min(float(j['t'][0]) for j in clips), max(float(j['tEnd']) for j in clips)
    hx, ey = head_dir['head_x_sign'], head_dir['edge_y_sign']
    lines = [
        f'# Live replays, {local(first, False)[:10]}',
        '',
        f'{len(index)} movements the Leva Live page found between {local(first, False)[11:]} and {local(last, False)[11:]} '
        '(the Mac\'s local time), saved from the running recorder\'s memory. The recorder never wrote these to disk: '
        'this folder is the only copy (raw/ holds the server\'s replies byte for byte).',
        '',
        *([f'The Live page listed {len(clips)}: it reports some movements more than once, step by step. Those are merged '
           'here into one movement with one label (column `merged` in `movements.csv` lists the steps): '
           '**getting out of bed** (sat up -> sat at the edge -> stood up -> left the bed, each step within '
           f'{CHAIN_GAP_S:.0f} s of the one before) is labelled "Left the bed", or "Stood up" when the person did not leave; '
           f'two reports within {SAME_S} s of each other are the same moment (a sit-down and sitting at the edge: '
           '"Sat back down"). Where the label has no details of its own, they are the stand-up\'s (lean, hands). '
           'A merged movement\'s clip runs from its first step\'s start to its last step\'s end. `raw/` keeps every '
           'report; `export_live_replays.py export <this folder> --no-merge` gives one folder per report instead.', '']
          if merge and len(index) < len(clips) else []),
        'What a replay holds: the mat\'s pressure (18 x 64 cells, mV, about 15 frames a second) and the skeleton that the '
        'mat model inferred from it, frame by frame, from a little before each movement to a little after. The skeleton '
        f'is the model\'s estimate from pressure alone (model `{model}`), not camera motion capture: it has '
        f'{len(joints)} joints, and none while nobody is on the mat (standing, or off the bed).',
        '',
        '## Files',
        '',
        '- `movements.csv`: one row per movement, in time order (title and details as on the Live page, times, folder, video, start timecode).',
        '- `movements/<date>_<time>_<type>_id<N>/`:',
        '  - `video.mp4`: the replay as the Live page draws it (the same 3D view code), with a title bar: the movement, '
        'its details, the time of day to 0.1 s and the time from the movement (+/- s). The label at the top left of the 3D view is the phase '
        '("Leaning forward", "Rising", ...), as on the Live page.',
        '  - `video_clean.mp4`: the same 3D view with no text, for editing; `video_clean_light.mp4`: the same in the '
        'Live page\'s light theme (pale background, the light colour scale: cream for no load, navy for the most).',
        '  - `skeleton_3d.csv`: one row per mat frame. `t_unix`, `time_local`, `t_from_start_s`, `t_from_event_s`; the model\'s '
        '`posture`, `contact`, `load` (relative mat load), `trunk_deg` (0 lying, 90 upright), `hip_cm` (hip height above the mat); '
        '`skeleton` (1 when the model gave a skeleton); then `<joint>_x/_y/_z` in metres in the mat frame (below). Empty cells: no value.',
        '  - `mat_pressure.npy` (frames x 18 x 64, uint16, mV) and `mat_pressure.csv` (the same, one row per frame, columns `rRRcCC`).',
        '  - `trace.csv`: the posture signals smoothed the way the movement was measured (what the Live replay\'s chart draws).',
        '  - `replay.json`: the movement\'s measurements (durations, angles, hands...), the clip\'s times, joint names, the mat frame and the original scene.',
        '- `session/`: every kept frame once, in time order (the replays overlap: a stand-up and the exit that follows share frames).',
        '  - `timeline_skeleton_3d.csv` (with a `segment` column), `timeline_mat_pressure.npy` + `timeline_t_unix.npy`.',
        '  - `segments.csv` and `segment_<n>_<from>-<to>.mp4` / `_clean.mp4` / `_clean_light.mp4`: one video per stretch of continuous replay, '
        'with the movements in it (good for matching a whole real-life take).',
        '- `mat_frame.json`: the mat frame and how to get back to the model\'s own (AprilTag) frame.',
        '- `raw/`: the recorder\'s replies as saved (`view_*.json`: the page\'s state; `events/event_<id>.json`: each replay). '
        '`export_live_replays.py export <this folder>` rebuilds everything else from it.',
        '',
        '## Coordinates',
        '',
        'Metres, in a frame on the mat: origin at the centre of the mat\'s top surface, **x along the mat** (from column 1 '
        'to column 64, the bed\'s long axis), **z up** (the mat\'s normal), y = z x x (right-handed). '
        f'From the skeleton: the head is at the **{"+x" if hx == 1 else "-x" if hx == -1 else "?"}** end while lying '
        f'({head_dir["n_lying"]} frames), and the legs go over the **{"+y" if ey == 1 else "-y" if ey == -1 else "?"}** side when '
        f'sitting at the edge ({head_dir["n_edge"]} frames). The mat is 1.60 m x 0.45 m (64 x 18 cells of 2.5 cm). '
        'The model itself works in the frame of AprilTag 1 (its registration of the mat); `mat_frame.json` gives the '
        'rotation and origin, and `raw/` keeps the original tag-frame values.',
        '',
        'Joints (MediaPipe names): ' + ', '.join(f'`{LANDMARKS[i]}`' for i in joints) + '. The model has no eyes, ears, '
        'hands or toes beyond these; the videos draw the head as a line from the nose to between the shoulders.',
        '',
        '## Timing',
        '',
        '- Times are the Mac\'s clock when each mat frame arrived (USB), local time. The skeleton runs about a quarter of a second behind the mat (the model looks at a short window of frames).',
        f'- Videos: 1920 x 1080, {fps} fps, H.264 (crf 14), real time (1x). Each frame shows the latest mat frame at that instant. '
        f'Each MP4 starts on the {fps} fps grid of the time of day and carries a **time-of-day timecode** (column `timecode` in '
        '`movements.csv`), so in DaVinci Resolve or Premiere it can be synced to camera clips with time-of-day timecode '
        '(e.g. Blackmagic Camera on the iPhones) by timecode. Phone and Mac clocks both follow network time: expect '
        'them to agree to within a few tenths of a second; nudge by eye on a clear moment (sitting down, standing up).',
        f'- Look: the Live page\'s defaults: {theme} theme, the Leva colour scale, {full_scale} mV full scale, thick skeleton '
        '(x2), the view from between the cameras of the take the mat registration came from.',
        '',
        '## Movements',
        '',
        '| time | movement | details | merged steps | length | folder |',
        '|---|---|---|---|---|---|',
    ]
    for r in index:
        lines.append(f"| {r['event_time_local'][11:19]} | {'⚠ ' if r['alert'] else ''}{r['title']} | {r['detail'] or ''} | "
                     f"{r.get('merged') or ''} | {float(r['duration_s']):.1f} s | `{r['folder'].split('/')[-1]}` |")
    lines += ['', '## Segments', '', '| segment | from | to | movements |', '|---|---|---|---|']
    for s in seg_index:
        lines.append(f"| {s['segment']} | {s['start_local'][11:19]} | {s['end_local'][11:19]} | {s['movements']} |")
    lines += ['', 'Only the latest 40 movements were still in the recorder\'s memory; earlier ones from that day were '
              'already gone. The mat board also records every frame to its SD card (`mat_sd.py`), from which the whole '
              'session could be recovered and re-run through the model.', '']
    (root / 'README.md').write_text('\n'.join(lines), encoding='utf-8')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('snapshot', help='copy the running recorder\'s Live replays to <out>/raw')
    s.add_argument('--server', default='http://127.0.0.1:8765')
    s.add_argument('--out', type=Path, required=True)
    e = sub.add_parser('export', help='write CSV / NPY / MP4 from a snapshot folder')
    e.add_argument('folder', type=Path)
    e.add_argument('--no-video', action='store_true')
    e.add_argument('--no-segments', action='store_true', help='no session segment videos')
    e.add_argument('--theme', choices=('dark', 'light'), default='dark')
    e.add_argument('--fps', type=int, default=30)
    e.add_argument('--crf', type=int, default=14)
    e.add_argument('--full-scale', type=int, default=1000, help='mV at the top of the colour scale (Live default 1000)')
    e.add_argument('--chrome', type=Path, default=None, help='a Chromium / Chrome binary (default: Playwright\'s headless shell)')
    e.add_argument('--only', type=int, nargs='*', help='only these movement ids (testing)')
    e.add_argument('--no-clean-light', action='store_true', help='no light-theme copies of the clean videos')
    e.add_argument('--no-merge', action='store_true',
                   help='one folder per replay, as the Live page lists them (default: the steps of one movement merged)')
    a = p.parse_args()
    if a.cmd == 'snapshot':
        snapshot(a.server.rstrip('/'), a.out)
    else:
        export(a.folder, video=not a.no_video, segments=not a.no_segments, theme=a.theme, fps=a.fps, crf=a.crf,
               full_scale=a.full_scale, chrome=a.chrome, only=set(a.only) if a.only else None, merge=not a.no_merge,
               clean_light=not a.no_clean_light)


if __name__ == '__main__':
    main()
