"""Takes recorded by tools/cineremote_sync, loaded as mat frames + time-aligned 3D skeletons.

Pairing: a mat frame's rows are read one after another across its scan (~65 ms), so its single best time is the
middle of the scan: t_sample_ns + scan_ns / 2 (pressure_time.csv, see docs/session_format.md "Mat sample
times"). The skeleton (pose3d.csv, 24 fps, already on the take clock) is interpolated to that time.

Skipped frames: over Bluetooth the board sometimes drops a frame (its frame counter jumps). A model window must be
evenly spaced frames, so a skip ends the run of usable frames; data.bridge_frames = N fills skips of up to N frames
with stand-ins (copies of the frame before, TakeData.filled) so windows can span them (bridge_gaps).

Coordinates: with a mat registration (the take's own mat.json, else calibration/mat.json: where the mat's corners
are, relative to an AprilTag; see matreg.py and matfit.py) and data.frame "auto" or "mat", joints are in the MAT frame: origin at the outer corner by cell r1c1, x along the columns (towards
c64), y along the rows (towards r18), z up out of the mat, metres. That frame is the same in every take, which
is what lets a model map a pressure image to positions, and what the shift / mirror augmentations need.
Without it joints stay in the take's tag world frame ('world'); that frame moves whenever the world tag does,
so takes don't share it reliably, and geometric augmentation is off. data.frame = "tag:<id>" uses one AprilTag
as the origin instead: shared by every take in which that tag stayed put relative to the mat (and saw it).

Mat alignment (data.mat_align, on top of a tag frame): where the mat lay on the bed differs a little from take to
take (it slides under its cover), and each take's own mat.json (matfit) says where. Re-framing every take on its own
fitted mat ('mat' frame) also takes the fit's height and tilt, which come from how people stood and lay and are worse
than the tag's (they added 4-6 cm height offsets for some people in leave-one-out). So align_to_mat keeps ONE up axis
and height for every take (the training takes' average mat, mat_reference, saved with the model) and moves each take
only within the bed plane: by its fitted rotation in that plane, all of its fitted offset across the bed, and
`along` (default half) of its offset along the bed. On the 2026-11 takes about half of a fitted along-the-bed offset
is real (the tag-frame model's error follows it with slope -0.5) and half is the fit (the full-shift model's error
follows it with slope +0.5); across the bed the fit is right. Frame name: '<tag frame>+mat'.

Body measurements: <sessions>/subjects.json gives each subject's height and weight, keyed by the name typed on the
dashboard (case and surrounding spaces ignored): {"Sam": {"height_cm": 172, "weight_kg": 68}, ...}. It is
personal data, so it lives with the takes (sessions/ is not in git), not in this repository. Each take gets
TakeData.body = {"height_cm", "weight_kg"} (None where unknown); model.body feeds them to the model.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import sys

import numpy as np

TOOLS = Path(__file__).resolve().parents[2] / 'tools' / 'cineremote_sync'
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import load_take  # noqa: E402  (tools/cineremote_sync)
import matreg  # noqa: E402

from . import skeleton  # noqa: E402

DEFAULT_SESSIONS = TOOLS / 'sessions'
DEFAULT_CALIBRATION = TOOLS / 'calibration'
DEFAULT_CIRCUIT = {'row_drive_v': 3.3, 'pulldown_ohms': 4700.0, 'row_ohms': 270.0}
SRC_WEIGHT_DEFAULT = {'2': 1.0, '1': 0.5, '0': 0.25}     # pose3d src: two views, one view, interpolated


SUBJECTS_FILE = 'subjects.json'
BODY_KEYS = ('height_cm', 'weight_kg')


def load_subjects(root):
    """{casefolded name: {"height_cm": float|None, "weight_kg": float|None}} from <root>/subjects.json ({} if none).
    Keys starting with '_' are notes."""
    path = Path(root) / SUBJECTS_FILE
    if not path.is_file():
        return {}
    import json
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except ValueError as e:
        raise ValueError(f'{path}: not valid JSON ({e})') from None
    out = {}
    for name, entry in raw.items():
        if name.startswith('_') or not isinstance(entry, dict):
            continue
        body = {}
        for k in BODY_KEYS:
            v = entry.get(k)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
                raise ValueError(f'{path}: {name}.{k} must be a positive number or null, not {v!r}')
            body[k] = None if v is None else float(v)
        out[name.strip().casefold()] = body
    return out


def find_takes(roots, include=None, exclude=None):
    """Take folders directly inside each root (not sessions/backup), stopped cleanly, sorted by name."""
    out = []
    for root in roots:
        root = Path(root)
        if (root / 'take.json').is_file():
            candidates = [root]
        else:
            candidates = sorted(p for p in root.iterdir() if (p / 'take.json').is_file()) if root.is_dir() else []
        for p in candidates:
            if include and p.name not in include:
                continue
            if exclude and p.name in exclude:
                continue
            out.append(p)
    return out


@dataclass
class MatGeometry:
    """Where the sensing area is, in mat coordinates (see the module doc)."""
    rows: int
    cols: int
    width_m: float               # along the columns (x)
    height_m: float              # along the rows (y)
    R: np.ndarray = field(repr=False)        # outer frame -> mat rotation (3x3); rows = the mat's x, y, z axes
    origin: np.ndarray = field(repr=False)   # the r1c1 corner, in the outer frame

    @property
    def pitch_x(self):
        return self.width_m / self.cols

    @property
    def pitch_y(self):
        return self.height_m / self.rows

    def to_mat(self, xyz):
        return (np.asarray(xyz) - self.origin) @ self.R.T

    def from_mat(self, xyz):
        return np.asarray(xyz) @ self.R + self.origin

    @property
    def corners(self):
        """r1c1, r1cN, rRcN, rRc1 in the outer frame."""
        m = np.array([[0, 0, 0], [self.width_m, 0, 0], [self.width_m, self.height_m, 0], [0, self.height_m, 0]])
        return self.from_mat(m)


def geometry_from_corners(corners, rows, cols):
    """MatGeometry from the four corners (r1c1, r1cN, rRcN, rRc1) in some outer frame."""
    c = np.array(corners, dtype=np.float64)
    ex = c[1] - c[0]
    width = float(np.linalg.norm(ex))
    ex /= width
    ey = c[3] - c[0]
    ey -= ex * float(ex @ ey)
    height = float(np.linalg.norm(ey))
    ey /= height
    ez = np.cross(ex, ey)
    return MatGeometry(rows=int(rows), cols=int(cols), width_m=width, height_m=height,
                       R=np.stack([ex, ey, ez]), origin=c[0])


def mat_geometry(calibration_dir, cameras_json, take_folder=None):
    """MatGeometry in the take's world frame, or None without a registration (matreg.load: the take's own
    mat.json, else calibration/mat.json) or when the take didn't see its tag."""
    try:
        reg = matreg.load(calibration_dir, take_folder)
    except (OSError, ValueError):
        return None
    w = matreg.to_world(reg, cameras_json)
    if w is None:
        return None
    return geometry_from_corners(w['corners'], w['rows'], w['cols'])


def pose_at(t_pose, xyz, weight, times, max_gap_ns):
    """Joints at `times`, linearly between the two skeleton frames around each time. NaN where either frame
    lacks the joint, the frames are more than max_gap_ns apart, or the time is outside the clip.
    Returns (xyz (n, J, 3), weight (n, J)), weight 0 where xyz is NaN."""
    times = np.asarray(times, dtype=np.float64)
    k1 = np.clip(np.searchsorted(t_pose, times), 1, len(t_pose) - 1)
    k0 = k1 - 1
    t0, t1 = t_pose[k0].astype(np.float64), t_pose[k1].astype(np.float64)
    span = np.maximum(t1 - t0, 1.0)
    a = ((times - t0) / span)[:, None, None]
    out = xyz[k0] + a * (xyz[k1] - xyz[k0])
    w = np.minimum(weight[k0], weight[k1])
    bad = (times < t_pose[0]) | (times > t_pose[-1]) | (t1 - t0 > max_gap_ns)
    out[bad] = np.nan
    w = np.where(np.isfinite(out[..., 0]), w, 0.0).astype(np.float32)
    return out.astype(np.float32), w


@dataclass
class TakeData:
    take_id: str
    folder: Path
    subject: str
    link: str
    frames: np.ndarray               # (n, rows, cols) uint16 mV, as recorded
    t_mid_ns: np.ndarray             # (n,) middle of each frame's scan, take clock
    time_quality: np.ndarray         # (n,) str
    run_start: np.ndarray            # (n,) index of the first frame of the gap-free run holding frame i
    saturation_mv: float
    circuit: dict
    joints: list
    pose_t: np.ndarray               # (P,) skeleton frame times
    pose_xyz: np.ndarray             # (P, J, 3) metres, in `frame`; NaN where missing
    pose_w: np.ndarray               # (P, J) label weight (src); 0 where missing
    frame: str                       # 'mat', 'world' or 'tag:<id>'
    geometry: MatGeometry | None     # the mat in the take's world frame (None: no registration)
    max_gap_ns: int
    tags_world: dict = None          # AprilTag centres in the take's world frame (cameras.json)
    back: tuple = None               # (A, b): world = p @ A + b, from the training frame
    target_xyz: np.ndarray = None    # (n, J, 3) skeleton at t_mid_ns
    target_w: np.ndarray = None      # (n, J)
    body: dict = None                # {"height_cm", "weight_kg"} of the subject (subjects.json); None if unknown
    mat: MatGeometry | None = None   # the mat in the training frame (mirror / shift augmentations need it)
    filled: np.ndarray = None        # (n,) bool: a stand-in for a frame the board skipped (data.bridge_frames)

    @property
    def n(self):
        return len(self.frames)

    def to_world(self, xyz):
        """Points in the training frame -> this take's world frame (what playback draws in)."""
        A, b = self.back
        return np.asarray(xyz, dtype=np.float64) @ A + b

    def targets_at(self, times):
        return pose_at(self.pose_t, self.pose_xyz, self.pose_w, times, self.max_gap_ns)


def bridge_gaps(take, bridge=0):
    """The take's mat frames as (frames, t_mid_ns, time_quality, run_start, filled).

    Over Bluetooth the board sometimes skips a frame (its frame counter jumps). A window must be a run of evenly
    spaced frames, so a skip normally ends the run (run_start). With bridge > 0, a skip of up to `bridge` frames
    is filled instead: each missing frame becomes a stand-in, a copy of the frame before it (what the frame_drop
    augmentation trains on), timed evenly across the gap, and filled marks it. Longer skips still end the run.
    Without board stamps (schema 1), a skip is a step over 1.6x the usual frame period."""
    pressure = np.asarray(take.pressure)
    t_sample = np.asarray(take.t_sample_ns, dtype=np.int64)
    t_mid = (t_sample + np.asarray(take.scan_ns) // 2).astype(np.int64)
    n = len(t_sample)
    if n < 2:
        return pressure, t_mid, take.time_quality, np.zeros(n, dtype=np.int64), np.zeros(n, dtype=bool)
    dt = np.diff(t_sample)
    if take.board_seq is not None and (take.board_us >= 0).all():
        missing = np.diff(take.board_seq.astype(np.int64)) - 1      # < 0: the counter restarted
    else:
        period = np.median(dt)
        missing = np.where(dt > 1.6 * period, np.maximum(np.round(dt / period).astype(np.int64) - 1, 1), 0)
    fill = np.where((missing >= 1) & (missing <= bridge), missing, 0)
    breaks = (missing != 0) & (fill == 0)
    reps = np.ones(n, dtype=np.int64)
    reps[:-1] += fill
    src = np.repeat(np.arange(n), reps)           # the recorded frame each slot shows
    first = np.concatenate([[0], np.cumsum(reps)[:-1]])
    k = np.arange(len(src)) - first[src]          # 0: the recorded frame, 1..: its stand-ins
    step = np.append(dt, 0)[src] // reps[src]
    t_mid = t_mid[src] + k * step
    filled = k > 0
    slot_breaks = np.zeros(len(src) - 1, dtype=bool)
    slot_breaks[first[1:][breaks] - 1] = True    # before the first slot of the frame after a long skip
    run_start = np.zeros(len(src), dtype=np.int64)
    for i in range(1, len(src)):
        run_start[i] = i if slot_breaks[i - 1] else run_start[i - 1]
    if len(src) > n:
        pressure, quality = pressure[src], np.asarray(take.time_quality)[src]
    else:
        quality = take.time_quality
    return pressure, t_mid, quality, run_start, filled


def load(folder, cfg, calibration_dir=None):
    """One take as TakeData, or raises ValueError if it can't be used (no 3D skeleton yet, ...)."""
    data_cfg = cfg.get('data', {})
    take = load_take.load_take(folder)
    m = take.manifest
    if take.pose3d is None or not len(take.pose3d['t_ns']):
        raise ValueError(f'{take.take_id}: no pose3d.csv (3D skeleton not processed yet)')
    p3 = take.pose3d
    names = skeleton.joint_names(data_cfg.get('joints', 'body17'), p3['names'])
    idx = [p3['names'].index(n) for n in names]
    xyz = p3['xyz'][:, idx, :].astype(np.float64)
    src_w = {int(k): float(v) for k, v in (data_cfg.get('src_weight') or SRC_WEIGHT_DEFAULT).items()}
    if p3.get('src') is not None:
        src = p3['src'][:, idx]
        w = np.vectorize(lambda s: src_w.get(int(s), 0.0), otypes=[np.float64])(src)
    else:
        w = np.ones(xyz.shape[:2])
    w = np.where(np.isfinite(xyz[..., 0]), w, 0.0)

    cameras_json = take.camera_geometry
    calibration_dir = calibration_dir or data_cfg.get('calibration') or DEFAULT_CALIBRATION
    geometry = mat_geometry(calibration_dir, cameras_json, folder)
    if data_cfg.get('frame') == 'mat' and geometry is None:
        raise ValueError(f'{take.take_id}: frame "mat" needs a mat.json (the take\'s or calibration/) and the take '
                         'to see its tag')
    frame = 'world'
    back = (np.eye(3), np.zeros(3))               # training frame -> the take's world frame: world = p @ A + b
    if geometry is not None and data_cfg.get('frame', 'auto') in ('auto', 'mat'):
        xyz = geometry.to_mat(xyz)
        frame = 'mat'
        back = (geometry.R, geometry.origin)
    elif str(data_cfg.get('frame', 'auto')).startswith('tag:'):
        # One AprilTag as the origin: x towards its right edge, y towards its top edge, z out of its face.
        # Takes then share a frame as long as that tag stayed put relative to the mat, even if the others moved.
        tag = str(data_cfg['frame'])[4:]
        pose = ((cameras_json or {}).get('tags_world') or {}).get(tag)
        if pose is None:
            raise ValueError(f'{take.take_id}: frame "tag:{tag}" but the cameras never saw tag {tag} in this take')
        R, c = np.asarray(pose['R'], dtype=np.float64), np.asarray(pose['centre_m'], dtype=np.float64)
        xyz = (xyz - c) @ R                       # world = R p + c  ->  p = R^T (world - c)
        frame = f'tag:{tag}'
        back = (R.T, c)

    frames, t_mid_ns, time_quality, run_start, filled = bridge_gaps(take, int(data_cfg.get('bridge_frames', 0)))

    entry = load_take.stream_info(m, 'pressure')
    td = TakeData(
        take_id=take.take_id, folder=Path(folder), subject=(m.get('subject') or 'unknown'),
        link=(m.get('devices') or {}).get('mat', {}).get('link') or 'usb',
        frames=frames, t_mid_ns=t_mid_ns, filled=filled,
        time_quality=time_quality, run_start=run_start,
        saturation_mv=float(entry.get('saturation_mv') or 3165),
        circuit=dict(DEFAULT_CIRCUIT, **((m.get('devices') or {}).get('mat', {}).get('circuit') or {})),
        joints=names, pose_t=p3['t_ns'].astype(np.int64), pose_xyz=xyz.astype(np.float32),
        pose_w=w.astype(np.float32), frame=frame, geometry=geometry,
        max_gap_ns=int(data_cfg.get('max_pose_gap_ms', 90) * 1e6),
        back=back,
        tags_world={k: np.asarray(v['centre_m'], dtype=float)
                    for k, v in ((cameras_json or {}).get('tags_world') or {}).items()})
    td.target_xyz, td.target_w = td.targets_at(td.t_mid_ns)
    if geometry is not None:                      # world -> training frame: p = (world - b) @ A^T (A is a rotation)
        A, b = back
        td.mat = geometry_from_corners((geometry.corners - b) @ A.T, geometry.rows, geometry.cols)
    if m.get('subject'):
        td.body = load_subjects(Path(folder).parent).get(str(m['subject']).strip().casefold())
    return td


def frame_groups(tds, tolerance_m=0.10):
    """Takes in the 'world' frame grouped by AprilTag layout. The world tag sits at the origin of its own take,
    so it says nothing; two takes share a frame when at least two of their other common tags, and most of them,
    sit within tolerance_m of the same place in both (one tag nudged on the mattress doesn't split a layout).
    Moving the tags between sessions, or a take anchored on another tag, starts a new group.
    Returns a group number per take (mat-frame takes: 0)."""
    groups, reps = [], []
    for td in tds:
        if td.frame != 'world':                   # mat or tag frame: shared by construction
            groups.append(0)
            continue
        here = td.tags_world or {}
        for g, ref in enumerate(reps):
            common = [k for k in set(ref) & set(here)
                      if not (np.linalg.norm(ref[k]) < 1e-6 and np.linalg.norm(here[k]) < 1e-6)]
            close = [k for k in common if np.linalg.norm(ref[k] - here[k]) <= tolerance_m]
            if len(close) >= 2 and len(close) >= 0.6 * len(common):
                groups.append(g + 1)
                break
        else:
            reps.append(td.tags_world or {})
            groups.append(len(reps))
    return groups


MAT_ALIGN_DEFAULTS = {'along': 0.5, 'across': 1.0}


def mat_align_settings(cfg):
    """data.mat_align as a dict (along, across), or None when off (null / false / absent). true or {} = defaults."""
    v = (cfg.get('data') or {}).get('mat_align')
    if v is None or v is False:
        return None
    return dict(MAT_ALIGN_DEFAULTS, **(v if isinstance(v, dict) else {}))


def mat_reference(tds):
    """The average fitted mat of these takes, in their shared (tag) frame: one up axis (the mean mat normal), the
    height of the mat's r1c1 corner along it, that corner's mean position (at that height) and the mean direction
    of the mat's x axis in the bed plane. Plain lists, so a model can save it."""
    missing = [t.take_id for t in tds if t.mat is None]
    if missing or not tds:
        raise ValueError('data.mat_align needs every take\'s mat registration (mat.json: python -m mat2pose.matfit '
                         '--write); missing: ' + (', '.join(missing) or 'no takes'))
    if any(t.frame in ('world', 'mat') or '+mat' in t.frame for t in tds):
        raise ValueError('data.mat_align works on a tag frame (data.frame "tag:<id>"), not '
                         + ', '.join(sorted({t.frame for t in tds})))
    up = np.mean([t.mat.R[2] for t in tds], 0)
    up /= np.linalg.norm(up)
    corners = np.array([t.mat.origin for t in tds])
    height = float(np.mean(corners @ up))
    origin = corners.mean(0)
    origin -= (origin @ up - height) * up
    x = np.mean([t.mat.R[0] for t in tds], 0)
    x -= (x @ up) * up
    x /= np.linalg.norm(x)
    return {'up': up.tolist(), 'height': height, 'origin': origin.tolist(), 'x_axis': x.tolist(),
            'takes': len(tds)}


def align_to_mat(td, ref, along=MAT_ALIGN_DEFAULTS['along'], across=MAT_ALIGN_DEFAULTS['across']):
    """A copy of td (the original is untouched) in the aligned frame: up and height from ref, the take's fitted
    rotation in the bed plane, and its fitted offset from ref's mat: `across` of it across the bed, `along` of it
    along the bed. Axes: x along the take's mat (in the bed plane), y across it, z = ref's up; the origin is the
    (partly) shifted mat corner at ref's height. World positions are unchanged (back is updated)."""
    if td.mat is None:
        raise ValueError(f'{td.take_id}: data.mat_align needs the take\'s mat registration (mat.json)')
    up, o_ref, x_ref = (np.asarray(ref[k], dtype=np.float64) for k in ('up', 'origin', 'x_axis'))
    y_ref = np.cross(up, x_ref)
    m = td.mat
    x = m.R[0] - (m.R[0] @ up) * up
    x /= np.linalg.norm(x)
    R = np.stack([x, np.cross(up, x), up])
    d = m.origin - o_ref
    o = o_ref + along * (d @ x_ref) * x_ref + across * (d @ y_ref) * y_ref

    def f(p):
        return (np.asarray(p, dtype=np.float64) - o) @ R.T
    A, b = td.back
    return replace(td, pose_xyz=f(td.pose_xyz).astype(np.float32), target_xyz=f(td.target_xyz).astype(np.float32),
                   back=(R @ A, o @ A + b), mat=geometry_from_corners(f(m.corners), m.rows, m.cols),
                   frame=f'{td.frame}+mat')


def summary(td):
    """Numbers for the inventory: minutes, frames, frames with a usable skeleton."""
    have = (td.target_w > 0).mean(axis=1)
    dur = (td.t_mid_ns[-1] - td.t_mid_ns[0]) / 1e9 if td.n > 1 else 0.0
    return {'take_id': td.take_id, 'subject': td.subject, 'link': td.link, 'minutes': round(dur / 60, 2),
            'frames': int(td.n), 'paired_frames': int((have >= 0.8).sum()),
            'time_quality': ','.join(sorted(set(td.time_quality.tolist()))), 'frame': td.frame,
            'body': sorted(k for k, v in (td.body or {}).items() if v is not None)}
