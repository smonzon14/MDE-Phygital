#!/usr/bin/env python3
"""3D skeleton for one take: 2D pose per camera (MediaPipe Pose Landmarker), the cameras' poses from the
AprilTags in the room, and a triangulated skeleton on the take clock. Runs in .venv-pose; the recorder
(processing.py) starts it after both clips of a take are copied, niced, and pauses it (SIGSTOP/SIGCONT) while
a take records.

    .venv-pose/bin/python -B pose_worker.py --take <take folder> [--model full|heavy] [--models models/]
                                            [--calibration calibration/] [--overlay] [--rotation coded]

Reads take.json (never writes it). Writes, each atomically (temp file + rename) and nothing else:
pose2d_camA.csv, pose2d_camB.csv, cameras.json, pose3d.csv, and with --overlay overlay_camA.mp4 /
overlay_camB.mp4. Progress on stdout as JSON lines (see the docstring of Reporter); logs on stderr.

Stages: pose2d_<slot> for each clip, then calibration (tags -> camera poses), then triangulation.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import posekit as pk  # noqa: E402

WORKER_VERSION = '1.0'
SLOTS = ('camA', 'camB')
TAG_EVERY_S = 0.25              # look for tags about 4 times a second of video
MIN_VIS = 0.5                   # a landmark is used for 3D when visibility and presence clear this in both views
MAX_REPROJ_FRAC = 0.02          # ... and it reprojects within 2% of the frame's long side (43 px at 2160)
MOVED_PX = 4.0                  # tag corners shifting more than this between start and end: the camera moved


def iso(ts=None):
    return datetime.fromtimestamp(time.time() if ts is None else ts).astimezone().isoformat(timespec='seconds')


def log(msg):
    print(msg, file=sys.stderr, flush=True)


class Reporter:
    """stdout JSON lines:
    {"event":"start","take_id","slots","stages","frames"}
    {"event":"progress","stage","pct","done","total","fps","eta_s","detail"}       (<= ~4/s per stage)
    {"event":"stage_done","stage","ok","skipped","detail","error","stats"}         (once per stage)
    {"event":"result","ok","pose","warnings","error"}                              (last)"""

    def __init__(self):
        self._last = {}

    def send(self, obj):
        sys.stdout.write(json.dumps(obj, separators=(',', ':')) + '\n')
        sys.stdout.flush()

    def progress(self, stage, done, total, t0, detail='', force=False):
        now = time.monotonic()
        if not force and now - self._last.get(stage, 0) < 0.25:
            return
        self._last[stage] = now
        el = max(now - t0, 1e-6)
        fps = done / el if done else 0.0
        eta = (total - done) / fps if fps and total else None
        self.send({'event': 'progress', 'stage': stage, 'pct': round(100 * done / total, 1) if total else None,
                   'done': done, 'total': total, 'fps': round(fps, 1), 'eta_s': None if eta is None else round(eta, 1),
                   'detail': detail})


def atomic_write_text(path, text):
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8', newline='') as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def write_csv(path, header, rows):
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(header)
    w.writerows(rows)
    atomic_write_text(path, buf.getvalue())


# ---- probe (PyAV, in a separate process: PyAV and cv2 each bundle FFmpeg; never load both) ------------

def probe_main(path):
    import av
    c = av.open(path)
    try:
        v = c.streams.video[0]
        meta = {k: str(val) for k, val in c.metadata.items()}
        pts = sorted(p.pts for p in c.demux(v) if p.pts is not None)
        tb = float(v.time_base)
        out = {'width': v.codec_context.width, 'height': v.codec_context.height,
               'fps': float(v.average_rate) if v.average_rate else None, 'frames': len(pts),
               'pts_s': [round((p - pts[0]) * tb, 6) for p in pts] if pts else [],
               'lens_mm': pk.lens_mm_from_meta(meta), 'lens': meta.get('com.blackmagic-design.camera.lensType'),
               'model': meta.get('com.apple.quicktime.model'), 'display_rotation_deg': None, 'timecode': None}
        c.seek(0)
        for fr in c.decode(v):
            out['display_rotation_deg'] = getattr(fr, 'rotation', None)
            break
        # the timecode track: one 4-byte big-endian frame count at the clip's start (QuickTime tmcd)
        data = [s for s in c.streams if s.type == 'data']
        if data:
            tc_meta = dict(data[0].metadata).get('timecode')
            c.seek(0)
            for p in c.demux(data[0]):
                b = bytes(p)
                if len(b) >= 4:
                    rate = round(float(v.average_rate)) if v.average_rate else 24
                    out['timecode'] = {'frames': int.from_bytes(b[:4], 'big'), 'rate': rate, 'text': tc_meta}
                break
        created = meta.get('com.apple.quicktime.creationdate')
        if created:
            try:
                out['utc_offset_s'] = datetime.fromisoformat(created.replace('Z', '+00:00')).utcoffset().total_seconds()
            except ValueError:
                pass
    finally:
        c.close()
    print(json.dumps(out))


def probe(path):
    r = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--probe', str(path)],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f'cannot read {Path(path).name}: {r.stderr.strip()[-300:]}')
    return json.loads(r.stdout.strip().splitlines()[-1])


# ---- per-camera pass: 2D pose + tag corners ------------------------------------------------------------

_TAG_FINDER = None


def tag_finder():
    """One detector for the whole process, never freed: pupil_apriltags' Detector.__del__ can segfault."""
    global _TAG_FINDER
    if _TAG_FINDER is None:
        _TAG_FINDER = TagFinder()
    return _TAG_FINDER


class TagFinder:
    def __init__(self):
        try:
            from pupil_apriltags import Detector
            self.det = Detector(families=pk.TAG_FAMILY, nthreads=2, quad_decimate=1.0, quad_sigma=0.0,
                                refine_edges=1, decode_sharpening=0.25)
            self.kind = 'pupil_apriltags'
        except ImportError:
            import cv2
            p = cv2.aruco.DetectorParameters()
            p.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
            p.adaptiveThreshWinSizeMax, p.polygonalApproxAccuracyRate, p.minMarkerPerimeterRate = 63, 0.06, 0.01
            self.det = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_25h9), p)
            self.kind = 'opencv aruco'

    def __call__(self, gray):
        """{tag id: corners (4,2) ordered top-left, top-right, bottom-right, bottom-left (tag's own frame)}."""
        out = {}
        if self.kind == 'pupil_apriltags':
            for d in self.det.detect(gray):
                if d.tag_id in pk.TAG_IDS and d.hamming <= 1 and d.decision_margin >= 15:
                    # pupil_apriltags returns top-right, top-left, bottom-left, bottom-right (checked against
                    # OpenCV-rendered markers, tests/posecv_cases.py); reorder to OpenCV's TL, TR, BR, BL.
                    c = np.asarray(d.corners, float)
                    out[int(d.tag_id)] = c[[1, 0, 3, 2]]
        else:
            corners, ids, _ = self.det.detectMarkers(gray)
            if ids is not None:
                for c, i in zip(corners, np.asarray(ids).ravel()):
                    if int(i) in pk.TAG_IDS:
                        out[int(i)] = np.asarray(c, float).reshape(4, 2)
        return out


def run_camera(slot, clip, info, args, rep, start_unix, anchor_ns, take_dir):
    import cv2
    import mediapipe as mp
    stage = f'pose2d_{slot}'
    t0 = time.monotonic()
    rot = pk.upright_rotation(info['width'], info['height'], info.get('display_rotation_deg'), args.rotation)
    cap = cv2.VideoCapture(str(clip))
    cap.set(cv2.CAP_PROP_ORIENTATION_AUTO, 0)            # the coded frame; we rotate (or not) ourselves
    if not cap.isOpened():
        raise RuntimeError(f'cannot open {clip.name}')
    model = Path(args.models) / f'pose_landmarker_{args.model}.task'
    vision = mp.tasks.vision
    opts = vision.PoseLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(model)), running_mode=vision.RunningMode.VIDEO,
        num_poses=1, min_pose_detection_confidence=0.5, min_pose_presence_confidence=0.5,
        min_tracking_confidence=0.5)
    lm = vision.PoseLandmarker.create_from_options(opts)
    tags = tag_finder()
    fps = info.get('fps') or cap.get(cv2.CAP_PROP_FPS) or 24.0
    pts = info.get('pts_s') or []
    total = info.get('frames') or int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    tag_every = max(1, int(round(fps * TAG_EVERY_S)))
    rows, tag_obs = [], {}
    xy_all, ok_all, okh_all, t_all = [], [], [], []
    writer = None
    n, last_ms, detected = 0, -1, 0
    w = h = None
    try:
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            if rot:
                bgr = pk.rotate_image(bgr, rot)
            h, w = bgr.shape[:2]
            p_s = pts[n] if n < len(pts) else n / fps
            ms = max(int(round(p_s * 1000)), last_ms + 1)        # MediaPipe needs strictly increasing times
            last_ms = ms
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            res = lm.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ms)
            t_ns = int(pk.to_take_ns(start_unix, p_s, anchor_ns))
            row = [t_ns, n, f'{p_s:.6f}']
            xy = np.full((pk.N_LM, 2), np.nan)
            okm = np.zeros(pk.N_LM, bool)
            okh = np.zeros(pk.N_LM, bool)
            if res.pose_landmarks:
                detected += 1
                row.append(1)
                for i, p in enumerate(res.pose_landmarks[0]):
                    x, y = p.x * w, p.y * h
                    vis, pres = float(p.visibility or 0), float(p.presence or 0)
                    row += [f'{x:.2f}', f'{y:.2f}', f'{vis:.3f}', f'{pres:.3f}']
                    xy[i] = x, y
                    okm[i] = vis >= MIN_VIS and pres >= MIN_VIS
                    okh[i] = vis >= 0.8 and pres >= 0.8
            else:
                row.append(0)
                row += [''] * (4 * pk.N_LM)
            rows.append(row)
            xy_all.append(xy)
            ok_all.append(okm)
            okh_all.append(okh)
            t_all.append(t_ns)
            if n % tag_every == 0:
                gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                for tid, c in tags(gray).items():
                    tag_obs.setdefault(tid, ([], []))
                    tag_obs[tid][0].append(n)
                    tag_obs[tid][1].append(c)
            if args.overlay:
                writer = draw_overlay(cv2, writer, take_dir / f'overlay_{slot}.tmp.mp4', bgr, xy, okm, fps)
            n += 1
            rep.progress(stage, n, total, t0, detail=f'{n} of {total} frames')
    finally:
        lm.close()
        cap.release()
        if writer is not None:
            writer.release()
    if not n:
        raise RuntimeError(f'no frames decoded from {clip.name}')
    write_csv(take_dir / f'pose2d_{slot}.csv', pk.POSE2D_HEAD, rows)
    files = [f'pose2d_{slot}.csv']
    if args.overlay and (take_dir / f'overlay_{slot}.tmp.mp4').exists():
        os.replace(take_dir / f'overlay_{slot}.tmp.mp4', take_dir / f'overlay_{slot}.mp4')
        files.append(f'overlay_{slot}.mp4')
    secs = time.monotonic() - t0
    stats = {'frames': n, 'detected_pct': round(100 * detected / n, 1), 'fps': round(n / secs, 1),
             'seconds': round(secs, 1), 'rotation_deg': rot, 'display_rotation_deg': info.get('display_rotation_deg'),
             'size': [w, h], 'tag_detector': tags.kind,
             'tags_seen': {str(k): len(v[0]) for k, v in sorted(tag_obs.items())}}
    track = {'t_ns': np.array(t_all, np.int64), 'xy': np.array(xy_all), 'ok': np.array(ok_all),
             'ok_hi': np.array(okh_all),
             'frame': np.arange(n), 'w': w, 'h': h, 'tag_obs': tag_obs, 'tag_samples': (n + tag_every - 1) // tag_every}
    return stats, files, track


EDGES = [(11, 12), (11, 13), (13, 15), (12, 14), (14, 16), (11, 23), (12, 24), (23, 24), (23, 25), (25, 27),
         (24, 26), (26, 28), (27, 31), (28, 32), (0, 11), (0, 12)]


def draw_overlay(cv2, writer, path, bgr, xy, ok, fps, scale=0.33):
    small = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    if writer is None:
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'mp4v'), fps, (small.shape[1], small.shape[0]))
    p = xy * scale
    for a, b in EDGES:
        if ok[a] and ok[b]:
            cv2.line(small, tuple(int(v) for v in p[a]), tuple(int(v) for v in p[b]), (0, 255, 0), 2)
    for i in range(pk.N_LM):
        if ok[i]:
            cv2.circle(small, tuple(int(v) for v in p[i]), 3, (0, 0, 255), -1)
    writer.write(small)
    return writer


# ---- calibration --------------------------------------------------------------------------------------------

def load_calibration(cal_dir, device_name, w, h):
    path = Path(cal_dir) / f'{pk.safe_name(device_name)}.json'
    if not path.is_file():
        return None, None
    try:
        c = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        return None, f'{path.name} unreadable: {e}'
    if (c.get('width'), c.get('height')) != (w, h):
        return None, f"{path.name} is for {c.get('width')}x{c.get('height')} frames, this clip is {w}x{h}: not used"
    K = np.array([[c['fx'], 0, c['cx']], [0, c['fy'], c['cy']], [0, 0, 1]], float)
    return (K, np.asarray(c.get('dist') or [0, 0, 0, 0, 0], float), path.name), None


def intrinsics_for(slot_info, info, track, args, warnings):
    w, h = track['w'], track['h']
    cal, problem = load_calibration(args.calibration, slot_info.get('device_name'), w, h)
    if problem:
        warnings.append(problem)
    if cal:
        K, dist, name = cal
        return K, dist, f'calibration file {name}'
    K = pk.nominal_intrinsics(w, h, info.get('lens_mm'))
    src = (f"nominal for a {info['lens_mm']:g} mm-equivalent lens (clip metadata: {info.get('lens')})"
           if info.get('lens_mm') else 'nominal for a 24 mm-equivalent lens (no lens in the clip metadata)')
    return K, np.zeros(5), src


def undistort_points(xy, K, dist):
    if not np.any(dist):
        return xy
    import cv2
    shp = xy.shape
    pts = cv2.undistortPoints(xy.reshape(-1, 1, 2).astype(np.float64), K, dist, P=K)
    return pts.reshape(shp)


def tag_size_m(args, manifest=None):
    """--tag-size-m, else the take's own take.json "tags": {"size_m"} (stamped at Record all, so reprocessing an
    old take keeps the tags it was filmed with), else calibration/tags.json {"size_m": ...}, else 0.100 (the
    black square's edge)."""
    if args.tag_size_m:
        return float(args.tag_size_m), '--tag-size-m'
    try:
        v = float(((manifest or {}).get('tags') or {})['size_m'])
        if 0.01 < v < 1.0:
            return v, 'take.json'
    except (KeyError, TypeError, ValueError):
        pass
    path = Path(args.calibration) / 'tags.json'
    try:
        v = float(json.loads(path.read_text())['size_m'])
        if 0.01 < v < 1.0:
            return v, f'{path.name}'
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return pk.TAG_SIZE_M, 'default (100 mm)'


def calibrate(slots, tracks, infos, slot_infos, args, rep, warnings, size):
    """Camera intrinsics and poses: tag corners at rest + body correspondences (posekit.calibrate_two_view)."""
    t0 = time.monotonic()
    rep.progress('calibration', 0, 3, t0, 'tag corners', force=True)
    K, dist, src, states, chosen_obs, cams_out = {}, {}, {}, {}, {}, {}
    for s in slots:
        K[s], dist[s], src[s] = intrinsics_for(slot_infos[s], infos[s], tracks[s], args, warnings)
        times = tracks[s]['t_ns'] / 1e9
        states[s] = {}
        for tid, (frames, corners) in sorted(tracks[s]['tag_obs'].items()):
            corners = undistort_points(np.array(corners), K[s], dist[s])
            st = pk.tag_states(times[np.array(frames)], corners)
            if st:
                states[s][tid] = st
    chosen, notes = pk.choose_tag_states(states) if len(slots) == 2 else (
        {slots[0]: {t: v[0] for t, v in states[slots[0]].items()}}, [])
    warnings.extend(notes)
    for s in slots:
        moved, shift = pk.camera_moved(states[s])
        if moved:
            warnings.append(f'{s} seems to have moved during the take (all its tags shifted about {shift:.0f} px at '
                            'once): the 3D after that moment is unreliable')
        chosen_obs[s] = {t: st['corners'] for t, st in chosen[s].items()}
        cams_out[s] = {
            'tags': {str(t): {'detections': sum(x['n'] for x in states[s][t]), 'positions_seen': len(states[s][t]),
                              'frames_sampled': tracks[s]['tag_samples'],
                              'side_px': round(chosen[s][t]['side_px'], 1),
                              'jitter_px': round(chosen[s][t]['spread_px'], 2),
                              'used_detections': chosen[s][t]['n'],
                              'corners_px': np.round(chosen[s][t]['corners'], 2).tolist()}
                     for t in chosen[s]},
            'moved': {'moved': bool(moved), 'shift_px': None if shift is None else round(shift, 1)},
        }
    rep.progress('calibration', 1, 3, t0, 'solving the camera pair', force=True)
    sol = None
    if len(slots) == 2:
        a, b = slots
        ta, tb = tracks[a]['t_ns'] / 1e9, tracks[b]['t_ns'] / 1e9
        okA = np.array(tracks[a]['ok_hi'])
        okB = np.array(tracks[b]['ok_hi'])
        xyb, okb = pk.interpolate_track(ta, tb, tracks[b]['xy'], okB, 1.5 / (infos[a]['fps'] or 24.0))
        m = okA & okb
        u1 = undistort_points(tracks[a]['xy'][m], K[a], dist[a])
        u2 = undistort_points(xyb[m], K[b], dist[b])
        if len(u1) > 2500:
            sel = np.random.default_rng(0).choice(len(u1), 2500, replace=False)
            u1, u2 = u1[sel], u2[sel]
        if len(u1) < 30:
            warnings.append(f'only {len(u1)} body points seen clearly by both cameras: the camera poses come from the '
                            'tags alone and may be off')
        sol = pk.calibrate_two_view(chosen_obs, K, (u1, u2), size=size)
        if sol is not None:
            sol['body_correspondences'] = int(len(u1))
    rep.progress('calibration', 2, 3, t0, 'checking', force=True)
    return K, dist, src, chosen_obs, cams_out, sol, time.monotonic() - t0



# ---- triangulation ----------------------------------------------------------------------------------------

def triangulate_take(tracks, Kf, poses, dist, fps_a, rep):
    import itertools  # noqa: F401
    t0 = time.monotonic()
    a, b = 'camA', 'camB'
    ta, tb = tracks[a]['t_ns'] / 1e9, tracks[b]['t_ns'] / 1e9
    xyb, okb = pk.interpolate_track(ta, tb, tracks[b]['xy'], tracks[b]['ok'], 1.5 / fps_a)
    xya, oka = tracks[a]['xy'], tracks[a]['ok']
    xya_u = undistort_points(np.nan_to_num(xya), Kf[a], dist[a])
    xyb_u = undistort_points(np.nan_to_num(xyb), Kf[b], dist[b])
    Ps = np.stack([pk.projection_matrix(Kf[a], *poses[a]), pk.projection_matrix(Kf[b], *poses[b])])
    n = len(ta)
    X = np.full((n, pk.N_LM, 3), np.nan)
    E = np.full((n, pk.N_LM), np.nan)
    long_side = max(tracks[a]['w'], tracks[a]['h'])
    gate = MAX_REPROJ_FRAC * long_side
    both = oka & okb
    for i in range(n):
        m = both[i]
        if m.any():
            Xi, err = pk.triangulate(Ps, np.stack([xya_u[i, m], xyb_u[i, m]]))
            e = err.max(axis=0)
            good = e <= gate
            idx = np.flatnonzero(m)
            X[i, idx[good]] = Xi[good]
            E[i, idx[good]] = e[good]
        if i % 50 == 0:
            rep.progress('triangulation', i, n, t0, 'triangulating')
    raw_ok = ~np.isnan(E)
    Xs = pk.smooth_track(ta, X, min_cutoff=2.0, beta=0.7)   # light: little lag on fast moves
    # frame of camB nearest to each camA frame (for reference in the CSV)
    jb = np.clip(np.searchsorted(tb, ta), 0, len(tb) - 1)
    jb_prev = np.clip(jb - 1, 0, len(tb) - 1)
    near = np.where(np.abs(tb[jb_prev] - ta) < np.abs(tb[jb] - ta), jb_prev, jb)
    near = np.where(np.abs(tb[near] - ta) <= 1.5 / fps_a, near, -1)
    rows = []
    for i in range(n):
        row = [int(tracks[a]['t_ns'][i]), i, int(near[i]) if near[i] >= 0 else '']
        for k in range(pk.N_LM):
            if raw_ok[i, k]:
                row += [f'{Xs[i, k, 0]:.4f}', f'{Xs[i, k, 1]:.4f}', f'{Xs[i, k, 2]:.4f}', f'{E[i, k]:.2f}']
            else:
                row += ['', '', '', '']
        rows.append(row)
    frames_with = int(raw_ok.any(axis=1).sum())
    lengths = pk.bone_lengths(Xs, raw_ok)
    stats = {'frames': n, 'frames_with_points': frames_with,
             'points_ok_pct': round(100 * raw_ok.sum() / max(1, both.sum()), 1) if both.sum() else 0.0,
             'points_ok_of_all_pct': round(100 * raw_ok.mean(), 1),
             'median_reproj_px': round(float(np.nanmedian(E)), 2) if raw_ok.any() else None,
             'reproj_gate_px': round(gate, 1), 'bone_lengths_m': lengths,
             'bones_outside_adult_range': pk.bone_check(lengths),
             'camB_time_offset_note': 'camB landmarks are interpolated to camA frame times (gaps over 1.5 frames '
                                      'skipped); residual timing uncertainty about +-1 frame',
             'seconds': round(time.monotonic() - t0, 1)}
    return rows, stats


# ---- main ------------------------------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--take', type=Path)
    ap.add_argument('--model', choices=('full', 'heavy'), default='full')
    ap.add_argument('--models', default=str(HERE / 'models'))
    ap.add_argument('--calibration', default=str(HERE / 'calibration'))
    ap.add_argument('--overlay', action='store_true', help='also write low-res overlay_<cam>.mp4 for checking')
    ap.add_argument('--rotation', default='coded',
                    help="upright frame: 'coded' (default; Blackmagic portrait clips are coded upright), "
                         "'display' (honour the clip's display matrix), or 0/90/180/270 clockwise")
    ap.add_argument('--tag-size-m', type=float, help="edge of the tags' black square in metres (default: "
                    'calibration/tags.json, else 0.100)')
    ap.add_argument('--probe', help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.probe:
        probe_main(args.probe)
        return 0
    if args.take is None:
        ap.error('--take is required')
    try:
        os.nice(10)
    except OSError:
        pass
    rep = Reporter()
    started, t_start = time.time(), time.monotonic()
    warnings, files, stages_stats = [], [], {}
    pose = {'status': 'failed', 'worker_version': WORKER_VERSION, 'model': f'pose_landmarker_{args.model}',
            'started_at': iso(started), 'files': files, 'stages': stages_stats, 'warnings': warnings}
    take = args.take.resolve()
    try:
        m = json.loads((take / 'take.json').read_text())
        import cv2
        import mediapipe as mp
        pose.update(mediapipe=getattr(mp, '__version__', None), opencv=cv2.__version__)
        anchor_ns = int(m['clock']['anchor_unix_ns'])
        slots, clips, slot_infos = [], {}, {}
        for s in SLOTS:
            c = (m.get('cameras') or {}).get(s) or {}
            if not c.get('enabled'):
                continue
            f = take / (c.get('file') or f"{m['take_id']}_{s}.mov")
            if not f.exists():
                warnings.append(f'{s}: {f.name} is not in the take folder')
                continue
            for extra in sorted(take.glob(f"{m['take_id']}_{s}_*.mov")):
                warnings.append(f'{s}: {extra.name} (a second clip) is not processed')
            slots.append(s)
            clips[s] = f
            slot_infos[s] = {'device_name': (c.get('device') or {}).get('name'), 'slot': c}
        if not slots:
            raise RuntimeError('no camera clip in the take folder')
        infos = {s: probe(clips[s]) for s in slots}
        stages = [f'pose2d_{s}' for s in slots] + ['calibration', 'triangulation']
        rep.send({'event': 'start', 'take_id': m['take_id'], 'slots': slots, 'stages': stages,
                  'frames': {s: infos[s]['frames'] for s in slots}})
    except Exception as e:
        log(f'pose_worker: {type(e).__name__}: {e}')
        rep.send({'event': 'result', 'ok': False, 'pose': pose, 'warnings': warnings,
                  'error': f'{type(e).__name__}: {e}'[:300]})
        return 1

    tracks, starts, align = {}, {}, {}
    for s in slots:
        st = f'pose2d_{s}'
        try:
            start_unix, source, tc_minus = pk.clip_start(slot_infos[s]['slot'], infos[s], anchor_ns)
            starts[s] = start_unix
            align[s] = {'clip_start_unix_s': round(start_unix, 4), 'source': source,
                        'timecode': (infos[s].get('timecode') or {}).get('text'),
                        'timecode_minus_phone_start_s': None if tc_minus is None else round(tc_minus, 3),
                        'frames': infos[s]['frames'], 'fps': infos[s]['fps']}
            stats, f, tracks[s] = run_camera(s, clips[s], infos[s], args, rep, start_unix, anchor_ns, take)
            files += f
            stages_stats[st] = stats
            rep.send({'event': 'stage_done', 'stage': st, 'ok': True, 'skipped': False,
                      'detail': f"person in {stats['detected_pct']}% of {stats['frames']} frames", 'error': None,
                      'stats': stats})
        except Exception as e:
            log(f'pose_worker: {st}: {type(e).__name__}: {e}')
            stages_stats[st] = {'error': f'{type(e).__name__}: {e}'[:300]}
            rep.send({'event': 'stage_done', 'stage': st, 'ok': False, 'skipped': False, 'detail': 'failed',
                      'error': f'{type(e).__name__}: {e}'[:300], 'stats': {}})
    if len(slots) == 2 and all(s in starts for s in slots):
        d = starts['camB'] - starts['camA']
        align['camB_minus_camA_start_s'] = round(d, 4)
    align['note'] = ('t_ns = clip start (unix, phone clock) + frame time - take anchor (Mac clock). The phones\' and '
                     "the Mac's clocks agree to roughly a frame; expect about +-1 frame (42 ms at 24 fps) between "
                     'cameras and against the mat')
    pose['time_alignment'] = align

    ok_slots = [s for s in slots if s in tracks]
    cal_ok = False
    poses, Kf, distf, sol = {}, {}, {}, None
    cameras_json = {'format': 'mde-cameras', 'version': 1, 'take_id': m['take_id'], 'created_at': iso(),
                    'worker_version': WORKER_VERSION,
                    'tag': {'family': pk.TAG_FAMILY, 'size_m': pk.TAG_SIZE_M, 'ids': list(pk.TAG_IDS)},
                    'world': None, 'cameras': {}, 'relative': None, 'tags_world': {}, 'warnings': warnings}
    size, size_src = tag_size_m(args, m)
    cameras_json['tag'].update(size_m=size, size_source=size_src)
    try:
        if len(ok_slots) < 2:
            raise LookupError('only one camera: no 3D')
        K, dist, src, obs, cams_out, sol, cal_s = calibrate(ok_slots, tracks, infos, slot_infos, args, rep, warnings,
                                                            size)
        for s in ok_slots:
            Kf[s], distf[s] = K[s], dist[s]
            cameras_json['cameras'][s] = {
                'device_name': slot_infos[s]['device_name'], 'file': clips[s].name,
                'width': tracks[s]['w'], 'height': tracks[s]['h'],
                'rotation_applied_deg': stages_stats[f'pose2d_{s}']['rotation_deg'],
                'display_rotation_deg': infos[s].get('display_rotation_deg'),
                'lens': infos[s].get('lens'), 'fps': infos[s]['fps'], 'frames': infos[s]['frames'],
                'intrinsics': {'fx': K[s][0, 0], 'fy': K[s][1, 1], 'cx': K[s][0, 2], 'cy': K[s][1, 2],
                               'dist': list(map(float, dist[s])), 'source': src[s]},
                'time': align.get(s), **cams_out[s]}
        if sol is None:
            raise LookupError("cameras don't see a common tag")
        for s in ok_slots:
            Kf[s] = sol['K'][s]
            R, t = sol['cams'][s]
            poses[s] = (R, t)
            ci = cameras_json['cameras'][s]
            if abs(sol['scale'][s] - 1) > 1e-4 and not src[s].startswith('calibration file'):
                ci['intrinsics'].update(fx=Kf[s][0, 0], fy=Kf[s][1, 1], focal_scale=round(sol['scale'][s], 4),
                                        nominal_fx=K[s][0, 0],
                                        source=f'estimated from the tags and the person (start: {src[s]})')
            ci['extrinsics'] = {'R_world_to_cam': np.round(R, 6).tolist(), 't_world_to_cam_m': np.round(t, 5).tolist(),
                                'position_m': np.round(pk.camera_centre(R, t), 4).tolist()}
        Ra, ta = poses['camA']
        Rb, tb = poses['camB']
        R_ab = Rb @ Ra.T
        t_ab = tb - R_ab @ ta
        baseline = float(np.linalg.norm(pk.camera_centre(Ra, ta) - pk.camera_centre(Rb, tb)))
        tag_rep = {str(t): {'side_m': v['side_m'], 'reproj_px': round(v['reproj_px'], 2)}
                   for t, v in sol['tags_check'].items()}
        body_px = None if sol['body_median_px'] is None else round(sol['body_median_px'], 2)
        cameras_json['relative'] = {'camA_to_camB': {'R': np.round(R_ab, 6).tolist(), 't_m': np.round(t_ab, 5).tolist(),
                                                     'baseline_m': round(baseline, 4),
                                                     'angle_deg': round(pk.rot_angle_deg(R_ab), 2)},
                                    'shared_tags': sol['shared'], 'tags_triangulated': tag_rep,
                                    'body_correspondences': sol.get('body_correspondences'),
                                    'body_median_reproj_px': body_px,
                                    'method': 'tags at rest + body landmarks, two-view bundle adjustment '
                                              '(points triangulated on the fly), focal lengths refined; metric scale '
                                              'and world frame from the triangulated tags'}
        cameras_json['tags_world'] = {str(t): {'R': np.round(Rt, 6).tolist(), 'centre_m': np.round(tt, 4).tolist()}
                                      for t, (Rt, tt) in sol['tags_world'].items()}
        cameras_json['world'] = {
            'tag_id': sol['world_tag'], 'units': 'm',
            'definition': f"origin at the centre of tag {sol['world_tag']}; x towards the tag's right edge, y towards "
                          'its top edge (as printed), z out of the printed face (up, for a tag lying face-up)'}
        cal_stats = {'tags': {s: sorted(int(t) for t in obs[s]) for s in ok_slots}, 'shared_tags': sol['shared'],
                     'world_tag': sol['world_tag'], 'tag_size_m': size,
                     'intrinsics': {s: cameras_json['cameras'][s]['intrinsics']['source'] for s in ok_slots},
                     'focal_px': {s: round(Kf[s][0, 0], 1) for s in ok_slots},
                     'reproj_err_px': {'tags': {t: v['reproj_px'] for t, v in tag_rep.items()}, 'body_median': body_px},
                     'tag_sides_m': {t: v['side_m'] for t, v in tag_rep.items()},
                     'baseline_m': round(baseline, 3), 'angle_deg': round(pk.rot_angle_deg(R_ab), 1),
                     'camera_moved': {s: cameras_json['cameras'][s]['moved'] for s in ok_slots},
                     'seconds': round(cal_s, 1)}
        if len(sol['shared']) < 2:
            warnings.append(f"only one tag ({sol['shared'][0]}) is seen by both cameras: scale and world frame rest "
                            'on one small tag; place at least two (better three) where both cameras see them')
        bad = [f"tag {t} {v['reproj_px']:.1f} px" for t, v in tag_rep.items() if v['reproj_px'] > 4.0]
        if bad:
            warnings.append(f"tags that don't fit the cameras well ({', '.join(bad)}): bent, not flat, or moved")
        stages_stats['calibration'] = cal_stats
        cal_ok = True
        rep.send({'event': 'stage_done', 'stage': 'calibration', 'ok': True, 'skipped': False,
                  'detail': f"tags {', '.join(map(str, sol['shared']))} seen by both; cameras {baseline:.2f} m apart; "
                            f"body fit {body_px} px",
                  'error': None, 'stats': cal_stats})
    except LookupError as e:
        msg = str(e)
        stages_stats['calibration'] = {'skipped': msg}
        if msg.startswith('cameras'):
            warnings.append(msg)
        rep.send({'event': 'stage_done', 'stage': 'calibration', 'ok': False, 'skipped': True, 'detail': msg,
                  'error': None, 'stats': {}})
    except Exception as e:
        log(f'pose_worker: calibration: {type(e).__name__}: {e}')
        stages_stats['calibration'] = {'error': f'{type(e).__name__}: {e}'[:300]}
        rep.send({'event': 'stage_done', 'stage': 'calibration', 'ok': False, 'skipped': False, 'detail': 'failed',
                  'error': f'{type(e).__name__}: {e}'[:300], 'stats': {}})
    if cameras_json['cameras']:
        try:
            atomic_write_text(take / 'cameras.json', json.dumps(cameras_json, indent=1, default=float) + '\n')
            files.append('cameras.json')
        except OSError as e:
            warnings.append(f'cameras.json not written: {e}')

    if cal_ok:
        try:
            rows, tri = triangulate_take(tracks, Kf, poses, distf, infos['camA']['fps'] or 24.0, rep)
            write_csv(take / 'pose3d.csv', pk.POSE3D_HEAD, rows)
            files.append('pose3d.csv')
            stages_stats['triangulation'] = tri
            ratio = pk.body_scale_ratio(tri['bone_lengths_m'])
            tri['body_scale_vs_typical_adult'] = None if ratio is None else round(ratio, 2)
            if ratio is not None and not 0.8 <= ratio <= 1.25:
                warnings.append(f"the person comes out about {ratio:.2f}x a typical adult's size: check the tags' "
                                f"printed black-square size (assumed {size * 1000:.0f} mm; this would fit about "
                                f"{size * 1000 / ratio:.0f} mm). Set it in calibration/tags.json or with --tag-size-m")
            elif tri['bones_outside_adult_range']:
                warnings.append('bone lengths outside the usual adult range: ' + ', '.join(
                    f"{b} {tri['bone_lengths_m'][b]:.2f} m" for b in tri['bones_outside_adult_range']))
            detail = (f"3D points in {tri['frames_with_points']} of {tri['frames']} frames, median reprojection "
                      f"{tri['median_reproj_px']} px" if tri['frames_with_points'] else 'no person seen by both cameras')
            rep.send({'event': 'stage_done', 'stage': 'triangulation', 'ok': True, 'skipped': False,
                      'detail': detail, 'error': None, 'stats': tri})
        except Exception as e:
            log(f'pose_worker: triangulation: {type(e).__name__}: {e}')
            stages_stats['triangulation'] = {'error': f'{type(e).__name__}: {e}'[:300]}
            rep.send({'event': 'stage_done', 'stage': 'triangulation', 'ok': False, 'skipped': False,
                      'detail': 'failed', 'error': f'{type(e).__name__}: {e}'[:300], 'stats': {}})
    else:
        why = stages_stats.get('calibration', {}).get('skipped') or 'no camera calibration'
        stages_stats['triangulation'] = {'skipped': why}
        rep.send({'event': 'stage_done', 'stage': 'triangulation', 'ok': False, 'skipped': True,
                  'detail': f'skipped: {why}', 'error': None, 'stats': {}})

    failed = [k for k, v in stages_stats.items() if 'error' in v]
    two_d = [s for s in slots if f'pose2d_{s}' in stages_stats and 'error' not in stages_stats[f'pose2d_{s}']]
    pose['status'] = 'done' if not failed and 'pose3d.csv' in files else 'partial' if two_d else 'failed'
    pose.update(finished_at=iso(), seconds=round(time.monotonic() - t_start, 1))
    ok = pose['status'] != 'failed'
    rep.send({'event': 'result', 'ok': ok, 'pose': pose, 'warnings': warnings,
              'error': None if ok else '; '.join(f"{k}: {stages_stats[k]['error']}" for k in failed)[:300] or 'failed'})
    return 0 if ok else 1


if __name__ == '__main__':
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # Leave without running native destructors (pupil_apriltags, MediaPipe): everything is written and closed,
    # and their teardown has been seen to crash, which would look like a failed run.
    os._exit(code or 0)
