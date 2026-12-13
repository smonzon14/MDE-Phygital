"""Geometry and helpers for the 3D skeleton pipeline (pose_worker.py, calibrate_camera.py, load_take.py).

Only numpy is imported at module load, so the pure parts (rotations, intrinsics, the tag bundle adjustment,
triangulation, smoothing, time mapping, CSV layout) are usable and testable in the recorder's environment.
cv2, mediapipe and pupil_apriltags are imported inside the functions that need them (.venv-pose).

Conventions
- Image coordinates are pixels of the UPRIGHT frame. Blackmagic Camera clips from a phone filming portrait are
  coded upright (e.g. 1214x2160) but carry a display matrix saying -90 deg; applying it (as OpenCV does by
  default) turns them sideways, so the coded orientation is used (see upright_rotation()).
- Camera poses are world->camera: x_cam = R @ x_world + t. Camera centre = -R.T @ t.
- Tag frame (OpenCV aruco convention): origin at the tag centre, x towards the tag's right edge, y towards its
  top edge, z out of the printed face. Corners are ordered top-left, top-right, bottom-right, bottom-left.
- The world frame is the frame of the lowest-id tag both cameras see; metres.
"""
from __future__ import annotations

import csv
import math
import re

import numpy as np

LANDMARKS = [
    'nose', 'left_eye_inner', 'left_eye', 'left_eye_outer', 'right_eye_inner', 'right_eye', 'right_eye_outer',
    'left_ear', 'right_ear', 'mouth_left', 'mouth_right', 'left_shoulder', 'right_shoulder', 'left_elbow',
    'right_elbow', 'left_wrist', 'right_wrist', 'left_pinky', 'right_pinky', 'left_index', 'right_index',
    'left_thumb', 'right_thumb', 'left_hip', 'right_hip', 'left_knee', 'right_knee', 'left_ankle', 'right_ankle',
    'left_heel', 'right_heel', 'left_foot_index', 'right_foot_index',
]
N_LM = len(LANDMARKS)
IDX = {n: i for i, n in enumerate(LANDMARKS)}

# Joint-to-joint lengths, and what an adult's usually are (m), for a plausibility check.
BONES = {
    'shoulder_width': ('left_shoulder', 'right_shoulder', (0.28, 0.46)),
    'hip_width': ('left_hip', 'right_hip', (0.18, 0.36)),
    'left_upper_arm': ('left_shoulder', 'left_elbow', (0.22, 0.38)),
    'right_upper_arm': ('right_shoulder', 'right_elbow', (0.22, 0.38)),
    'left_forearm': ('left_elbow', 'left_wrist', (0.19, 0.32)),
    'right_forearm': ('right_elbow', 'right_wrist', (0.19, 0.32)),
    'left_thigh': ('left_hip', 'left_knee', (0.32, 0.52)),
    'right_thigh': ('right_hip', 'right_knee', (0.32, 0.52)),
    'left_shin': ('left_knee', 'left_ankle', (0.30, 0.50)),
    'right_shin': ('right_knee', 'right_ankle', (0.30, 0.50)),
    'left_torso': ('left_shoulder', 'left_hip', (0.38, 0.62)),
    'right_torso': ('right_shoulder', 'right_hip', (0.38, 0.62)),
}

TAG_FAMILY = 'tag25h9'
TAG_SIZE_M = 0.100            # black square edge
TAG_IDS = (0, 1, 2, 3)
FULL_FRAME_DIAG_MM = 43.27    # 36 x 24 mm: what "35 mm equivalent" focal lengths refer to


# ---- small rotation helpers ------------------------------------------------------------------

def rodrigues(rvec):
    """Axis-angle (3,) -> rotation matrix (3,3)."""
    rvec = np.asarray(rvec, float).reshape(3)
    th = np.linalg.norm(rvec)
    if th < 1e-12:
        return np.eye(3)
    k = rvec / th
    kx = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(th) * kx + (1 - math.cos(th)) * kx @ kx


def rvec_from_R(R):
    """Rotation matrix -> axis-angle (3,)."""
    R = np.asarray(R, float)
    c = max(-1.0, min(1.0, (np.trace(R) - 1) / 2))
    th = math.acos(c)
    if th < 1e-9:
        return np.zeros(3)
    if th > math.pi - 1e-6:                       # 180 deg: axis from the symmetric part
        w, v = np.linalg.eigh((R + np.eye(3)) / 2)
        axis = v[:, np.argmax(w)]
        return axis * th
    v = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]]) / (2 * math.sin(th))
    return v * th


def rot_angle_deg(R):
    return math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(np.asarray(R, float)) - 1) / 2))))


def project_svd(M):
    """Nearest rotation matrix (det +1)."""
    U, _, Vt = np.linalg.svd(M)
    D = np.diag([1, 1, np.sign(np.linalg.det(U @ Vt))])
    return U @ D @ Vt


def kabsch(P, Q, weights=None):
    """R, t minimising sum w |R P + t - Q|^2 (P, Q: (n,3))."""
    P, Q = np.asarray(P, float), np.asarray(Q, float)
    w = np.ones(len(P)) if weights is None else np.asarray(weights, float)
    w = w / w.sum()
    pc, qc = (w[:, None] * P).sum(0), (w[:, None] * Q).sum(0)
    H = ((P - pc) * w[:, None]).T @ (Q - qc)
    R = project_svd(H.T)
    return R, qc - R @ pc


def camera_centre(R, t):
    return -np.asarray(R).T @ np.asarray(t).reshape(3)


# ---- orientation and pixel mapping -------------------------------------------------------------

def upright_rotation(coded_w, coded_h, display_rotation_deg, policy='coded'):
    """Clockwise degrees to rotate the CODED frame to get the upright picture.
    'coded' (default): Blackmagic Camera stores portrait clips upright but tags them with a -90 display matrix;
    honouring it makes them sideways, so 0. 'display': honour the display matrix. Or an explicit 0/90/180/270."""
    if policy == 'coded':
        return 0
    if policy == 'display':
        return int(round(-(display_rotation_deg or 0))) % 360
    return int(policy) % 360


def rotate_xy(xy, deg, w, h):
    """Pixel coordinates in a w x h image -> coordinates after rotating the image clockwise by deg."""
    xy = np.asarray(xy, float)
    x, y = xy[..., 0], xy[..., 1]
    deg %= 360
    if deg == 0:
        out = (x, y)
    elif deg == 90:
        out = (h - 1 - y, x)
    elif deg == 180:
        out = (w - 1 - x, h - 1 - y)
    elif deg == 270:
        out = (y, w - 1 - x)
    else:
        raise ValueError('rotation must be a multiple of 90')
    return np.stack(out, axis=-1)


def rotate_image(img, deg):
    """Rotate an image clockwise by a multiple of 90 degrees."""
    return np.ascontiguousarray(np.rot90(img, k=-(deg // 90) % 4))


# ---- intrinsics ------------------------------------------------------------------------------

def lens_mm_from_meta(meta):
    """35 mm-equivalent focal length from a clip's metadata ('iPhone 15 Pro Max 13mm' -> 13.0), else None."""
    for key in ('com.blackmagic-design.camera.lensType', 'com.apple.quicktime.camera.lens_model',
                'com.apple.quicktime.model'):
        m = re.search(r'(\d+(?:\.\d+)?)\s*mm\b', str((meta or {}).get(key, '')))
        if m:
            return float(m.group(1))
    return None


def nominal_intrinsics(width, height, lens_mm=None):
    """K for an iPhone video frame from its 35 mm-equivalent focal length (default 24 mm, the 1x camera).
    16:9 video uses the full width of the 4:3 sensor, whose diagonal is 1.25x that width; square pixels,
    principal point at the centre, no distortion (iOS corrects the lenses' distortion in video)."""
    lens = lens_mm or 24.0
    f = lens / FULL_FRAME_DIAG_MM * 1.25 * max(width, height)
    return np.array([[f, 0, (width - 1) / 2], [0, f, (height - 1) / 2], [0, 0, 1.0]])


def safe_name(device_name):
    """calibration/<safe_name>.json for a phone's dashboard name."""
    return re.sub(r'[^A-Za-z0-9._-]+', '_', str(device_name or 'camera')).strip('_') or 'camera'


# ---- projection, tags ------------------------------------------------------------------------

def tag_object_points(size=TAG_SIZE_M):
    s = size / 2
    return np.array([[-s, s, 0], [s, s, 0], [s, -s, 0], [-s, -s, 0]], float)


def project(K, R, t, X):
    """World points (n,3) -> pixels (n,2) and depths (n,)."""
    Xc = np.asarray(X, float) @ np.asarray(R).T + np.asarray(t).reshape(1, 3)
    z = Xc[:, 2]
    uv = Xc[:, :2] / z[:, None]
    return uv @ np.asarray(K)[:2, :2].T + np.asarray(K)[:2, 2], z


def aggregate_corners(frames, corners, min_frames=3, gate_px=None):
    """Robust static corners of one tag in one camera from per-frame detections.
    frames: (n,) frame indices; corners: (n,4,2). Rejects detections far from the median (occlusion, a wrong
    corner, a moving camera), then returns the median of the rest, plus early/late medians (first and last
    third of the kept frames) for the camera-moved check. None if too few frames."""
    frames, corners = np.asarray(frames), np.asarray(corners, float)
    if len(frames) < min_frames:
        return None
    side = np.median(np.linalg.norm(corners - np.roll(corners, 1, axis=1), axis=2))
    gate = gate_px if gate_px is not None else max(2.0, 0.08 * side)
    med = np.median(corners, axis=0)
    for _ in range(2):
        dev = np.linalg.norm(corners - med, axis=2).max(axis=1)
        keep = dev <= gate
        if keep.sum() < min_frames:
            return None
        med = np.median(corners[keep], axis=0)
    kf, kc = frames[keep], corners[keep]
    order = np.argsort(kf)
    kc = kc[order]
    third = max(1, len(kc) // 3)
    return {'corners': med, 'frames': int(keep.sum()), 'rejected': int((~keep).sum()), 'side_px': float(side),
            'jitter_px': float(np.median(np.linalg.norm(kc - med, axis=2))),
            'early': np.median(kc[:third], axis=0), 'late': np.median(kc[-third:], axis=0)}


# ---- bundle adjustment of the tag layout and the two cameras ----------------------------------

def _huber_w(r, delta):
    a = np.abs(r)
    return np.where(a <= delta, 1.0, delta / np.maximum(a, 1e-12))


class TagBundle:
    """Jointly solve the cameras' poses (world->cam), the tags' poses (tag->world; the reference tag is the
    world) and optionally one focal-length scale per camera, from static tag corners seen by >= 1 camera.
    obs: {cam: {tag_id: corners (4,2)}}; K: {cam: K}. A weak prior keeps the focal scales near 1."""

    def __init__(self, obs, K, ref, size=TAG_SIZE_M, refine_focal=True, focal_sigma=0.15, huber_px=2.0):
        self.obs, self.K0, self.ref, self.size = obs, {c: np.asarray(k, float) for c, k in K.items()}, ref, size
        self.cams = sorted(obs)
        self.tags = sorted({t for c in obs for t in obs[c]} - {ref})
        self.refine_focal, self.focal_sigma, self.huber = refine_focal, focal_sigma, huber_px
        self.obj = tag_object_points(size)

    def _unpack(self, p):
        i = 0
        cams, tags, scale = {}, {self.ref: (np.eye(3), np.zeros(3))}, {}
        for c in self.cams:
            cams[c] = (rodrigues(p[i:i + 3]), p[i + 3:i + 6])
            i += 6
        for t in self.tags:
            tags[t] = (rodrigues(p[i:i + 3]), p[i + 3:i + 6])
            i += 6
        for c in self.cams:
            scale[c] = math.exp(p[i]) if self.refine_focal else 1.0
            i += 1 if self.refine_focal else 0
        return cams, tags, scale

    def pack(self, cams, tags, scale=None):
        p = []
        for c in self.cams:
            p += list(rvec_from_R(cams[c][0])) + list(np.asarray(cams[c][1]).reshape(3))
        for t in self.tags:
            p += list(rvec_from_R(tags[t][0])) + list(np.asarray(tags[t][1]).reshape(3))
        if self.refine_focal:
            p += [math.log((scale or {}).get(c, 1.0)) for c in self.cams]
        return np.array(p, float)

    def K(self, c, scale):
        k = self.K0[c].copy()
        k[0, 0] *= scale[c]
        k[1, 1] *= scale[c]
        return k

    def residuals(self, p, per_obs=False):
        cams, tags, scale = self._unpack(p)
        res, items = [], []
        for c in self.cams:
            Rc, tc = cams[c]
            Kc = self.K(c, scale)
            for t, uv in self.obs[c].items():
                Rt, tt = tags[t]
                Xw = self.obj @ Rt.T + tt
                pr, z = project(Kc, Rc, tc, Xw)
                r = (pr - uv).ravel()
                if np.any(z <= 0):
                    r = r + 1e3           # behind the camera: a huge penalty, keeps LM in front
                res.append(r)
                items.append((c, t))
        out = np.concatenate(res)
        if self.refine_focal:
            out = np.concatenate([out, [math.log(scale[c]) / self.focal_sigma for c in self.cams]])
        return (out, items) if per_obs else out

    def solve(self, p0, iters=60):
        p = p0.copy()
        lam = 1e-3
        n_obs = sum(len(v) for v in self.obs.values()) * 8

        def cost(r):
            w = np.ones_like(r)
            w[:n_obs] = _huber_w(r[:n_obs], self.huber)
            return float((w * r * r).sum()), w

        r = self.residuals(p)
        c0, w = cost(r)
        for _ in range(iters):
            J = np.empty((len(r), len(p)))
            for j in range(len(p)):
                d = 1e-6 * max(1.0, abs(p[j]))
                q = p.copy()
                q[j] += d
                J[:, j] = (self.residuals(q) - r) / d
            A = J.T @ (w[:, None] * J)
            g = J.T @ (w * r)
            improved = False
            for _ in range(10):
                step = np.linalg.solve(A + lam * np.diag(np.diag(A) + 1e-9), -g)
                q = p + step
                rq = self.residuals(q)
                cq, wq = cost(rq)
                if cq < c0:
                    p, r, c0, w = q, rq, cq, wq
                    lam = max(lam / 3, 1e-9)
                    improved = True
                    break
                lam *= 4
            if not improved or np.linalg.norm(step) < 1e-10 * (1 + np.linalg.norm(p)):
                break
        return p, c0

    def report(self, p):
        cams, tags, scale = self._unpack(p)
        r, items = self.residuals(p, per_obs=True)
        per = {}
        for k, (c, t) in enumerate(items):
            e = r[k * 8:(k + 1) * 8].reshape(4, 2)
            per[(c, t)] = float(np.sqrt((e ** 2).sum(1).mean()))
        rms = {}
        for c in self.cams:
            ee = [r[k * 8:(k + 1) * 8] for k, (cc, _) in enumerate(items) if cc == c]
            rms[c] = float(np.sqrt(np.mean(np.concatenate(ee) ** 2))) if ee else None
        return {'cams': cams, 'tags': tags, 'scale': scale, 'per_obs_rms_px': per, 'rms_px': rms}


def ippe_candidates(corners, K, size=TAG_SIZE_M):
    """Both IPPE solutions of a square tag: [(R tag->cam, t, reprojection rms px)], best first (cv2)."""
    import cv2
    ok, rvecs, tvecs, errs = cv2.solvePnPGeneric(tag_object_points(size), np.asarray(corners, float).reshape(4, 1, 2),
                                                 np.asarray(K, float), None, flags=cv2.SOLVEPNP_IPPE_SQUARE)
    out = []
    for rv, tv, e in zip(rvecs, tvecs, np.asarray(errs).ravel()):
        out.append((rodrigues(np.asarray(rv).ravel()), np.asarray(tv).ravel(), float(e)))
    return sorted(out, key=lambda x: x[2])


def solve_tag_layout(obs, K, size=TAG_SIZE_M, refine_focal=True, candidates=ippe_candidates):
    """Relative camera poses and the tag layout from static tag corners in two cameras.
    obs: {'camA': {tag: corners}, 'camB': {...}}. Returns None when no tag is seen by both, else a dict:
    world_tag, cams {cam: (R, t)} world->cam, tags {tag: (R, t)} tag->world, scale {cam: focal scale},
    rms_px {cam}, per_obs_rms_px {(cam, tag)}, shared, init (which start won)."""
    cams = sorted(obs)
    if len(cams) != 2:
        return None
    a, b = cams
    shared = sorted(set(obs[a]) & set(obs[b]))
    if not shared:
        return None
    ref = shared[0]
    sols = {c: {t: candidates(obs[c][t], K[c], size) for t in obs[c]} for c in cams}
    inits = []

    def tags_from(cam_pose_for, choice):
        tags = {}
        for t in sorted({t for c in cams for t in obs[c]} - {ref}):
            best = None
            for c in cams:
                if t in sols[c]:
                    for k, (Rct, tct, e) in enumerate(sols[c][t][:2]):
                        if choice is not None and k != 0:
                            continue
                        if best is None or e < best[0]:
                            Rc, tc = cam_pose_for[c]
                            best = (e, Rc.T @ Rct, Rc.T @ (tct - tc))
            tags[t] = (best[1], best[2])
        return tags

    # starts 1-4: each camera's view of the reference tag, both IPPE solutions each
    for ia in range(min(2, len(sols[a][ref]))):
        for ib in range(min(2, len(sols[b][ref]))):
            cp = {a: sols[a][ref][ia][:2], b: sols[b][ref][ib][:2]}
            inits.append((f'ref tag views {ia}{ib}', cp, tags_from(cp, 0)))
    # start 5+: Kabsch on the shared tags' centres (positions are robust where single-tag rotations aren't)
    if len(shared) >= 3:
        Pa = np.array([sols[a][t][0][1] for t in shared])
        Pb = np.array([sols[b][t][0][1] for t in shared])
        R_ba, t_ba = kabsch(Pa, Pb)
        for ia in range(min(2, len(sols[a][ref]))):
            Ra, ta = sols[a][ref][ia][:2]
            cp = {a: (Ra, ta), b: (R_ba @ Ra, R_ba @ ta + t_ba)}
            inits.append((f'tag-centre Kabsch {ia}', cp, tags_from(cp, 0)))
    best = None
    for name, cp, tags in inits:
        tb = TagBundle(obs, K, ref, size, refine_focal=refine_focal)
        p, c = tb.solve(tb.pack(cp, tags))
        if best is None or c < best[0]:
            best = (c, name, tb, p)
    cost, name, tb, p = best
    rep = tb.report(p)
    rep.update(world_tag=ref, shared=shared, init=name, cost=cost)
    return rep


# ---- tags that move (someone sits on the mattress) --------------------------------------------------

def tag_states(times, corners, gate=None, min_n=3):
    """Group one tag's detections in one camera into rest positions ("states"): a tag on a mattress moves when
    someone sits or lies down, and may return when they get up. times: (n,) seconds; corners (n,4,2).
    Returns [{'corners' (median), 'times', 'n', 'spread_px', 'side_px'}], most detections first."""
    times, corners = np.asarray(times, float), np.asarray(corners, float)
    if len(times) == 0:
        return []
    side = float(np.median(np.linalg.norm(corners - np.roll(corners, 1, axis=1), axis=2)))
    gate = gate if gate is not None else max(3.0, 0.10 * side)
    order = np.argsort(times)
    clusters = []
    for k in order:
        c = corners[k]
        best, bd = None, None
        for cl in clusters:
            d = np.linalg.norm(c - cl['med'], axis=1).max()
            if d <= gate and (bd is None or d < bd):
                best, bd = cl, d
        if best is None:
            clusters.append({'idx': [k], 'med': c.copy()})
        else:
            best['idx'].append(k)
            best['med'] = np.median(corners[best['idx']], axis=0)
    merged = True
    while merged:                                   # clusters that drifted together are one position
        merged = False
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                if np.linalg.norm(clusters[i]['med'] - clusters[j]['med'], axis=1).max() <= gate:
                    clusters[i]['idx'] += clusters[j]['idx']
                    clusters[i]['med'] = np.median(corners[clusters[i]['idx']], axis=0)
                    del clusters[j]
                    merged = True
                    break
            if merged:
                break
    total = len(times)
    out = []
    for cl in clusters:
        idx = np.array(cl['idx'])
        if len(idx) < max(min_n, 0.1 * total):
            continue
        med = np.median(corners[idx], axis=0)
        out.append({'corners': med, 'times': times[idx], 'n': int(len(idx)), 'side_px': side,
                    'spread_px': float(np.median(np.linalg.norm(corners[idx] - med, axis=2)))})
    return sorted(out, key=lambda s: -s['n'])


def _overlap(ta, tb, tol=0.6):
    """How many of ta's times have a time in tb within tol seconds."""
    if not len(ta) or not len(tb):
        return 0
    tb = np.sort(tb)
    j = np.clip(np.searchsorted(tb, ta), 1, len(tb) - 1)
    near = np.minimum(np.abs(tb[j] - ta), np.abs(tb[j - 1] - ta))
    return int((near <= tol).sum())


def choose_tag_states(states):
    """states: {cam: {tag: [state, ...]}} -> ({cam: {tag: state}}, notes). For a tag both cameras see, the pair
    of states seen at the same time the most (the same physical position); otherwise the most seen state."""
    cams = sorted(states)
    chosen = {c: {} for c in cams}
    notes = []
    tags = sorted({t for c in cams for t in states[c]})
    for t in tags:
        have = [c for c in cams if states[c].get(t)]
        if len(have) == 2:
            a, b = have
            best = max(((sa, sb) for sa in states[a][t] for sb in states[b][t]),
                       key=lambda p: (_overlap(p[0]['times'], p[1]['times']), p[0]['n'] + p[1]['n']))
            if _overlap(best[0]['times'], best[1]['times']) == 0:
                best = (states[a][t][0], states[b][t][0])
                notes.append(f'tag {t}: no time when both cameras saw it at rest in the same place')
            chosen[a][t], chosen[b][t] = best
        else:
            chosen[have[0]][t] = states[have[0]][t][0]
        for c in have:
            if len(states[c][t]) > 1 and states[c][t][1]['n'] >= max(3, 0.15 * sum(s['n'] for s in states[c][t])):
                notes.append(f'tag {t} moved during the take ({c} saw it in {len(states[c][t])} places): '
                             'tags on the mattress move when someone sits or lies on it')
    return chosen, sorted(set(notes))


def camera_moved(states_cam, min_px=4.0):
    """A camera moved if at least two tags each changed place by about the same image shift at about the same time.
    states_cam: {tag: [state, ...]}. Returns (moved, shift_px or None)."""
    shifts = []
    for t, st in states_cam.items():
        if len(st) > 1 and st[1]['n'] >= 3:
            a, b = (st[0], st[1]) if st[0]['times'].min() < st[1]['times'].min() else (st[1], st[0])
            shifts.append((b['corners'] - a['corners']).mean(axis=0))
    if len(shifts) < 2:
        return False, None
    sh = np.array(shifts)
    if np.linalg.norm(sh, axis=1).min() < min_px:
        return False, None
    spread = np.linalg.norm(sh - sh.mean(0), axis=1).max()
    if spread < 0.3 * np.linalg.norm(sh.mean(0)):
        return True, float(np.linalg.norm(sh.mean(0)))
    return False, None


# ---- relative pose from point correspondences (body landmarks, tag corners) ---------------------------

def skew(v):
    return np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])


def sampson_px(F, u1, u2):
    """Signed Sampson distances (px) of correspondences u1 (n,2) in camera 1, u2 (n,2) in camera 2."""
    x1 = np.hstack([u1, np.ones((len(u1), 1))])
    x2 = np.hstack([u2, np.ones((len(u2), 1))])
    Fx1 = x1 @ F.T
    Ftx2 = x2 @ F
    e = (x2 * Fx1).sum(1)
    den = Fx1[:, 0] ** 2 + Fx1[:, 1] ** 2 + Ftx2[:, 0] ** 2 + Ftx2[:, 1] ** 2
    return e / np.sqrt(np.maximum(den, 1e-12))


def fundamental(K1, K2, R, t):
    E = skew(np.asarray(t, float) / max(np.linalg.norm(t), 1e-12)) @ R
    return np.linalg.inv(K2).T @ E @ np.linalg.inv(K1)


def refine_relative_pose(u1, u2, K1, K2, R0, t0, w=None, scale_prior=(1.0, 1.0), prior_sigma=0.25, huber_px=3.0,
                         refine_focal=True, iters=50):
    """Refine camera 2's pose relative to camera 1 (x2 = R x1 + t, |t| = 1) and, optionally, both focal lengths
    (scales of K1, K2; a log-normal prior around scale_prior), by robust least squares on Sampson distances.
    Returns R, t, (s1, s2), robust rms px."""
    u1, u2 = np.asarray(u1, float), np.asarray(u2, float)
    w = np.ones(len(u1)) if w is None else np.asarray(w, float)
    sw = np.sqrt(w)

    def Ks(p):
        s1, s2 = (math.exp(p[6]), math.exp(p[7])) if refine_focal else (1.0, 1.0)
        k1, k2 = np.array(K1, float), np.array(K2, float)
        k1[0, 0] *= s1
        k1[1, 1] *= s1
        k2[0, 0] *= s2
        k2[1, 1] *= s2
        return k1, k2, (s1, s2)

    def res(p):
        R = rodrigues(p[:3]) @ R0
        t = p[3:6]
        k1, k2, (s1, s2) = Ks(p)
        r = sw * sampson_px(fundamental(k1, k2, R, t), u1, u2)
        extra = [10.0 * (np.linalg.norm(t) - 1.0)]
        if refine_focal:
            extra += [(p[6] - math.log(scale_prior[0])) / prior_sigma, (p[7] - math.log(scale_prior[1])) / prior_sigma]
        return np.concatenate([r, extra])

    p = np.zeros(8 if refine_focal else 6)
    p[3:6] = np.asarray(t0, float) / np.linalg.norm(t0)
    if refine_focal:
        p[6], p[7] = math.log(scale_prior[0]), math.log(scale_prior[1])
    n = len(u1)
    lam = 1e-3

    def cost(r):
        wt = np.ones_like(r)
        wt[:n] = _huber_w(r[:n], huber_px)
        return float((wt * r * r).sum()), wt

    r = res(p)
    c0, wt = cost(r)
    for _ in range(iters):
        J = np.empty((len(r), len(p)))
        for j in range(len(p)):
            d = 1e-6
            q = p.copy()
            q[j] += d
            J[:, j] = (res(q) - r) / d
        A = J.T @ (wt[:, None] * J)
        g = J.T @ (wt * r)
        done = False
        for _ in range(10):
            step = np.linalg.solve(A + lam * np.diag(np.diag(A) + 1e-12), -g)
            rq = res(p + step)
            cq, wq = cost(rq)
            if cq < c0:
                p, r, c0, wt = p + step, rq, cq, wq
                lam = max(lam / 3, 1e-12)
                done = True
                break
            lam *= 4
        if not done or np.linalg.norm(step) < 1e-12:
            break
    R = rodrigues(p[:3]) @ R0
    t = p[3:6] / np.linalg.norm(p[3:6])
    _, _, scales = Ks(p)
    rr = r[:n] / np.maximum(sw, 1e-12)
    return R, t, scales, float(np.sqrt(np.median(rr ** 2)))


def two_view_cost_terms(K1, K2, R, t, s1, s2, body, tags, huber_px=5.0, tag_weight=10.0, shape_weight=200.0):
    """Residuals of a camera pair with the 3D points eliminated (each correspondence triangulated):
    body reprojection (both views, px), tag-corner reprojection (x tag_weight), and the tags' scale-free shape
    (equal sides, square diagonals; x shape_weight). body: (u1 (n,2), u2 (n,2)); tags: {tag: (2,4,2)}."""
    k1, k2 = np.array(K1, float), np.array(K2, float)
    k1[:2, :2] *= s1
    k2[:2, :2] *= s2
    Ps = np.stack([projection_matrix(k1, np.eye(3), np.zeros(3)), projection_matrix(k2, R, t)])
    out = []
    u1, u2 = body
    if len(u1):
        X, _ = triangulate(Ps, np.stack([u1, u2]))
        for c, uv in ((0, u1), (1, u2)):
            ph = np.hstack([X, np.ones((len(X), 1))]) @ Ps[c].T
            z = ph[:, 2:3]
            r = np.where(z > 0, ph[:, :2] / np.where(np.abs(z) < 1e-9, 1e-9, z) - uv, 50.0)
            out.append(r.ravel())
    for uv in tags.values():
        uv = np.asarray(uv, float)
        X, _ = triangulate(Ps, uv)
        for c in range(2):
            ph = np.hstack([X, np.ones((4, 1))]) @ Ps[c].T
            z = ph[:, 2:3]
            r = np.where(z > 0, ph[:, :2] / np.where(np.abs(z) < 1e-9, 1e-9, z) - uv[c], 50.0)
            out.append(tag_weight * r.ravel())
        sides = np.array([np.linalg.norm(X[i] - X[(i + 1) % 4]) for i in range(4)])
        m = max(sides.mean(), 1e-9)
        diag = np.array([np.linalg.norm(X[0] - X[2]), np.linalg.norm(X[1] - X[3])])
        out.append(shape_weight * np.concatenate([sides / m - 1, diag / (math.sqrt(2) * m) - 1]))
    return np.concatenate(out) if out else np.zeros(0)


def refine_two_view(K1, K2, R0, t0, body, tags, scale0=(1.0, 1.0), prior_sigma=0.3, huber_px=5.0, iters=40,
                    refine_focal=True):
    """Bundle adjustment of camera 2 relative to camera 1 (|t| = 1) and both focal scales, with every point
    triangulated on the fly (see two_view_cost_terms). Returns R, t, (s1, s2), robust cost, median body px."""
    n_body = 4 * len(body[0])

    def res(p):
        R = rodrigues(p[:3]) @ R0
        s1, s2 = (math.exp(p[6]), math.exp(p[7])) if refine_focal else scale0
        r = two_view_cost_terms(K1, K2, R, p[3:6], s1, s2, body, tags, huber_px)
        extra = [10.0 * (np.linalg.norm(p[3:6]) - 1)]
        if refine_focal:
            extra += [(p[6] - math.log(scale0[0])) / prior_sigma, (p[7] - math.log(scale0[1])) / prior_sigma]
        return np.concatenate([r, extra])

    def cost(r):
        w = np.ones_like(r)
        w[:n_body] = _huber_w(r[:n_body], huber_px)
        return float((w * r * r).sum()), w

    p = np.zeros(8 if refine_focal else 6)
    p[3:6] = np.asarray(t0, float) / np.linalg.norm(t0)
    if refine_focal:
        p[6:8] = np.log(scale0)
    r = res(p)
    c0, w = cost(r)
    lam = 1e-3
    for _ in range(iters):
        J = np.empty((len(r), len(p)))
        for j in range(len(p)):
            q = p.copy()
            q[j] += 1e-6
            J[:, j] = (res(q) - r) / 1e-6
        A = J.T @ (w[:, None] * J)
        g = J.T @ (w * r)
        moved = False
        for _ in range(8):
            step = np.linalg.solve(A + lam * np.diag(np.diag(A) + 1e-12), -g)
            rq = res(p + step)
            cq, wq = cost(rq)
            if cq < c0:
                p, r, c0, w = p + step, rq, cq, wq
                lam = max(lam / 3, 1e-12)
                moved = True
                break
            lam *= 4
        if not moved or np.linalg.norm(step) < 1e-10:
            break
    R = rodrigues(p[:3]) @ R0
    t = p[3:6] / np.linalg.norm(p[3:6])
    sc = (math.exp(p[6]), math.exp(p[7])) if refine_focal else tuple(scale0)
    body_px = float(np.median(np.abs(r[:n_body]))) if n_body else None
    return R, t, sc, c0, body_px


def calibrate_two_view(obs, K, body, size=TAG_SIZE_M, starts=None):
    """The camera pair from static tag corners (obs {cam: {tag: (4,2)}}) and body correspondences
    (body = (u_camA (n,2), u_camB (n,2))): tag-only bundle adjustments from several focal-length starts (the
    tags alone can't pin the relative pose: each small tag is nearly a point), then a joint refinement with
    the body points; the start with the lowest final cost wins. Metric scale and the world frame (lowest shared
    tag) come from the triangulated tags. Returns None without a shared tag."""
    cams = sorted(obs)
    a, b = cams
    shared = sorted(set(obs[a]) & set(obs[b]))
    if not shared:
        return None
    tags = {t: np.stack([obs[a][t], obs[b][t]]) for t in shared}
    best = None
    for f_mult in (starts or (1.0, 1.85, 0.6, 1.3)):
        Ks = {c: np.array(K[c], float) for c in cams}
        for c in cams:
            Ks[c][:2, :2] *= f_mult
        try:
            sol = solve_tag_layout(obs, Ks, size)
        except Exception:
            continue
        if sol is None:
            continue
        Ra, ta = sol['cams'][a]
        Rb, tb = sol['cams'][b]
        R0 = Rb @ Ra.T
        t0 = tb - R0 @ ta
        sc0 = (f_mult * sol['scale'][a], f_mult * sol['scale'][b])
        R, t, sc, cost, body_px = refine_two_view(K[a], K[b], R0, t0, body, tags, scale0=sc0)
        if best is None or cost < best['cost']:
            best = {'R': R, 't': t, 'scale': {a: sc[0], b: sc[1]}, 'cost': cost, 'body_median_px': body_px,
                    'start_focal_mult': f_mult, 'tag_ba_rms_px': sol['rms_px']}
    if best is None:
        return None
    k1, k2 = np.array(K[a], float), np.array(K[b], float)
    k1[:2, :2] *= best['scale'][a]
    k2[:2, :2] *= best['scale'][b]
    Ps = np.stack([projection_matrix(k1, np.eye(3), np.zeros(3)), projection_matrix(k2, best['R'], best['t'])])
    scale, (R_ref_a, t_ref_a), per, tri = scale_and_world(Ps, tags, shared[0], size)
    # world -> camA: x_a = R_ref_a x_world + t_ref_a ; camB: x_b = R x_a + t*scale
    Ra_w, ta_w = R_ref_a, t_ref_a
    Rb_w, tb_w = best['R'] @ R_ref_a, best['R'] @ t_ref_a + best['t'] * scale
    best.update(cams={a: (Ra_w, ta_w), b: (Rb_w, tb_w)}, shared=shared, world_tag=shared[0], metres_per_unit=scale,
                tags_check=per, K={a: k1, b: k2},
                tags_world={t: kabsch(tag_object_points(size), (X - ta_w) @ Ra_w) for t, X in tri.items()})
    return best


def scale_and_world(Ps_unit, tag_corners, ref, size=TAG_SIZE_M):
    """Metric scale and the world frame from tags triangulated with a unit-baseline camera pair.
    Ps_unit: (2,3,4) with camera 1 = K1[I|0]; tag_corners: {tag: (2,4,2) pixel corners in both cameras}.
    Returns scale (m per unit), (R, t) tag ref -> camera-1 frame in metres, per-tag {side_m, reproj_px}."""
    sides, per = [], {}
    tri = {}
    for t, uv in tag_corners.items():
        X, err = triangulate(Ps_unit, np.asarray(uv, float))
        s = [np.linalg.norm(X[i] - X[(i + 1) % 4]) for i in range(4)]
        tri[t] = X
        sides += s
        per[t] = {'side_units': float(np.mean(s)), 'reproj_px': float(np.sqrt(np.mean(err ** 2)))}
    scale = size / float(np.median(sides))
    for t in per:
        per[t]['side_m'] = round(per[t]['side_units'] * scale, 4)
    R, tt = kabsch(tag_object_points(size), tri[ref] * scale)
    return scale, (R, tt), per, {t: X * scale for t, X in tri.items()}


# ---- triangulation and smoothing ----------------------------------------------------------------

def projection_matrix(K, R, t):
    return np.asarray(K) @ np.hstack([np.asarray(R), np.asarray(t).reshape(3, 1)])


def triangulate(Ps, xy, w=None):
    """Weighted linear (DLT) triangulation of n points seen by m cameras.
    Ps: (m,3,4); xy: (m,n,2) pixels; w: (m,n) weights (e.g. visibility). Returns X (n,3) and per-camera
    reprojection errors (m,n) in px."""
    Ps, xy = np.asarray(Ps, float), np.asarray(xy, float)
    m, n = xy.shape[:2]
    w = np.ones((m, n)) if w is None else np.asarray(w, float)
    A = np.empty((n, 2 * m, 4))
    for c in range(m):
        A[:, 2 * c] = w[c][:, None] * (xy[c, :, 0:1] * Ps[c, 2] - Ps[c, 0])
        A[:, 2 * c + 1] = w[c][:, None] * (xy[c, :, 1:2] * Ps[c, 2] - Ps[c, 1])
    _, _, Vt = np.linalg.svd(A)
    Xh = Vt[:, -1, :]
    X = Xh[:, :3] / Xh[:, 3:4]
    err = np.empty((m, n))
    depth_ok = np.ones(n, bool)
    for c in range(m):
        ph = np.hstack([X, np.ones((n, 1))]) @ Ps[c].T
        depth_ok &= ph[:, 2] > 0
        err[c] = np.linalg.norm(ph[:, :2] / ph[:, 2:3] - xy[c], axis=1)
    err[:, ~depth_ok] = np.inf
    return X, err


class OneEuro:
    """One-Euro filter (Casiez et al. 2012) over arrays; NaN input resets that element."""

    def __init__(self, min_cutoff=1.0, beta=0.3, d_cutoff=1.0):
        self.min_cutoff, self.beta, self.d_cutoff = min_cutoff, beta, d_cutoff
        self.x = self.dx = self.t = None

    @staticmethod
    def _alpha(cutoff, dt):
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, x, t):
        x = np.asarray(x, float)
        if self.x is None:
            self.x, self.dx, self.t = x.copy(), np.zeros_like(x), t
            return x.copy()
        dt = max(t - self.t, 1e-6)
        self.t = t
        fresh = np.isnan(self.x) & ~np.isnan(x)
        dx = (x - self.x) / dt
        ad = self._alpha(self.d_cutoff, dt)
        dx_hat = np.where(np.isnan(dx), 0.0, ad * dx + (1 - ad) * self.dx)
        cutoff = self.min_cutoff + self.beta * np.abs(dx_hat)
        a = 1.0 / (1.0 + (1.0 / (2 * math.pi * cutoff)) / dt)
        out = np.where(np.isnan(self.x) | np.isnan(x), x, a * x + (1 - a) * self.x)
        out[fresh] = x[fresh]
        self.x, self.dx = out, np.where(np.isnan(out), 0.0, dx_hat)
        return out.copy()


def smooth_track(t_s, X, **kw):
    """One-Euro over a (n, ...) track; NaN gaps restart the filter for those elements."""
    f = OneEuro(**kw)
    return np.stack([f(X[i], t_s[i]) for i in range(len(t_s))]) if len(t_s) else X


def interpolate_track(t_master, t, values, valid, max_gap_s):
    """Linear interpolation of per-frame values (m, L, k) at t_master; only between two valid neighbours that
    are at most max_gap_s apart. Returns (n, L, k) values and (n, L) validity."""
    t_master, t = np.asarray(t_master, float), np.asarray(t, float)
    values, valid = np.asarray(values, float), np.asarray(valid, bool)
    n, L, k = len(t_master), values.shape[1], values.shape[2]
    out = np.full((n, L, k), np.nan)
    ok = np.zeros((n, L), bool)
    j = np.searchsorted(t, t_master)
    for i in range(n):
        jj = j[i]
        if jj < len(t) and abs(t[jj] - t_master[i]) < 1e-9:
            m = valid[jj]
            out[i, m] = values[jj, m]
            ok[i, m] = True
            continue
        if jj == 0 or jj >= len(t) or t[jj] - t[jj - 1] > max_gap_s:
            continue
        a = (t_master[i] - t[jj - 1]) / (t[jj] - t[jj - 1])
        m = valid[jj - 1] & valid[jj]
        out[i, m] = (1 - a) * values[jj - 1, m] + a * values[jj, m]
        ok[i, m] = True
    return out, ok


def bone_lengths(X, ok):
    """Median length (m) of each bone over frames where both ends are present. X (n,33,3), ok (n,33)."""
    out = {}
    for name, (p, q, _) in BONES.items():
        i, j = IDX[p], IDX[q]
        m = ok[:, i] & ok[:, j]
        if m.sum():
            out[name] = round(float(np.median(np.linalg.norm(X[m, i] - X[m, j], axis=1))), 3)
    return out


def body_scale_ratio(lengths):
    """Median of (measured / typical adult) over the bones measured: ~1 for a correctly scaled adult."""
    r = [v / (sum(BONES[n][2]) / 2) for n, v in lengths.items() if v]
    return float(np.median(r)) if len(r) >= 3 else None


def bone_check(lengths):
    """Names of bones outside the usual adult range."""
    return [n for n, v in lengths.items() if not (BONES[n][2][0] <= v <= BONES[n][2][1])]


# ---- single-view completion, gap filling, quality numbers ----------------------------------------------

# Kinematic tree for completing a joint from its parent: (child, parent). Parents come before children.
TREE = [
    ('left_shoulder', 'left_hip'), ('right_shoulder', 'right_hip'), ('left_hip', 'right_hip'),
    ('right_hip', 'left_hip'), ('left_shoulder', 'right_shoulder'), ('right_shoulder', 'left_shoulder'),
    ('left_elbow', 'left_shoulder'), ('left_wrist', 'left_elbow'), ('left_pinky', 'left_wrist'),
    ('left_index', 'left_wrist'), ('left_thumb', 'left_wrist'),
    ('right_elbow', 'right_shoulder'), ('right_wrist', 'right_elbow'), ('right_pinky', 'right_wrist'),
    ('right_index', 'right_wrist'), ('right_thumb', 'right_wrist'),
    ('left_knee', 'left_hip'), ('left_ankle', 'left_knee'), ('left_heel', 'left_ankle'),
    ('left_foot_index', 'left_ankle'),
    ('right_knee', 'right_hip'), ('right_ankle', 'right_knee'), ('right_heel', 'right_ankle'),
    ('right_foot_index', 'right_ankle'),
    ('nose', 'left_shoulder'), ('nose', 'right_shoulder'),
    ('left_eye_inner', 'nose'), ('left_eye', 'nose'), ('left_eye_outer', 'nose'), ('right_eye_inner', 'nose'),
    ('right_eye', 'nose'), ('right_eye_outer', 'nose'), ('left_ear', 'nose'), ('right_ear', 'nose'),
    ('mouth_left', 'nose'), ('mouth_right', 'nose'),
]
TREE_IDX = [(IDX[c], IDX[p]) for c, p in TREE]
# typical adult distances (m) for tree links without a measured length (MediaPipe landmark positions)
TYPICAL_LINK_M = {
    ('left_hip', 'right_hip'): 0.26, ('left_shoulder', 'left_hip'): 0.50, ('left_shoulder', 'right_shoulder'): 0.36,
    ('left_elbow', 'left_shoulder'): 0.29, ('left_wrist', 'left_elbow'): 0.25, ('left_pinky', 'left_wrist'): 0.08,
    ('left_index', 'left_wrist'): 0.09, ('left_thumb', 'left_wrist'): 0.05, ('left_knee', 'left_hip'): 0.42,
    ('left_ankle', 'left_knee'): 0.41, ('left_heel', 'left_ankle'): 0.06, ('left_foot_index', 'left_ankle'): 0.17,
    ('nose', 'left_shoulder'): 0.26, ('left_eye_inner', 'nose'): 0.035, ('left_eye', 'nose'): 0.04,
    ('left_eye_outer', 'nose'): 0.06, ('left_ear', 'nose'): 0.11, ('mouth_left', 'nose'): 0.05,
}

GROUPS = {
    'head': [n for n in LANDMARKS[:11]],
    'torso': ['left_shoulder', 'right_shoulder', 'left_hip', 'right_hip'],
    'left_arm': ['left_elbow', 'left_wrist', 'left_pinky', 'left_index', 'left_thumb'],
    'right_arm': ['right_elbow', 'right_wrist', 'right_pinky', 'right_index', 'right_thumb'],
    'left_leg': ['left_knee', 'left_ankle', 'left_heel', 'left_foot_index'],
    'right_leg': ['right_knee', 'right_ankle', 'right_heel', 'right_foot_index'],
}

SRC_TWO, SRC_ONE, SRC_FILLED = 2, 1, 0


def _mirror(name):
    return name.replace('left', '\0').replace('right', 'left').replace('\0', 'right')


def typical_link(c, p):
    """Typical length of a tree link (either direction; the right side mirrors the left)."""
    for key in ((c, p), (p, c), (_mirror(c), _mirror(p)), (_mirror(p), _mirror(c))):
        if key in TYPICAL_LINK_M:
            return TYPICAL_LINK_M[key]
    return None


def link_lengths(X, ok, body_scale=None):
    """Median length of every tree link over frames where both ends are triangulated from two views; links with
    fewer than 5 such frames fall back to the typical adult length x body_scale (1 if unknown)."""
    out, src = {}, {}
    for c, p in TREE_IDX:
        m = ok[:, c] & ok[:, p]
        if m.sum() >= 5:
            out[(c, p)] = float(np.median(np.linalg.norm(X[m, c] - X[m, p], axis=1)))
            src[(c, p)] = 'measured'
        else:
            t = typical_link(LANDMARKS[c], LANDMARKS[p])
            if t is not None:
                out[(c, p)] = t * (body_scale or 1.0)
                src[(c, p)] = 'typical'
    return out, src


def pixel_ray(K, R, t, uv):
    """Camera centre (world) and unit ray direction (world) through pixel uv."""
    d_cam = np.linalg.solve(np.asarray(K, float), np.array([uv[0], uv[1], 1.0]))
    d = np.asarray(R).T @ d_cam
    return camera_centre(R, t), d / np.linalg.norm(d)


def ray_sphere(C, d, P, r):
    """Distances along the ray C + s d (|d| = 1) where it meets the sphere |X - P| = r: (s1, s2) with s1 <= s2,
    or (s, s) at the closest approach when it misses; and whether it hit."""
    m = C - P
    b = float(d @ m)
    c = float(m @ m) - r * r
    disc = b * b - c
    if disc < 0:
        s = -b
        return (s, s), False
    q = math.sqrt(disc)
    return (-b - q, -b + q), True


ANCHOR_S = 0.25          # continuity decides a joint's root only this soon after it was last seen by both cameras
CLEAR_COS = 0.3          # otherwise MediaPipe's direction decides when it tells the roots apart by this much


def _cos(v, w):
    return float(v @ w) / (float(np.linalg.norm(v)) * float(np.linalg.norm(w)) + 1e-12)


def choose_root(cands, P, prev=None, direction=None, anchored=True):
    """Pick between the two ray-sphere points. Right after the joint was seen by both cameras (`anchored`): the
    one nearest its previous position. Later on, continuity alone can lock onto the wrong root for good (measured
    on real takes: p90 error 62 cm after 3 s), so then MediaPipe's own 3D direction for the bone (`direction`,
    world axes) decides when it clearly prefers one root, and continuity only breaks ties. Returns (point, how)."""
    if len(cands) == 1 or np.allclose(cands[0], cands[1]):
        return cands[0], 'single'
    has_prev = prev is not None and np.all(np.isfinite(prev))
    has_dir = direction is not None and np.all(np.isfinite(direction)) and np.linalg.norm(direction) > 1e-9
    if has_prev and anchored:
        return cands[int(np.argmin([np.linalg.norm(c - prev) for c in cands]))], 'continuity'
    if has_dir:
        cs = [_cos(c - P, direction) for c in cands]
        if abs(cs[0] - cs[1]) >= CLEAR_COS or not has_prev:
            return cands[int(np.argmax(cs))], 'direction'
    if has_prev:
        return cands[int(np.argmin([np.linalg.norm(c - prev) for c in cands]))], 'continuity'
    # no history, no direction: both roots are equally far from the parent; take the one nearer the camera
    return cands[0], 'nearer_camera'


def complete_frame(X, src, conf, err, views, Ks, poses, lengths, prev=None, world=None, vis_min=0.5,
                   anchored=None):
    """Single-view completion of one frame, in place. X (33,3) world, src/conf/err (33,): from the two-view step
    (NaN / -1 where missing). views: {cam: (xy (33,2), vis (33,), pres (33,))} at this time. For every joint not in
    3D that one camera sees well and whose tree parent is in 3D, place it on that camera's ray at the link length
    from the parent (ray-sphere). prev: the joints a frame ago; anchored (33,) bool: which of them were seen by
    both cameras within ANCHOR_S (None: all); world: {cam: MediaPipe world landmarks (33,3), camera axes} for
    the direction (choose_root). Returns the number of joints added."""
    added, changed = 0, True
    while changed:
        changed = False
        for c, p in TREE_IDX:
            if np.isfinite(X[c, 0]) or not np.isfinite(X[p, 0]) or (c, p) not in lengths:
                continue
            seen = [cam for cam, (xy, vis, pres) in views.items()
                    if np.isfinite(xy[c, 0]) and vis[c] >= vis_min and pres[c] >= vis_min]
            if len(seen) != 1:
                continue
            cam = seen[0]
            xy, vis, _ = views[cam]
            R, t = poses[cam]
            C, d = pixel_ray(Ks[cam], R, t, xy[c])
            (s1, s2), hit = ray_sphere(C, d, X[p], lengths[(c, p)])
            cands = [C + s * d for s in (s1, s2) if s > 0.05]
            if not cands:
                continue
            direction = None
            if world is not None and cam in world and np.all(np.isfinite(world[cam][[c, p]])):
                direction = np.asarray(R).T @ (world[cam][c] - world[cam][p])   # camera axes -> world
            pick, _how = choose_root(cands, X[p], None if prev is None else prev[c], direction,
                                     True if anchored is None else bool(anchored[c]))
            X[c] = pick
            src[c] = SRC_ONE
            conf[c] = round(float(vis[c]) * (0.6 if hit else 0.35), 3)
            err[c] = 0.0
            added += 1
            changed = True
    return added


def hip_pair(C, dl, dr, width, hint, prev=None, direction=None):
    """Left and right hip on their camera rays (C + s d, unit d), `width` apart, with their midpoint as near as
    possible to `hint`. The two mirror solutions (which hip is nearer the camera) are told apart by the previous
    frame's hips (`prev`: (2,3)), else by `direction` (expected left - right hip vector), else by the closer fit.
    Returns (left, right) or None."""
    c = float(dl @ dr)
    smax = width / math.sqrt(max(1e-12, 1.0 - c * c))         # beyond this the rays are more than width apart

    def pair(sl, sign):
        disc = sl * sl * (c * c - 1.0) + width * width
        if disc < 0:
            return None
        sr = sl * c + sign * math.sqrt(disc)
        return (C + sl * dl, C + sr * dr) if sr > 0.05 else None

    def cost(sl, sign):
        pr = pair(sl, sign)
        return np.inf if pr is None else float(np.sum(((pr[0] + pr[1]) / 2 - hint) ** 2))

    mid = dl + dr
    s0 = float(mid @ (np.asarray(hint, float) - C)) / float(np.linalg.norm(mid))
    best = []
    for sign in (-1.0, 1.0):
        lo, hi = max(0.05, s0 - 1.5), min(smax, s0 + 1.5)
        if hi <= lo:
            continue
        g = (math.sqrt(5) - 1) / 2                             # golden-section search on the ray depth
        x1, x2 = hi - g * (hi - lo), lo + g * (hi - lo)
        f1, f2 = cost(x1, sign), cost(x2, sign)
        for _ in range(48):
            if f1 <= f2:
                hi, x2, f2 = x2, x1, f1
                x1 = hi - g * (hi - lo)
                f1 = cost(x1, sign)
            else:
                lo, x1, f1 = x1, x2, f2
                x2 = lo + g * (hi - lo)
                f2 = cost(x2, sign)
        sl = (lo + hi) / 2
        pr = pair(sl, sign)
        if pr is not None:
            best.append((cost(sl, sign), pr))
    if not best:
        return None
    if len(best) == 1:
        return best[0][1]
    if prev is not None and np.all(np.isfinite(prev)):
        return min(best, key=lambda b: np.linalg.norm(b[1][0] - prev[0]) + np.linalg.norm(b[1][1] - prev[1]))[1]
    if direction is not None and np.all(np.isfinite(direction)):
        return max(best, key=lambda b: float((b[1][0] - b[1][1]) @ direction))[1]
    return min(best, key=lambda b: b[0])[1]


def place_one_view(xy, vis, pres, world_lm, K, R, t, lengths, root_hint, prev=None, vis_min=0.5, anchored=None):
    """Whole person from one camera. Both hips on their camera rays, the take's hip width apart, with their
    midpoint nearest `root_hint` (where the mid-hip is expected from the two-view frames around this one); then
    the rest of the tree by ray-sphere at the take's link lengths (complete_frame). Root choices: nearest the
    previous frame's joint (`prev`, `anchored` as in complete_frame), else MediaPipe's world landmarks (camera
    axes) turned into the world frame.
    Every placed joint projects exactly onto its 2D landmark. Returns (X (33,3) NaN where not placed, conf (33,))
    or None."""
    lh, rh = IDX['left_hip'], IDX['right_hip']
    ok = (vis >= vis_min) & (pres >= vis_min) & np.all(np.isfinite(xy), axis=1)
    if not (ok[lh] and ok[rh]) or ok.sum() < 4 or root_hint is None or not np.all(np.isfinite(root_hint)):
        return None
    W = np.asarray(world_lm, float)
    C, dl = pixel_ray(K, R, t, xy[lh])
    _, dr = pixel_ray(K, R, t, xy[rh])
    width = lengths.get((lh, rh), lengths.get((rh, lh), TYPICAL_LINK_M[('left_hip', 'right_hip')]))
    direction = np.asarray(R).T @ (W[lh] - W[rh]) if np.all(np.isfinite(W[[lh, rh]])) else None
    hips_anchored = anchored is None or bool(anchored[lh] and anchored[rh])
    pr = hip_pair(C, dl, dr, width, root_hint, None if prev is None or not hips_anchored else prev[[lh, rh]],
                  direction)
    if pr is None:
        return None
    X = np.full((N_LM, 3), np.nan)
    conf = np.full(N_LM, np.nan)
    X[lh], X[rh] = pr
    conf[[lh, rh]] = 0.6 * vis[[lh, rh]]
    src, err = np.full(N_LM, -1), np.full(N_LM, np.nan)
    src[[lh, rh]] = SRC_ONE
    complete_frame(X, src, conf, err, {'cam': (xy, vis, pres)}, {'cam': K}, {'cam': (R, t)}, lengths, prev,
                   {'cam': W}, vis_min, anchored)
    return X, conf


def root_hints(t_s, anchors, max_one_side_s, max_bridge_s):
    """Expected mid-hip position at every frame from the frames where it is known (anchors: (n,3), NaN where
    not): linear between the known frames on either side when they are at most max_bridge_s apart, else the
    nearer side's when within max_one_side_s. Returns (n,3) (NaN: no hint) and the distance in time (s) to the
    nearest known frame."""
    n = len(t_s)
    known = np.flatnonzero(np.all(np.isfinite(anchors), axis=1))
    hint = np.full((n, 3), np.nan)
    away = np.full(n, np.inf)
    if not len(known):
        return hint, away
    for i in range(n):
        k = np.searchsorted(known, i)
        before = known[k - 1] if k > 0 else None
        after = known[k] if k < len(known) else None
        if after == i:
            hint[i], away[i] = anchors[i], 0.0
            continue
        if before is not None and after is not None and t_s[after] - t_s[before] <= max_bridge_s:
            w = (t_s[i] - t_s[before]) / (t_s[after] - t_s[before])
            hint[i] = (1 - w) * anchors[before] + w * anchors[after]
            away[i] = min(t_s[i] - t_s[before], t_s[after] - t_s[i])
            continue
        best = min((j for j in (before, after) if j is not None), key=lambda j: abs(t_s[j] - t_s[i]))
        if abs(t_s[best] - t_s[i]) <= max_one_side_s:
            hint[i], away[i] = anchors[best], abs(t_s[best] - t_s[i])
    return hint, away


def fill_gaps(t_s, X, src, conf, max_gap_s):
    """Linear interpolation of each joint across gaps of at most max_gap_s with valid samples on both sides.
    X (n,33,3), src/conf (n,33); filled points get src 0 and a reduced confidence. In place; returns count."""
    if not max_gap_s or max_gap_s <= 0:
        return 0
    n = len(t_s)
    filled = 0
    for j in range(X.shape[1]):
        valid = np.isfinite(X[:, j, 0])
        idx = np.flatnonzero(valid)
        for a, b in zip(idx[:-1], idx[1:]):
            if b - a <= 1:
                continue
            gap = t_s[b] - t_s[a]
            if gap > max_gap_s:
                continue
            for k in range(a + 1, b):
                w = (t_s[k] - t_s[a]) / gap
                X[k, j] = (1 - w) * X[a, j] + w * X[b, j]
                src[k, j] = SRC_FILLED
                conf[k, j] = round(0.5 * min(conf[a, j], conf[b, j]) * (1 - 0.5 * gap / max_gap_s), 3)
                filled += 1
    return filled


def coverage(src, person_mask):
    """Per joint and per group: % of person frames with a 3D point, split by source."""
    denom = max(1, int(person_mask.sum()))
    sp = src[person_mask]

    def pct(mask):
        return round(100.0 * mask.sum() / denom, 1)

    joints = {}
    for j, name in enumerate(LANDMARKS):
        col = sp[:, j]
        joints[name] = {'total': pct(col >= 0), 'two_view': pct(col == SRC_TWO), 'one_view': pct(col == SRC_ONE),
                        'filled': pct(col == SRC_FILLED)}
    groups = {}
    for g, names in GROUPS.items():
        idx = [IDX[n] for n in names]
        col = sp[:, idx]
        groups[g] = {k: round(100.0 * v.sum() / (denom * len(idx)), 1) for k, v in
                     (('total', col >= 0), ('two_view', col == SRC_TWO), ('one_view', col == SRC_ONE),
                      ('filled', col == SRC_FILLED))}
    return {'person_frames': denom, 'joints': joints, 'groups': groups}


def bone_jitter(X, ok):
    """Per bone: median length (m) and coefficient of variation over frames with both ends."""
    out = {}
    for name, (p, q, _) in BONES.items():
        i, j = IDX[p], IDX[q]
        m = ok[:, i] & ok[:, j]
        if m.sum() >= 5:
            L = np.linalg.norm(X[m, i] - X[m, j], axis=1)
            out[name] = {'median_m': round(float(np.median(L)), 3), 'cv': round(float(np.std(L) / np.mean(L)), 3)}
    return out


def clahe(bgr, strength=2.0):
    """Contrast-limited histogram equalisation of the luminance (LAB L), 8x8 tiles; colours kept (cv2)."""
    import cv2
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    eq = cv2.createCLAHE(clipLimit=float(strength), tileGridSize=(8, 8))
    lab[:, :, 0] = eq.apply(lab[:, :, 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


# ---- time ----------------------------------------------------------------------------------------

def timecode_seconds(tc_frames, tc_rate):
    """A QuickTime tmcd sample (frames since midnight) -> seconds since midnight."""
    return tc_frames / tc_rate


def clip_start(slot, probe, anchor_unix_ns):
    """Unix time of the clip's first frame, and how it was found.
    Preferred: the phone's own recording start (take.json phone_start.unix_s, from its recording state), which
    has frame resolution. The clip's timecode track is used instead only when it is finer (non-zero frames)
    and agrees within a second; Blackmagic Camera writes it rounded to the whole second (frame 00)."""
    ps = (slot.get('phone_start') or {}).get('unix_s')
    tc = (probe or {}).get('timecode')
    tc_unix = None
    if tc and tc.get('frames') is not None and tc.get('rate') and ps:
        day = math.floor(ps - (ps % 86400))     # UTC midnight; the timecode is local time of day
        tz = (probe.get('utc_offset_s') or 0)
        tc_s = timecode_seconds(tc['frames'], tc['rate'])
        cand = day + tc_s - tz
        for d in (-86400, 0, 86400):
            if abs(cand + d - ps) < 43200:
                tc_unix = cand + d
    if ps:
        if tc_unix is not None and tc['frames'] % max(1, round(tc['rate'])) and abs(tc_unix - ps) < 1.0:
            return tc_unix, 'timecode track', tc_unix - ps
        return ps, 'phone_start (the phone\'s recording start, take.json)', (tc_unix - ps) if tc_unix else None
    if tc_unix is not None:
        return tc_unix, 'timecode track', None
    st = (slot.get('start') or {}).get('sent_t_ns')
    if st is not None:
        return (anchor_unix_ns + st) / 1e9, 'Mac start command time (no phone start time)', None
    return anchor_unix_ns / 1e9, 'take start (no phone start time)', None


def to_take_ns(start_unix, pts_s, anchor_unix_ns):
    """Take-clock ns of frames at pts_s (s from the clip start) of a clip starting at start_unix (s). The anchor's
    whole seconds are subtracted first, so float64 rounding (~0.2 us at today's Unix times) stays out."""
    anchor_unix_ns = int(anchor_unix_ns)
    whole = anchor_unix_ns // 1_000_000_000
    offset_s = (start_unix - whole) - (anchor_unix_ns - whole * 1_000_000_000) / 1e9
    return np.round((offset_s + np.asarray(pts_s, float)) * 1e9).astype(np.int64)


# ---- CSV layout -----------------------------------------------------------------------------------

POSE2D_HEAD = ['t_ns', 'frame', 'pts_s', 'detected'] + [f'{n}_{k}' for n in LANDMARKS for k in ('x', 'y', 'vis', 'pres')]
POSE3D_HEAD = ['t_ns', 'frame_camA', 'frame_camB'] + [f'{n}_{k}' for n in LANDMARKS
                                                       for k in ('x', 'y', 'z', 'err_px', 'src', 'conf')]


def _num(v):
    return '' if v is None or v == '' else float(v)


def read_pose2d(path):
    """pose2d_<cam>.csv -> dict of arrays: t_ns, frame, pts_s, detected, xy (n,33,2), visibility, presence."""
    with open(path, newline='') as f:
        rows = list(csv.reader(f))
    head, rows = rows[0], rows[1:]
    col = {h: i for i, h in enumerate(head)}
    n = len(rows)
    xy = np.full((n, N_LM, 2), np.nan)
    vis = np.full((n, N_LM), np.nan)
    pres = np.full((n, N_LM), np.nan)
    for r, row in enumerate(rows):
        if row[col['detected']] != '1':
            continue
        for i, name in enumerate(LANDMARKS):
            xy[r, i] = float(row[col[f'{name}_x']]), float(row[col[f'{name}_y']])
            vis[r, i] = float(row[col[f'{name}_vis']])
            pres[r, i] = float(row[col[f'{name}_pres']])
    return {'t_ns': np.array([int(r[col['t_ns']]) for r in rows], np.int64),
            'frame': np.array([int(r[col['frame']]) for r in rows]),
            'pts_s': np.array([float(r[col['pts_s']]) for r in rows]),
            'detected': np.array([r[col['detected']] == '1' for r in rows]),
            'xy': xy, 'visibility': vis, 'presence': pres, 'names': list(LANDMARKS)}


def read_pose3d(path):
    """pose3d.csv -> dict: t_ns, frame_camA, frame_camB, xyz (n,33,3) m, err_px (n,33); NaN where dropped."""
    with open(path, newline='') as f:
        rows = list(csv.reader(f))
    head, rows = rows[0], rows[1:]
    col = {h: i for i, h in enumerate(head)}
    n = len(rows)
    xyz = np.full((n, N_LM, 3), np.nan)
    err = np.full((n, N_LM), np.nan)
    has_src = f'{LANDMARKS[0]}_src' in col
    src = np.full((n, N_LM), -1, int) if has_src else None
    conf = np.full((n, N_LM), np.nan) if has_src else None
    for r, row in enumerate(rows):
        for i, name in enumerate(LANDMARKS):
            v = row[col[f'{name}_x']]
            if v != '':
                xyz[r, i] = float(v), float(row[col[f'{name}_y']]), float(row[col[f'{name}_z']])
                e = row[col[f'{name}_err_px']]
                err[r, i] = float(e) if e != '' else np.nan
                if has_src:
                    src[r, i] = int(row[col[f'{name}_src']])
                    conf[r, i] = float(row[col[f'{name}_conf']])

    def ints(name):
        return np.array([int(r[col[name]]) if r[col[name]] != '' else -1 for r in rows])
    return {'t_ns': np.array([int(r[col['t_ns']]) for r in rows], np.int64), 'frame_camA': ints('frame_camA'),
            'frame_camB': ints('frame_camB'), 'xyz': xyz, 'err_px': err, 'src': src, 'conf': conf,
            'names': list(LANDMARKS)}
