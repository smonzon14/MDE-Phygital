"""Live 3D skeleton for the dashboard: 2D pose on both camera previews, triangulated with the camera
positions of the most recent processed take of the same two phones.

The pose model runs in live_pose_worker.py (.venv-pose, niced), one preview frame in flight per camera, so the
rate follows the compute (and is capped: --live-fps, lower while a take records, lower again if the worker's
CPU passes --live-cpu). Nothing runs unless a dashboard is looking (polled /api/live_pose in the last 3 s) and
Live 3D is on. Every 10 s each camera's full-resolution frame is checked for the AprilTags: that confirms the
preview lines up with the recorded clips' calibration, and if a camera has moved, its position is re-solved
from the tags (their world positions come from the same take's cameras.json).

The Pose settings (pose_settings.py; the dashboard's panel) apply at once: apply_settings(). With "complete from
one camera" on, a joint seen well by only one camera is placed on that camera's ray at its bone's length from a
neighbour already placed, and when only one camera sees the person at all, the whole skeleton comes from that
camera (MediaPipe's own 3D landmarks of the same detection, scaled to the person and moved to where they project
onto the picture). pose3d.src says how each joint was placed: 2 both cameras, 1 one camera, 0 held across a gap.

GET /api/live_pose -> {state, detail, enabled, demo, fps, cpu_pct, latency_ms, calibration, scene, frames,
pose3d} (see LiveManager.view); POST /api/live_pose/settings {"enabled": bool}.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import logging
import math
import os
from pathlib import Path
import subprocess
import threading
import time

import numpy as np

import matreg
import pose_settings as ps
import posekit as pk

log = logging.getLogger('mde.live')

SLOTS = ('camA', 'camB')
COLORS = {'camA': '#fca50a', 'camB': '#4cc9f0'}
POLL_IDLE_S = 3.0            # no dashboard polled for this long: stop feeding the worker
WORKER_IDLE_STOP_S = 300.0   # ... and stop the worker process after this long
TAG_EVERY_S = 10.0           # a full-resolution tag check per camera this often
TAG_MAX_SIDE = 1920
INFLIGHT_TIMEOUT_S = 2.0
MIN_VIS = 0.5                # landmark visibility and presence needed (default; Pose settings: visibility_min)
GATE_FLOOR_PX = 12.0         # two-camera agreement never tighter than this: live frames are only ~640 px
SINGLE_MIN_JOINTS = 4        # fewer joints from both cameras than this: the whole person from one camera
MISS_TOL = 1.25              # a ray missing its bone's sphere by up to 25%: its point nearest the sphere
HOLD_PREV_S = 0.5            # a joint's previous position helps choose between two candidates for this long
WORKER_KEYS = ('live_model', 'detection_conf', 'presence_conf', 'tracking_conf', 'contrast_boost',
               'contrast_strength')
TAG_OK_FRAC = 0.015          # tag corners within 1.5% of the long side: the picture lines up
MOVED_M, MOVED_DEG = 0.15, 4.0    # a single-frame tag fit differs from the take's bundle adjustment by ~5-10 cm
PREVIEW_FPS = 12.0           # the phones' previews: two unsynchronised ones' latest frames differ by up to 1/12 s
CALIB_REFRESH_S = 30.0
RESTART_BACKOFF_S = (2, 5, 10, 30, 60)


def add_arguments(p):
    g = p.add_argument_group('Live 3D (dashboard)')
    g.add_argument('--no-live', action='store_true', help='no live 2D/3D skeleton on the dashboard')
    g.add_argument('--live-fps', type=float, default=None,
                   help="an upper limit on the Pose settings' live frames per second per camera (default: none)")
    g.add_argument('--live-fps-recording', type=float, default=6.0,
                   help='... while a take records (default 6), so recording and the previews stay smooth')
    g.add_argument('--live-cpu', type=float, default=150.0,
                   help="the live pose worker's CPU budget, %% of one core (default 150); fps drops above it")


def create(args, capture, cameras, orch, here):
    if getattr(args, 'no_live', False) or cameras is None:
        return None
    here = Path(here)
    return LiveManager(capture, cameras, here=here, demo=bool(getattr(args, 'demo', False)),
                       python=getattr(args, 'pose_python', None) or here / '.venv-pose' / 'bin' / 'python',
                       max_fps=args.live_fps, rec_fps=args.live_fps_recording, cpu_budget=args.live_cpu,
                       settings=ps.load(here / 'calibration'))


def _age(seconds):
    if seconds < 90:
        return f'{seconds:.0f} s ago'
    if seconds < 5400:
        return f'{seconds / 60:.0f} min ago'
    if seconds < 172800:
        return f'{seconds / 3600:.0f} h ago'
    return f'{seconds / 86400:.0f} days ago'


def scale_intrinsics(K, ref_size, size):
    """K for a picture of `size` (w, h) from K for `ref_size`: the same field of view, scaled per axis."""
    sx, sy = size[0] / ref_size[0], size[1] / ref_size[1]
    K = np.asarray(K, float)
    return np.array([[K[0, 0] * sx, K[0, 1] * sx, (K[0, 2] + 0.5) * sx - 0.5],
                     [0.0, K[1, 1] * sy, (K[1, 2] + 0.5) * sy - 0.5],
                     [0.0, 0.0, 1.0]])


def nearest(hist, t_ms, tol_ms):
    """The (t_ms, ...) entry of hist closest in time to t_ms, if within tol_ms."""
    best = None
    for e in hist:
        d = abs(e[0] - t_ms)
        if d <= tol_ms and (best is None or d < abs(best[0] - t_ms)):
            best = e
    return best


def good_joints(p, vis_min=MIN_VIS):
    """Landmarks rated at least vis_min visible (and present, when the presence column is there)."""
    p = np.asarray(p, float)
    ok = p[:, 2] >= vis_min
    if p.shape[1] > 3:
        ok &= p[:, 3] >= vis_min
    return ok


def triangulate_pair(KA, RA, tA, ptsA, KB, RB, tB, ptsB, gate_px, vis_min=MIN_VIS):
    """33 landmarks from one frame of each camera. pts: (33, >=3) pixels + visibility (+ presence); a joint is
    kept when both views rate it >= vis_min and it reprojects within gate_px in both.
    Returns X (33,3) with NaN where dropped, conf (33,), err_px (33,) (NaN where dropped)."""
    ptsA, ptsB = np.asarray(ptsA, float), np.asarray(ptsB, float)
    ok = good_joints(ptsA, vis_min) & good_joints(ptsB, vis_min)
    X = np.full((pk.N_LM, 3), np.nan)
    err = np.full(pk.N_LM, np.nan)
    conf = np.zeros(pk.N_LM)
    if not ok.any():
        return X, conf, err
    Ps = np.stack([pk.projection_matrix(KA, RA, tA), pk.projection_matrix(KB, RB, tB)])
    idx = np.flatnonzero(ok)
    Xi, e = pk.triangulate(Ps, np.stack([ptsA[idx, :2], ptsB[idx, :2]]), w=np.stack([ptsA[idx, 2], ptsB[idx, 2]]))
    e = e.max(axis=0)
    keep = e <= gate_px
    X[idx[keep]] = Xi[keep]
    err[idx[keep]] = e[keep]
    conf[idx[keep]] = np.minimum(ptsA[idx[keep], 2], ptsB[idx[keep], 2])
    return X, conf, err


# ---- completing joints from one camera ------------------------------------------------------------

# Joint pairs beyond posekit.BONES that single-view joints can hang from, with typical adult lengths (m).
EXTRA_EDGES = tuple(
    e for side in ('left', 'right') for e in (
        (f'{side}_wrist', f'{side}_pinky', 0.085), (f'{side}_wrist', f'{side}_index', 0.09),
        (f'{side}_wrist', f'{side}_thumb', 0.06), (f'{side}_ankle', f'{side}_heel', 0.07),
        (f'{side}_ankle', f'{side}_foot_index', 0.16), (f'{side}_shoulder', f'{side}_ear', 0.19),
        (f'{side}_ear', 'nose', 0.11), ('nose', f'{side}_eye_inner', 0.035), ('nose', f'{side}_eye', 0.045),
        ('nose', f'{side}_eye_outer', 0.06), ('nose', f'mouth_{side}', 0.04)))


def take_bone_lengths(folder):
    """The person's bone lengths (m) in a processed take: take.json's triangulation stage, else the median over
    its pose3d.csv; {} if neither."""
    folder = Path(folder)
    try:
        tj = json.loads((folder / 'take.json').read_text(encoding='utf-8'))
        bl = (((tj.get('pose') or {}).get('stages') or {}).get('triangulation') or {}).get('bone_lengths_m')
        if bl:
            return {k: float(v) for k, v in bl.items() if k in pk.BONES and v}
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    try:
        d = pk.read_pose3d(folder / 'pose3d.csv')
        return pk.bone_lengths(d['xyz'], ~np.isnan(d['xyz']).any(axis=2))
    except (OSError, ValueError, KeyError, IndexError):
        return {}


def body_edges(lengths=None):
    """[(i, j, length m, level)] for completing joints, and the body scale (vs a typical adult). Level 0: the body's
    bones (measured; one missing on one side takes the other side's; else typical x body scale), tried first;
    level 1: hands, feet and face, typical adult lengths x body scale."""
    lengths = {k: v for k, v in (lengths or {}).items() if v}
    for name in pk.BONES:
        if name not in lengths:
            twin = name.replace('left_', 'right_') if name.startswith('left_') else name.replace('right_', 'left_')
            if lengths.get(twin):
                lengths[name] = lengths[twin]
    scale = pk.body_scale_ratio(lengths) or 1.0
    edges = [(pk.IDX[a], pk.IDX[b], float(lengths.get(name) or scale * sum(rng) / 2), 0)
             for name, (a, b, rng) in pk.BONES.items()]
    edges += [(pk.IDX[a], pk.IDX[b], float(L * scale), 1) for a, b, L in EXTRA_EDGES]
    return edges, scale


def rot_z_to(v):
    """The smallest rotation taking the optical axis (0, 0, 1) to direction v."""
    v = np.asarray(v, float)
    v = v / np.linalg.norm(v)
    axis = np.cross([0.0, 0.0, 1.0], v)
    s = float(np.linalg.norm(axis))
    if s < 1e-9:
        return np.eye(3)
    return pk.rodrigues(axis / s * math.atan2(s, float(v[2])))


def pixel_ray(K, R, t, uv):
    """World ray (camera centre, unit direction) through pixel uv."""
    d = R.T @ np.linalg.solve(K, [float(uv[0]), float(uv[1]), 1.0])
    return -R.T @ t, d / np.linalg.norm(d)


def ray_sphere(C, d, centre, L):
    """Points of the ray C + s d (s > 0, |d| = 1) at distance L from centre (0, 1 or 2); if the ray misses the
    sphere by less than MISS_TOL, its point nearest the centre."""
    oc = C - centre
    b = float(d @ oc)
    disc = b * b - (float(oc @ oc) - L * L)
    if disc >= 0:
        r = math.sqrt(disc)
        return [C + s * d for s in (-b - r, -b + r) if s > 0]
    P = C - b * d
    return [P] if -b > 0 and np.linalg.norm(P - centre) <= MISS_TOL * L else []


def hip_uv(pts):
    pts = np.asarray(pts, float)
    return (pts[pk.IDX['left_hip'], :2] + pts[pk.IDX['right_hip'], :2]) / 2


def mp_in_camera(world, K, pts):
    """MediaPipe's world landmarks (hip-centred, in the axes of a camera looking straight at the person) in this
    camera's axes: turned from the optical axis to the ray through the hips."""
    return (rot_z_to(np.linalg.solve(K, [*hip_uv(pts), 1.0])) @ np.asarray(world, float).T).T


def mp_scale(world, lengths):
    """MediaPipe's world landmarks are an average-sized person: the factor to this person's bone lengths."""
    W = np.asarray(world, float)
    r = [lengths[n] / np.linalg.norm(W[pk.IDX[a]] - W[pk.IDX[b]]) for n, (a, b, _) in pk.BONES.items()
         if lengths.get(n) and np.linalg.norm(W[pk.IDX[a]] - W[pk.IDX[b]]) > 0.02]
    return float(np.median(r)) if r else 1.0


def complete_joints(X, src, conf, views, edges, vis_min, prev=None):
    """Joints seen well by one camera only (or rejected by the two-camera agreement gate; then the view rating it
    more visible): on that camera's ray, at the bone's length from a neighbour already placed (the body's bones
    before the hands', feet's and face's, both cameras' neighbours before one camera's). Of the ray's two
    points at that distance, the one whose direction from the neighbour agrees with MediaPipe's own 3D estimate in
    that view; else the one nearest the joint's previous position (prev: {i: (t, xyz, conf)}).
    views: {slot: {K, R, t, pts (33, >=3), world (33,3) | None}}. Updates X, src, conf in place."""
    good = {s: good_joints(v['pts'], vis_min) for s, v in views.items()}
    mp = {s: (mp_in_camera(v['world'], v['K'], v['pts']) if v.get('world') is not None else None)
          for s, v in views.items()}
    adj = {}
    for i, j, L, level in edges:
        adj.setdefault(i, []).append((j, L, level))
        adj.setdefault(j, []).append((i, L, level))
    todo = [i for i in range(pk.N_LM) if np.isnan(X[i]).any() and any(g[i] for g in good.values())]
    for max_level in (0, 1):
        _complete(X, src, conf, views, good, mp, adj, todo, max_level, prev)


def _complete(X, src, conf, views, good, mp, adj, todo, max_level, prev):
    changed = True
    while todo and changed:
        changed = False
        for i in list(todo):
            s = max((s for s in views if good[s][i]), key=lambda s: views[s]['pts'][i][2])
            v = views[s]
            C, d = pixel_ray(v['K'], v['R'], v['t'], v['pts'][i][:2])
            for j, L, level in sorted(adj.get(i, ()), key=lambda e: (e[2], -src[e[0]])):
                if level > max_level or np.isnan(X[j]).any():
                    continue
                cands = ray_sphere(C, d, X[j], L)
                if not cands:
                    continue
                P = cands[0]
                if len(cands) == 2:
                    P = _choose(cands, X[j], L, v['R'], None if mp[s] is None else mp[s][i] - mp[s][j],
                                prev.get(i) if prev else None)
                X[i], src[i], conf[i] = P, 1, float(v['pts'][i][2])
                todo.remove(i)
                changed = True
                break


def _choose(cands, anchor, L, R, want, prev):
    """The two candidates differ only in depth along the ray: the one nearer MediaPipe's bone (camera axes, scaled
    to length L) plus nearer the joint's previous position (on T0005, hiding one camera's view of joints both
    cameras saw: median 4.3 cm from the two-camera position, vs 4.7 cm with MediaPipe's bone alone and 30 cm
    taking the point nearer the camera); with neither, the nearer the camera."""
    n = np.linalg.norm(want) if want is not None else 0.0
    w = want * (L / n) if n > 1e-6 else None
    if w is None and prev is None:
        return cands[0]
    return min(cands, key=lambda P: (float(np.linalg.norm(R @ (P - anchor) - w)) if w is not None else 0.0)
               + (float(np.linalg.norm(P - prev[1])) if prev is not None else 0.0))


def _translation(K, M, uv, w):
    """T so that the points M + T (camera axes) project onto uv: linear least squares, weights w."""
    du, dv = uv[:, 0] - K[0, 2], uv[:, 1] - K[1, 2]
    n = len(M)
    A = np.zeros((2 * n, 3))
    b = np.zeros(2 * n)
    A[0::2, 0], A[0::2, 2], b[0::2] = -K[0, 0], du, K[0, 0] * M[:, 0] - du * M[:, 2]
    A[1::2, 1], A[1::2, 2], b[1::2] = -K[1, 1], dv, K[1, 1] * M[:, 1] - dv * M[:, 2]
    sw = np.repeat(np.sqrt(np.asarray(w, float)), 2)
    T, *_ = np.linalg.lstsq(A * sw[:, None], b * sw, rcond=None)
    return T


TORSO = [pk.IDX[n] for n in ('left_shoulder', 'right_shoulder', 'left_hip', 'right_hip')]


def place_from_one_view(K, R, t, pts, world, vis_min, lengths, prev_hip=None, depth_ratio=1.0):
    """The whole person from one camera: MediaPipe's world landmarks of the same detection, turned into this
    camera's axes, scaled to the person's bone lengths and moved to where they project onto the 2D landmarks
    (least squares over the joints seen well; the torso's size in the picture sets the depth, times depth_ratio:
    this camera's correction learnt while both cameras saw the person, as MediaPipe's 3D shape biases it). With too
    little of the torso seen, at the hips' previous distance (prev_hip, world) along the new ray. Returns (X (33,3)
    world with NaN for joints not seen well, hips' world position), or None."""
    pts = np.asarray(pts, float)
    ok = good_joints(pts, vis_min)
    if not ok.any():
        return None
    W = mp_scale(world, lengths) * np.asarray(world, float)
    dirn = np.linalg.solve(K, [*hip_uv(pts), 1.0])
    T = None
    if ok.sum() >= 4 and ok[TORSO].sum() >= 2:
        for _ in range(3):
            M = (rot_z_to(dirn) @ W.T).T
            Tn = _translation(K, M[ok], pts[ok, :2], pts[ok, 2])
            if not (0.3 < Tn[2] < 20):
                T = None
                break
            T, dirn = Tn, Tn
        if T is not None:
            T = T * depth_ratio
    if T is None:
        if prev_hip is None:
            return None
        dist = float(np.linalg.norm(R @ np.asarray(prev_hip, float) + t))
        T = dirn / np.linalg.norm(dirn) * dist
    M = (rot_z_to(T) @ W.T).T
    X = (R.T @ (M + T - t).T).T
    X[~ok] = np.nan
    return X, R.T @ (T - t)


def depth_correction(v, hip_world, lengths, vis_min):
    """true / estimated distance of the hips for this view's single-view placement, while both cameras place the
    hips (hip_world): MediaPipe's 3D shape biases the depth from the torso's size (T0005: 8-12% too far)."""
    raw = place_from_one_view(v['K'], v['R'], v['t'], v['pts'], v['world'], vis_min, lengths)
    if raw is None:
        return None
    est = float(np.linalg.norm(v['R'] @ raw[1] + v['t']))
    return float(np.linalg.norm(v['R'] @ hip_world + v['t'])) / est if est > 0 else None


def slot_phone_names(cameras):
    """{slot: the phone's name as the dashboard shows it} for the two slots (None if unknown)."""
    snap = cameras.snapshot()
    by_key = {c['key']: c['name'] for c in snap.get('list') or []}
    out = {}
    for slot in SLOTS:
        s = (snap.get('slots') or {}).get(slot) or {}
        out[slot] = by_key.get(s.get('key')) or s.get('assigned_name')
    return out


def _take_time(folder, fallback):
    """When the take was recorded (unix s): take.json's clock anchor, else `fallback`."""
    try:
        return json.loads((folder / 'take.json').read_text(encoding='utf-8'))['clock']['anchor_unix_ns'] / 1e9
    except (OSError, ValueError, KeyError, TypeError):
        return fallback


def find_calibration(sessions_dir, names, cache=None):
    """The most recently RECORDED take whose cameras.json has camA and camB = `names` (not the most recently
    reprocessed one): (take_id, cameras_json, take_time), or None. cache: path -> (mtime, json, take_time)."""
    cache = {} if cache is None else cache
    try:
        files = list(Path(sessions_dir).glob('*/cameras.json'))
    except OSError:
        return None
    found = []
    for f in files:
        try:
            mt = f.stat().st_mtime
        except OSError:
            continue
        hit = cache.get(str(f))
        if hit is None or hit[0] != mt:
            try:
                hit = (mt, json.loads(f.read_text(encoding='utf-8')), _take_time(f.parent, mt))
            except (OSError, ValueError):
                continue
            cache[str(f)] = hit
        c = hit[1].get('cameras') or {}
        if all((c.get(s) or {}).get('device_name') == names.get(s) and names.get(s)
               and (c.get(s) or {}).get('extrinsics') for s in SLOTS):
            found.append((hit[2], f.parent.name, hit[1]))
    if not found:
        return None
    mt, take_id, cj = max(found, key=lambda x: x[0])
    return take_id, cj, mt


class Calibration:
    """Camera intrinsics (at the recorded clips' size) and poses, tags and mat in one take's world frame."""

    def __init__(self, take_id, cj, mtime, mat_reg=None, source='take'):
        self.take_id, self.cj, self.mtime, self.source = take_id, cj, mtime, source
        self.cams = {}
        for slot in SLOTS:
            c = cj['cameras'][slot]
            i, e = c['intrinsics'], c['extrinsics']
            self.cams[slot] = {
                'K': np.array([[i['fx'], 0, i['cx']], [0, i['fy'], i['cy']], [0, 0, 1]], float),
                'size': (int(c['width']), int(c['height'])),
                'R': np.asarray(e['R_world_to_cam'], float), 't': np.asarray(e['t_world_to_cam_m'], float),
                'R_take': np.asarray(e['R_world_to_cam'], float), 't_take': np.asarray(e['t_world_to_cam_m'], float),
                'source': 'take', 'fov': 'unknown', 'note': None}
        size = float((cj.get('tag') or {}).get('size_m') or pk.TAG_SIZE_M)
        self.tag_size = size
        self.tags = {}
        for tid, tw in (cj.get('tags_world') or {}).items():
            R, c = np.asarray(tw['R'], float), np.asarray(tw['centre_m'], float)
            self.tags[str(tid)] = {'R': R, 'centre': c, 'corners': pk.tag_object_points(size) @ R.T + c}
        self.mat = matreg.to_world(mat_reg, cj) if mat_reg else None

    def K(self, slot, size):
        c = self.cams[slot]
        return scale_intrinsics(c['K'], c['size'], size)

    def label(self, now=None):
        live = [s for s in SLOTS if self.cams[s]['source'] == 'live_tags']
        base = f"camera positions from {self.take_id} ({_age((now or time.time()) - self.mtime)})"
        return base + (f"; {', '.join(live)} re-solved from the tags" if live else '')

    def warning(self):
        notes = [self.cams[s]['note'] for s in SLOTS if self.cams[s]['note']]
        return '; '.join(notes) or None

    def scene(self, sizes):
        cams = []
        for slot in SLOTS:
            c = self.cams[slot]
            size = sizes.get(slot) or c['size']
            K = self.K(slot, size)
            cams.append({'name': slot, 'position': np.round(-c['R'].T @ c['t'], 4).tolist(),
                         'R': np.round(c['R'], 6).tolist(),
                         'K': {'fx': round(K[0, 0], 2), 'fy': round(K[1, 1], 2), 'cx': round(K[0, 2], 2),
                               'cy': round(K[1, 2], 2)},
                         'size': [int(size[0]), int(size[1])], 'color': COLORS[slot]})
        tags = [{'id': int(tid), 'R': np.round(t['R'], 6).tolist(), 'centre': np.round(t['centre'], 4).tolist(),
                 'size_m': self.tag_size} for tid, t in sorted(self.tags.items())]
        return {'cameras': cams, 'tags': tags, 'mat': self.mat}

    def apply_tag_check(self, slot, reply):
        """A worker 'tags' reply for this camera. The take's pose still fits the tags: the preview lines up (same
        field of view), keep it. It doesn't, but a fresh fit from >= 2 tags does: the camera moved, use the fresh
        pose. Neither: another zoom or crop (or the tags moved), say so."""
        c = self.cams[slot]
        ok_px = TAG_OK_FRAC * max(reply.get('w') or 1, reply.get('h') or 1)
        if not [t for t in (reply.get('tags') or {}) if t in self.tags]:
            c['fov'] = 'unknown'
            return
        err0, pnp = reply.get('err0_px'), reply.get('pnp')
        take_fits = err0 is not None and err0 <= ok_px and c['source'] == 'take'
        if take_fits or (c['source'] == 'live_tags' and err0 is not None and err0 <= ok_px):
            c['fov'] = 'ok'
            return
        if pnp and pnp.get('n_tags', 0) >= 2 and pnp['err_px'] <= ok_px:
            R, t = np.asarray(pnp['R'], float), np.asarray(pnp['t'], float)
            moved_m = float(np.linalg.norm((-R.T @ t) - (-c['R_take'].T @ c['t_take'])))
            moved_deg = pk.rot_angle_deg(R @ c['R_take'].T)
            c['fov'] = 'ok'
            if moved_m > MOVED_M or moved_deg > MOVED_DEG:
                c['R'], c['t'], c['source'] = R, t, 'live_tags'
                c['note'] = (f'{slot} moved since {self.take_id} ({moved_m * 100:.0f} cm, {moved_deg:.0f}°): '
                             'using its position from the live tags')
            return
        if err0 is not None:
            c['fov'] = 'mismatch'
            c['note'] = (f"{slot}'s live picture doesn't line up with {self.take_id} (tags off by {err0:.0f} px): "
                         'moved, another zoom or crop, or the tags moved; 3D is approximate')


class WorkerClient:
    """live_pose_worker.py: binary requests on stdin, JSON-line replies to on_message (reader thread)."""

    def __init__(self, cmd, cwd, on_message):
        self.cmd, self.cwd, self.on_message = [str(c) for c in cmd], str(cwd), on_message
        self.proc = None
        self.ready = False
        self.tail = deque(maxlen=20)
        self._lock = threading.Lock()

    def start(self):
        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     cwd=self.cwd, start_new_session=True)
        threading.Thread(target=self._read, name='live-worker-out', daemon=True).start()
        threading.Thread(target=self._err, name='live-worker-err', daemon=True).start()

    @property
    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def _read(self):
        try:
            for line in self.proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get('op') == 'ready':
                    self.ready = True
                self.on_message(msg)
        except (OSError, ValueError):
            pass

    def _err(self):
        try:
            for line in self.proc.stderr:
                s = line.decode('utf-8', 'replace').rstrip()
                if s:
                    self.tail.append(s[:300])
        except (OSError, ValueError):
            pass

    def send(self, header, data=b''):
        with self._lock:
            self.proc.stdin.write(json.dumps(dict(header, len=len(data)), separators=(',', ':')).encode() + b'\n'
                                  + data)
            self.proc.stdin.flush()

    def close(self):
        p = self.proc
        if p is None:
            return
        if p.poll() is None:
            try:
                self.send({'op': 'quit'})
                p.wait(timeout=3)
            except Exception:
                p.terminate()
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=2)
        for pipe in (p.stdin, p.stdout, p.stderr):
            try:
                pipe.close()
            except (OSError, ValueError):
                pass


# ---- the demo: a simulated person and scene, no worker -----------------------------------------

def _look_at(centre, target, up=(0, 0, 1)):
    centre, target, up = (np.asarray(v, float) for v in (centre, target, up))
    z = target - centre
    z /= np.linalg.norm(z)
    x = np.cross(z, up)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.stack([x, y, z])
    return R, -R @ centre


def demo_skeleton(t):
    """33 MediaPipe landmarks (m) of a person standing by the bed, swaying and waving; z up."""
    sway = 0.04 * math.sin(t * 0.9)
    base = np.array([1.1 + 0.15 * math.sin(t * 0.25), -0.45, 0.0])
    yaw = 0.35 * math.sin(t * 0.2)
    wave = math.sin(t * 2.2)
    P = {}
    hc = np.array([sway, 0.0, 1.62])
    P['nose'] = hc + [0, -0.09, 0]
    for side, s in (('left', 1), ('right', -1)):
        P[f'{side}_eye_inner'] = hc + [0.015 * s, -0.08, 0.035]
        P[f'{side}_eye'] = hc + [0.032 * s, -0.075, 0.035]
        P[f'{side}_eye_outer'] = hc + [0.048 * s, -0.07, 0.035]
        P[f'{side}_ear'] = hc + [0.075 * s, 0.0, 0.01]
        P[f'mouth_{side}'] = hc + [0.025 * s, -0.08, -0.04]
        sh = np.array([0.19 * s + sway, 0.0, 1.43])
        P[f'{side}_shoulder'] = sh
        if side == 'right':                          # waving arm
            el = sh + [-0.12, -0.05, 0.22]
            wr = el + [-0.05 + 0.12 * wave, -0.04, 0.24]
        else:
            el = sh + [0.04, 0.02, -0.28]
            wr = el + [0.02, -0.06, -0.25]
        P[f'{side}_elbow'], P[f'{side}_wrist'] = el, wr
        P[f'{side}_pinky'] = wr + [0.02 * s, -0.02, -0.06]
        P[f'{side}_index'] = wr + [0.0, -0.03, -0.07]
        P[f'{side}_thumb'] = wr + [-0.02 * s, -0.03, -0.04]
        hip = np.array([0.11 * s + sway * 0.5, 0.0, 0.95])
        knee = hip + [0.01 * s, -0.03 + 0.04 * math.sin(t * 0.9 + s), -0.45]
        ankle = knee + [0.0, 0.02, -0.42]
        P[f'{side}_hip'], P[f'{side}_knee'], P[f'{side}_ankle'] = hip, knee, ankle
        P[f'{side}_heel'] = ankle + [0, 0.05, -0.05]
        P[f'{side}_foot_index'] = ankle + [0, -0.15, -0.07]
    c, s_ = math.cos(yaw), math.sin(yaw)
    Rz = np.array([[c, -s_, 0], [s_, c, 0], [0, 0, 1]])
    return np.stack([Rz @ np.asarray(P[n], float) + base for n in pk.LANDMARKS])


def demo_calibration():
    """A two-camera scene for --demo: cameras like the real ones' layout, four tags, and a mat."""
    size = (640, 360)                                     # the simulated phones' preview (landscape)
    f = 520.0
    cj = {'tag': {'size_m': 0.14}, 'cameras': {}, 'tags_world': {}}
    poses = {'camA': _look_at((3.4, -2.6, 1.7), (1.0, -0.2, 0.8)), 'camB': _look_at((-1.6, -3.0, 1.9), (1.0, -0.2, 0.8))}
    for slot, (R, t) in poses.items():
        cj['cameras'][slot] = {'device_name': f'Demo iPhone {slot[-1]}', 'width': size[0], 'height': size[1],
                               'intrinsics': {'fx': f, 'fy': f, 'cx': size[0] / 2 - 0.5, 'cy': size[1] / 2 - 0.5},
                               'extrinsics': {'R_world_to_cam': R.tolist(), 't_world_to_cam_m': t.tolist()}}
    for tid, centre, yaw in ((0, (0, 0, 0), 0.0), (1, (2.2, 0.1, 0), 0.4), (2, (2.1, 1.3, 0), -0.3),
                             (3, (-0.2, 1.2, 0), 0.2)):
        c, s = math.cos(yaw), math.sin(yaw)
        cj['tags_world'][str(tid)] = {'R': [[c, -s, 0], [s, c, 0], [0, 0, 1]], 'centre_m': list(centre)}
    cal = Calibration('demo scene', cj, time.time())
    cal.mat = {'corners': [[0.15, 0.2, 0.5], [2.05, 0.2, 0.5], [2.05, 0.75, 0.5], [0.15, 0.75, 0.5]],
               'rows': 18, 'cols': 64, 'tag_id': 0}
    return cal, size


# ---- the manager ------------------------------------------------------------------------------

class LiveManager:
    name = 'live'
    prefixes = ('/api/live_pose',)

    def __init__(self, capture, cameras, *, here, demo=False, python=None, max_fps=None, rec_fps=6.0,
                 cpu_budget=150.0, sessions_dir=None, calibration_dir=None, worker_factory=None, tick_s=0.02,
                 settings=None):
        self.capture, self.cameras, self.here, self.demo = capture, cameras, Path(here), demo
        self.python = Path(python) if python else self.here / '.venv-pose' / 'bin' / 'python'
        self.script = self.here / 'live_pose_worker.py'
        self.models = self.here / 'models'
        self.max_fps = float(max_fps) if max_fps else None          # --live-fps: a limit on settings' live_fps
        self.rec_fps, self.cpu_budget = float(rec_fps), float(cpu_budget)
        self.settings = ps.clean(settings)
        self._config_dirty, self.config_pending = True, False
        self.model_loaded, self.model_note, self.worker_contrast = None, None, None
        self.sessions_dir = Path(sessions_dir) if sessions_dir else Path(capture.output)
        self.calibration_dir = Path(calibration_dir) if calibration_dir else self.here / 'calibration'
        self.worker_factory = worker_factory
        self.tick_s = tick_s
        self.lock = threading.RLock()
        self.enabled = True
        self.last_poll = -1e9
        self.state, self.detail = ('idle', 'waiting for a dashboard')
        self.worker = None
        self.worker_error = None
        self._restarts = 0
        self._next_start = 0.0
        self._last_active = -1e9
        self._id = 0
        self.inflight, self.tag_inflight, self._inflight_t = {}, {}, {}
        self._last_send = -1e9
        self._last_sent = {s: -1e9 for s in SLOTS}
        self._last_seq = {}
        self._last_tags = {s: -1e9 for s in SLOTS}
        self.hist = {s: deque(maxlen=12) for s in SLOTS}
        self.frames = {s: None for s in SLOTS}
        self.sizes = {}
        self.pose3d = None
        self._filter = self._make_filter()
        self.bone_lengths = {}
        self._edges, self.body_scale = body_edges({})
        self._last_raw = {}                      # joint -> (t_s, xyz, conf): its last placement, for gaps
        self._hip = None                         # (t_s, world xyz) of the hips, for single-view continuity
        self.depth_ratio = {}                    # slot -> learnt single-view depth correction (EMA)
        self._frame_times = {s: deque(maxlen=30) for s in SLOTS}
        self._pair_times = deque(maxlen=30)
        self._cpu = deque(maxlen=50)
        self.cpu_pct = None
        self.fps_adapt = 15.0
        self._next_adapt = 0.0
        self.latency_ms = None
        self.calib = None
        self._calib_key = None
        self._next_calib = 0.0
        self._cj_cache = {}
        self.mat_reg, self.mat_error = None, None
        self._stop = threading.Event()
        self._thread = None
        if demo:
            self.calib, self._demo_size = demo_calibration()
            self._demo_t0 = time.monotonic()

    # -- lifecycle
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name='live-pose', daemon=True)
            self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._stop_worker()

    def _stop_worker(self):
        w, self.worker = self.worker, None
        self.inflight.clear()
        self.tag_inflight.clear()
        self._inflight_t.clear()
        if w is not None:
            w.close()

    # -- HTTP
    def status(self):
        pairs = self._rate(self._pair_times)
        return {'enabled': self.enabled, 'state': self.state, 'pairs_fps': pairs,
                'calibration': self.calib.label() if self.calib is not None else None,
                'model': self._model_in_effect(), 'fps_target': round(self._target_fps(), 1)}

    # -- settings
    def apply_settings(self, settings):
        """New Pose settings (pose_settings.clean()d). Safe from an HTTP thread: it only stores them. The loop
        sends the worker its part (model, confidences, contrast boost) on its next tick; the worker recreates its
        landmarkers only when the model or a confidence changed. Everything else applies from the next frame."""
        new = ps.clean(settings)
        with self.lock:
            old, self.settings = self.settings, new
            if any(old[k] != new[k] for k in WORKER_KEYS):
                self._config_dirty = True
            if ps.smoothing_params(old) != ps.smoothing_params(new):
                self._filter = self._make_filter()
        if old != new:
            log.info('live 3D: pose settings applied')

    def _make_filter(self):
        p = ps.smoothing_params(self.settings)
        return pk.OneEuro(min_cutoff=p[0], beta=p[1]) if p else None

    def _model(self):
        """The live model to run: the settings' one, if its file is there (else full)."""
        want = self.settings['live_model']
        if want != 'full' and not (self.models / f'pose_landmarker_{want}.task').exists():
            self.model_note = f'pose_landmarker_{want}.task is missing (setup.sh): using full'
            return 'full'
        self.model_note = None
        return want

    def _model_in_effect(self):
        m = self.model_loaded or (None if self.demo else f'pose_landmarker_{self._model()}')
        return m.replace('pose_landmarker_', '') if m else None

    def _send_config(self):
        st = self.settings
        msg = {'op': 'config', 'model': self._model(), 'detection_conf': st['detection_conf'],
               'presence_conf': st['presence_conf'], 'tracking_conf': st['tracking_conf'],
               'contrast_boost': st['contrast_boost'], 'contrast_strength': st['contrast_strength']}
        self._config_dirty, self.config_pending = False, True
        try:
            self.worker.send(msg)
        except (OSError, ValueError):
            self._config_dirty, self.config_pending = True, False

    def _gate_px(self, long_side):
        return max(self.settings['reproj_gate_pct'] / 100.0 * long_side, GATE_FLOOR_PX)

    def _settings_view(self):
        st = self.settings
        long_side = max(max(self.sizes.values(), key=max)) if self.sizes else 640
        sm = ps.smoothing_params(st)
        return {'model': self._model_in_effect(), 'model_requested': st['live_model'],
                'pending': bool(self._config_dirty or self.config_pending), 'note': self.model_note,
                'live_fps': st['live_fps'], 'fps_target': round(self._target_fps(), 1),
                'visibility_min': st['visibility_min'], 'reproj_gate_pct': st['reproj_gate_pct'],
                'reproj_gate_px': round(self._gate_px(long_side), 1), 'single_view': st['single_view'],
                'max_gap_s': st['max_gap_s'], 'smoothing': st['smoothing'], 'smoothing_params': list(sm) if sm else None,
                'contrast_boost': st['contrast_boost'], 'contrast_strength': st['contrast_strength'],
                'detection_conf': st['detection_conf'], 'presence_conf': st['presence_conf'],
                'tracking_conf': st['tracking_conf'], 'body_scale': round(self.body_scale, 3),
                'depth_correction': {k: round(v, 3) for k, v in self.depth_ratio.items()}}

    def handle(self, h, method, path, query, body):
        if method == 'GET' and path == '/api/live_pose':
            self.last_poll = time.monotonic()
            h._reply(200, self.view())
            return True
        if method == 'POST' and path == '/api/live_pose/settings':
            if 'enabled' in (body or {}):
                self.enabled = bool(body['enabled'])
                if self.enabled:
                    self.last_poll = time.monotonic()
            h._reply(200, {'ok': True, 'enabled': self.enabled,
                           'message': f"Live 3D {'on' if self.enabled else 'off'}"})
            return True
        return False

    @staticmethod
    def _rate(times):
        if len(times) < 2 or time.monotonic() - times[-1] > 1.5:
            return 0.0
        return round((len(times) - 1) / max(times[-1] - times[0], 1e-3), 1)

    def view(self):
        now_ms = time.monotonic() * 1000
        with self.lock:
            frames = {}
            for s in SLOTS:
                f = self.frames[s]
                frames[s] = None if f is None else dict(f, age_ms=round(now_ms - f['t_ms']))
            pose = None if self.pose3d is None else dict(self.pose3d, age_ms=round(now_ms - self.pose3d['t_ms']))
            cal = self.calib
            calib = None
            if cal is not None:
                calib = {'take_id': cal.take_id, 'label': cal.label(), 'warning': cal.warning(),
                         'source': 'live_tags' if any(cal.cams[s]['source'] == 'live_tags' for s in SLOTS) else 'take',
                         'age_s': round(time.time() - cal.mtime), 'fov': {s: cal.cams[s]['fov'] for s in SLOTS}}
                if self.mat_error:
                    calib['warning'] = '; '.join(x for x in (calib['warning'], self.mat_error) if x)
            return {'state': self.state, 'detail': self.detail, 'enabled': self.enabled, 'demo': self.demo,
                    'fps': {'camA': self._rate(self._frame_times['camA']), 'camB': self._rate(self._frame_times['camB']),
                            'pairs': self._rate(self._pair_times), 'target': round(self._target_fps(), 1)},
                    'cpu_pct': self.cpu_pct, 'latency_ms': self.latency_ms,
                    'recording_capped': bool(self.capture.active),
                    'calibration': calib, 'scene': cal.scene(self.sizes) if cal is not None else None,
                    'settings': self._settings_view(), 'frames': frames, 'pose3d': pose}

    # -- the loop
    def _fps_cap(self):
        cap = float(self.settings['live_fps'])
        return min(cap, self.max_fps) if self.max_fps else cap

    def _target_fps(self):
        cap = self._fps_cap()
        if self.capture.active:
            cap = min(cap, self.rec_fps)
        return max(1.0, min(cap, self.fps_adapt))

    def _loop(self):
        while not self._stop.wait(self.tick_s):
            try:
                self._tick()
            except Exception:
                log.exception('live pose')

    def _tick(self):
        now = time.monotonic()
        active = self.enabled and now - self.last_poll < POLL_IDLE_S
        if not active:
            self.state, self.detail = ('off', 'Live 3D is off') if not self.enabled else ('idle', 'no dashboard is looking')
            if self.worker is not None and now - self._last_active > WORKER_IDLE_STOP_S:
                self._stop_worker()
            return
        self._last_active = now
        if self.demo:
            self._demo_tick(now)
            return
        if now >= self._next_calib:
            self._next_calib = now + CALIB_REFRESH_S
            self._refresh_calibration()
        if not self._ensure_worker(now):
            return
        if self._config_dirty:
            self._send_config()
        target = self._target_fps()
        encs = {s: e for s, e in ((s, self.cameras.preview(s)) for s in SLOTS) if e is not None}
        busy = any(now - self.inflight[s] < INFLIGHT_TIMEOUT_S for s in encs if s in self.inflight)
        if not busy and now - self._last_send >= 1.0 / target:
            # both cameras' newest frames together (one frame in flight per camera), so they pair up
            sent = []
            for slot, enc in encs.items():
                seq, jpeg = enc.latest()
                if jpeg is None or seq == self._last_seq.get(slot):
                    continue
                t_ms = (enc.mono or time.monotonic_ns()) // 1_000_000
                self._id += 1
                try:
                    self.worker.send({'op': 'frame', 'cam': slot, 'id': self._id, 't_ms': t_ms}, jpeg)
                except (OSError, ValueError):
                    return
                self.inflight[slot], self._inflight_t[slot] = now, t_ms
                self._last_sent[slot], self._last_seq[slot] = now, seq
                sent.append(slot)
            if sent:
                self._last_send = now
            for slot in sent:
                if self.calib is not None and now - self._last_tags[slot] > TAG_EVERY_S \
                        and now - self.tag_inflight.get(slot, -1e9) > INFLIGHT_TIMEOUT_S * 5:
                    self._last_tags[slot] = now
                    self._send_tag_check(slot, encs[slot], now)
        self.state = 'running' if self.calib is not None else 'no_calibration'
        self.detail = '' if self.calib is not None else (
            '3D needs one processed take of these two phones; showing 2D on the previews')
        if now >= self._next_adapt:
            self._next_adapt = now + 2.0
            self._adapt()

    def _send_tag_check(self, slot, enc, now):
        snap = getattr(enc, 'snapshot', None)
        jpeg = snap(TAG_MAX_SIDE) if snap else None
        cal = self.calib
        if not jpeg or cal is None:
            return
        c = cal.cams[slot]
        self._id += 1
        try:
            self.worker.send({'op': 'tags', 'cam': slot, 'id': self._id, 'K_ref': c['K'].tolist(),
                              'ref_size': list(c['size']),
                              'world': {tid: t['corners'].tolist() for tid, t in cal.tags.items()},
                              'R0': c['R'].tolist(), 't0': c['t'].tolist()}, jpeg)
            self.tag_inflight[slot] = now
        except (OSError, ValueError):
            pass

    def _ensure_worker(self, now):
        w = self.worker
        if w is not None and w.alive:
            if not w.ready:
                self.state, self.detail = 'starting', 'loading the pose model'
                return False
            return True
        if w is not None:                       # it died
            self.worker_error = (w.tail[-1] if w.tail else f'exit {w.proc.returncode}')
            log.warning('live pose worker stopped: %s', self.worker_error)
            self._stop_worker()
            self._next_start = now + RESTART_BACKOFF_S[min(self._restarts, len(RESTART_BACKOFF_S) - 1)]
            self._restarts += 1
        if now < self._next_start:
            self.state, self.detail = 'starting', f'restarting the pose worker ({self.worker_error})'
            return False
        model = self._model()
        if self.worker_factory is None:
            missing = [p for p in (self.python, self.script, self.models / f'pose_landmarker_{model}.task')
                       if not Path(p).exists()]
            if missing:
                self.state, self.detail = 'unavailable', f'{Path(missing[0]).name} is missing: run setup.sh'
                return False
            w = WorkerClient([self.python, '-B', self.script, '--models', self.models, '--model', model],
                             self.here, self._on_message)
        else:
            w = self.worker_factory(self._on_message)
        self.worker = w
        self.model_loaded, self._config_dirty = None, True
        try:
            w.start()
        except OSError as e:
            self.state, self.detail = 'unavailable', f'cannot start the pose worker: {e}'
            self.worker = None
            self._next_start = now + 30
            return False
        self.state, self.detail = 'starting', 'loading the pose model'
        return False

    def _adapt(self):
        if len(self._cpu) >= 2:
            (t0, c0), (t1, c1) = self._cpu[0], self._cpu[-1]
            if t1 - t0 > 0.5:
                self.cpu_pct = round(100 * (c1 - c0) / (t1 - t0))
        load = None
        try:
            load = os.getloadavg()[0] / (os.cpu_count() or 1)
        except OSError:
            pass
        if (self.cpu_pct is not None and self.cpu_pct > self.cpu_budget) or (load is not None and load > 0.85):
            ratio = self.cpu_budget / max(self.cpu_pct or self.cpu_budget, 1)
            self.fps_adapt = max(2.0, self.fps_adapt * min(0.85, ratio))
        elif self.cpu_pct is not None and self.cpu_pct < 0.6 * self.cpu_budget:
            self.fps_adapt = min(self._fps_cap(), self.fps_adapt * 1.15 + 0.2)

    def _refresh_calibration(self):
        names = slot_phone_names(self.cameras)
        found = find_calibration(self.sessions_dir, names, self._cj_cache)
        key = (found[0], found[2]) if found else None
        if key == self._calib_key:
            return
        self._calib_key = key
        try:
            self.mat_reg, self.mat_error = matreg.load(self.calibration_dir), None
        except (ValueError, KeyError, OSError) as e:
            self.mat_reg, self.mat_error = None, f'calibration/mat.json not used: {e}'
        lengths = take_bone_lengths(self.sessions_dir / found[0]) if found else {}
        with self.lock:
            self.calib = Calibration(found[0], found[1], found[2], self.mat_reg) if found else None
            self.bone_lengths = lengths
            self._edges, self.body_scale = body_edges(lengths)
            self._filter = self._make_filter()
            self._last_raw, self._hip, self.depth_ratio = {}, None, {}
        if found:
            log.info('live 3D: %s', self.calib.label())

    # -- worker replies (reader thread)
    def _on_message(self, msg):
        op = msg.get('op')
        now = time.monotonic()
        if 'cpu_s' in msg:
            self._cpu.append((now, float(msg['cpu_s'])))
        if op == 'pose':
            self._on_pose(msg, now)
        elif op in ('ready', 'config'):
            self.model_loaded = msg.get('model') or self.model_loaded
            if op == 'config':
                self.config_pending, self.worker_contrast = False, msg.get('contrast')
        elif op == 'tags':
            slot = msg.get('cam')
            self.tag_inflight.pop(slot, None)
            with self.lock:
                if self.calib is not None and slot in SLOTS:
                    self.calib.apply_tag_check(slot, msg)
        elif op == 'error':
            self.inflight.pop(msg.get('cam'), None)
            if str(msg.get('error', '')).startswith('config'):
                self.config_pending, self.model_note = False, msg['error']
        elif op == 'fatal':
            self.worker_error = msg.get('error')

    def _on_pose(self, msg, now):
        slot = msg.get('cam')
        if slot not in SLOTS:
            return
        self.inflight.pop(slot, None)
        t_ms = float(msg.get('t_ms') or now * 1000)
        self.latency_ms = round(now * 1000 - t_ms)
        size = (int(msg['w']), int(msg['h']))
        pts = None if msg.get('points') is None else np.asarray(msg['points'], float)
        world = None if msg.get('world') is None or pts is None else np.asarray(msg['world'], float)
        with self.lock:
            self.sizes[slot] = size
            self._frame_times[slot].append(now)
            self.frames[slot] = {'t_ms': t_ms, 'w': size[0], 'h': size[1],
                                 'points': None if pts is None else np.round(pts[:, :3], 2).tolist()}
            self.hist[slot].append((t_ms, pts, size, world))
            self._pair(slot, t_ms, pts, size, world)

    def _view(self, cal, slot, pts, size, world):
        c = cal.cams[slot]
        return {'K': cal.K(slot, size), 'R': c['R'], 't': c['t'], 'pts': pts, 'world': world, 'size': size}

    def _pair(self, slot, t_ms, pts, size, world):
        """This frame with the other camera's frame nearest in receive time (within half a live frame, and at least
        one preview frame: the phones' previews aren't synchronised; if the other camera's frame sent with this one
        is still on its way, wait for it): both cameras' joints triangulated; then (single_view on) the joints only one camera sees, or the whole person from one
        camera when only one sees it; then gaps held up to max_gap_s; then the smoothing."""
        cal = self.calib
        if cal is None:
            return
        st = self.settings
        vmin = st['visibility_min']
        other = 'camB' if slot == 'camA' else 'camA'
        rate = min(self._target_fps(), self._rate(self._frame_times[slot]) or self._target_fps())
        tol = max(500.0 / rate, 1000.0 / PREVIEW_FPS)
        hit = nearest(self.hist[other], t_ms, tol)
        if other in self.inflight and other in self._inflight_t and \
                abs(self._inflight_t[other] - t_ms) < (abs(hit[0] - t_ms) if hit is not None else tol):
            return                              # the other camera's frame of this moment is on its way
        views = {}
        if pts is not None:
            views[slot] = self._view(cal, slot, pts, size, world)
        if hit is not None and hit[1] is not None:
            views[other] = self._view(cal, other, hit[1], hit[2], hit[3])
        if len(views) == 2:
            t_s = (t_ms + hit[0]) / 2000.0
        else:
            t_s = (hit[0] if other in views else t_ms) / 1000.0
        X = np.full((pk.N_LM, 3), np.nan)
        src = np.full(pk.N_LM, -1)
        conf = np.zeros(pk.N_LM)
        err = np.full(pk.N_LM, np.nan)
        if len(views) == 2:
            A, B = views['camA'], views['camB']
            X2, c2, e2 = triangulate_pair(A['K'], A['R'], A['t'], A['pts'], B['K'], B['R'], B['t'], B['pts'],
                                          self._gate_px(max(max(A['size']), max(B['size']))), vmin)
            ok = ~np.isnan(X2).any(axis=1)
            X[ok], src[ok], conf[ok], err[ok] = X2[ok], 2, c2[ok], e2[ok]
        if st['single_view'] and views:
            prev = {i: v for i, v in self._last_raw.items() if t_s - v[0] <= HOLD_PREV_S}
            if (src == 2).sum() < SINGLE_MIN_JOINTS:
                s = max(views, key=lambda k: int(good_joints(views[k]['pts'], vmin).sum()))
                v = views[s]
                if v['world'] is not None:
                    hip = self._hip[1] if self._hip is not None and t_s - self._hip[0] <= 2.0 else None
                    placed = place_from_one_view(v['K'], v['R'], v['t'], v['pts'], v['world'], vmin,
                                                 self.bone_lengths, hip, self.depth_ratio.get(s, 1.0))
                    if placed is not None:
                        Xw, hip_w = placed
                        m = np.isnan(X).any(axis=1) & ~np.isnan(Xw).any(axis=1)
                        X[m], src[m], conf[m] = Xw[m], 1, v['pts'][m, 2]
                        self._hip = (t_s, hip_w)
            complete_joints(X, src, conf, views, self._edges, vmin, prev)
        hips = [pk.IDX['left_hip'], pk.IDX['right_hip']]
        if (src == 2).sum() >= SINGLE_MIN_JOINTS and (src[hips] == 2).all():
            self._hip = (t_s, X[hips].mean(axis=0))
            if st['single_view']:
                for s, v in views.items():
                    r = depth_correction(v, self._hip[1], self.bone_lengths, vmin) if v['world'] is not None else None
                    if r is not None:
                        self.depth_ratio[s] = 0.9 * self.depth_ratio.get(s, 1.0) + 0.1 * min(1.4, max(0.7, r))
        ok = ~np.isnan(X).any(axis=1)
        for i in np.flatnonzero(ok):
            self._last_raw[int(i)] = (t_s, X[i].copy(), float(conf[i]))
        gap = st['max_gap_s']
        for i in np.flatnonzero(~ok):
            last = self._last_raw.get(int(i))
            if gap > 0 and last is not None and 0 <= t_s - last[0] <= gap:
                X[i], src[i], conf[i] = last[1], 0, last[2]
        Xs = self._filter(X, t_s) if self._filter is not None else X
        if views:
            self._pair_times.append(time.monotonic())
        self.pose3d = {'t_ms': t_s * 1000,
                       'points': [None if np.isnan(p).any() else np.round(p, 4).tolist() for p in Xs],
                       'conf': np.round(conf, 3).tolist(),
                       'src': [None if np.isnan(p).any() else int(v) for p, v in zip(Xs, src)],
                       'err_px': [None if np.isnan(e) else round(float(e), 1) for e in err]}

    # -- demo
    def _demo_tick(self, now):
        t = now - self._demo_t0
        if now - self._last_sent['camA'] < 1.0 / 12:
            return
        self._last_sent['camA'] = now
        cal, size = self.calib, self._demo_size
        X = demo_skeleton(t)
        t_ms = now * 1000
        with self.lock:
            for slot in SLOTS:
                c = cal.cams[slot]
                uv, z = pk.project(cal.K(slot, size), c['R'], c['t'], X)
                vis = np.where(z > 0, 0.95, 0.0)
                self.sizes[slot] = size
                self._frame_times[slot].append(now)
                self.frames[slot] = {'t_ms': t_ms, 'w': size[0], 'h': size[1],
                                     'points': np.round(np.column_stack([uv, vis]), 2).tolist()}
            self._pair_times.append(now)
            self.pose3d = {'t_ms': t_ms, 'points': np.round(X, 4).tolist(), 'conf': [0.95] * pk.N_LM,
                           'src': [2] * pk.N_LM, 'err_px': [0.0] * pk.N_LM}
        self.state, self.detail = 'running', 'simulated (--demo)'
        self.cpu_pct, self.latency_ms = 0, 0
