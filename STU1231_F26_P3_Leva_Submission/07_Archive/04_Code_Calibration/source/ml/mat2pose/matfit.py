"""Where was the mat in each take? Fit its placement from the take's pressure images and camera skeleton, and write
it as the take's own mat.json ("source": "fit"), which playback draws and the mirror / shift augmentations use.

    .venv/bin/python -m mat2pose.matfit                 # every take that saw the tag; prints, writes nothing
    .venv/bin/python -m mat2pose.matfit --write         # ... and writes <take>/mat.json

Everything happens in one AprilTag's frame (tag 1: taped to the bed frame, so the bed is fixed in it):

1. Which way is up, per take: the body axis (ankles to shoulders) of people standing upright beside the bed,
   with nobody on the mat. Takes of one session agree within 2-4 degrees; between sessions it moved 6-8 degrees in
   tag 1's frame (the tag, taped to the bed frame, got nudged). Takes with few standing frames use all takes'
   standing frames; with none at all, the plane through people lying flat (which leaves the roll about the bed's
   long axis poorly pinned: up to 50 degrees off per take). The bed's long axis is the tag's x axis laid flat. The
   mat's surface sits below the lying joints: the median heel of people lying flat, less SURFACE_BELOW_HEEL_M
   (about 12 cm below the lying hips; the lower heels belong to bent or hanging legs).
2. Per take: where the body touches the mattress (joints near the surface, splatted along limbs, plus the torso)
   is cross-correlated with the pressure images placed by every candidate mat pose: 4 orientations x rotations
   of -10 to +5 degrees in 0.5 degree steps x every 1 cm of translation (FFT), summed over up to 300 frames with
   someone on the mat. The best pose is the take's placement.
3. Precision: the same fit on each half of the take. On the 2026-11 takes the halves agree within about 3 cm and
   3 degrees; lying and sitting frames can disagree by more along the bed (where the body presses depends on
   posture). Good enough to draw the mat and to mirror it, not to tell a one-cell shift.

A mat.json that isn't a fit (measured with a tape, see tools/cineremote_sync/matreg.py) is never overwritten.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import time
from pathlib import Path

import numpy as np

from . import takes as takes_mod
from .train import load_config, DEFAULT_CONFIG

PITCH_M = 0.025                 # cell pitch of the 18 x 64 mat (160 x 45 cm)
D = 0.01                        # fit grid, metres
SIGMA = 0.04                    # blur of the body-contact image, metres
MAX_FRAMES = 300                # per take
THETAS = np.radians(np.arange(-10, 5.5, 0.5))
FLIPS = [(1, 1), (1, -1), (-1, 1), (-1, -1)]     # (columns along +u?, rows along +v?)
SURFACE_BELOW_HEEL_M = 0.03     # the heel landmark is about this far above what it rests on

SEGS = [('left_hip', 'left_knee', 2.0), ('right_hip', 'right_knee', 2.0), ('left_knee', 'left_ankle', 1.0),
        ('right_knee', 'right_ankle', 1.0), ('left_ankle', 'left_heel', 1.0), ('right_ankle', 'right_heel', 1.0),
        ('left_heel', 'left_foot_index', 0.3), ('right_heel', 'right_foot_index', 0.3),
        ('left_shoulder', 'left_elbow', 0.7), ('right_shoulder', 'right_elbow', 0.7),
        ('left_elbow', 'left_wrist', 0.5), ('right_elbow', 'right_wrist', 0.5)]


def _mid(y, ix, a, b):
    return (y[:, ix[a]] + y[:, ix[b]]) / 2


MIN_STANDING = 150             # standing frames for a take's own "up"
STANDING_STRAIGHT_DEG = 15.0   # torso, thighs and shins within this of each other


def standing_up(tds, ix):
    """(unit up vector, frames) from people standing upright with nobody on the mat, or (None, 0)."""
    need = [ix[n] for n in ('nose', 'left_shoulder', 'right_shoulder', 'left_hip', 'right_hip', 'left_knee',
                            'right_knee', 'left_ankle', 'right_ankle')]
    unit = lambda a: a / np.linalg.norm(a, axis=-1, keepdims=True)
    vs = []
    for td in tds:
        y, w = td.target_xyz, td.target_w
        ok = (w[:, need] > 0).all(1) & np.isfinite(y[:, need]).all((1, 2))
        off = (td.frames > 100).sum((1, 2)) < 20
        sh, hp = _mid(y, ix, 'left_shoulder', 'right_shoulder'), _mid(y, ix, 'left_hip', 'right_hip')
        kn, an = _mid(y, ix, 'left_knee', 'right_knee'), _mid(y, ix, 'left_ankle', 'right_ankle')
        c = np.cos(np.radians(STANDING_STRAIGHT_DEG))
        with np.errstate(invalid='ignore'):
            straight = ((unit(sh - hp) * unit(hp - kn)).sum(1) > c) & ((unit(hp - kn) * unit(kn - an)).sum(1) > c)
            vs.append(unit(sh - an)[ok & off & straight])
    V = np.concatenate(vs) if vs else np.zeros((0, 3))
    if len(V) < 30:
        return None, 0
    u = unit(V.mean(0))
    for _ in range(3):                         # drop leaning frames
        keep = V @ u > np.cos(np.radians(15))
        u = unit(V[keep].mean(0))
    return u, int(keep.sum())


class Bed:
    """The mattress plane and bed axes in the tag frame: up from people standing (`up`, see standing_up), else
    the plane through people lying flat; heights from the lying frames of `tds`."""

    def __init__(self, tds, sel, ix, up=None, fallback=None):
        self.ix = ix
        self.up_source = 'standing' if up is not None else 'lying plane'
        hips = np.concatenate([_mid(td.target_xyz[sel[td.take_id]], ix, 'left_hip', 'right_hip')[::5] for td in tds])
        hips = hips[np.isfinite(hips).all(1)]
        self.c0 = fallback.c0 if fallback is not None else hips.mean(0)   # one origin: shared fit grid
        if up is not None:
            self._axes(np.asarray(up, dtype=np.float64))
            self._heights(tds, sel, fallback)
            return
        n = np.linalg.svd(hips - self.c0, full_matrices=False)[2][2]
        nose = np.concatenate([td.target_xyz[sel[td.take_id]][::5, ix['nose']] for td in tds])
        if np.nanmean((nose - hips.mean(0)) @ n) < 0:
            n = -n
        for strict in (0.3, 0.3, 0.15):          # refit the plane through people lying flat (supine / prone)
            pts = []
            for td in tds:
                y = td.target_xyz[sel[td.take_id]]
                flat = self.lying(y, n, strict)
                if strict < 0.3:
                    sh = y[:, ix['left_shoulder']] - y[:, ix['right_shoulder']]
                    flat &= np.abs(sh @ n) / np.linalg.norm(sh, axis=1) < 0.3      # not on the side
                keys = ['left_shoulder', 'right_shoulder', 'left_hip', 'right_hip']
                pts.append(y[flat][:, [ix[k] for k in keys]].reshape(-1, 3)[::5])
            P = np.concatenate(pts)
            P = P[np.isfinite(P).all(1)]
            nn = np.linalg.svd(P - P.mean(0), full_matrices=False)[2][2]
            n = nn if nn @ n > 0 else -nn
        self._axes(n)
        self._heights(tds, sel, fallback)

    def _axes(self, n):
        x_tag = np.array([1.0, 0, 0])
        n = n / np.linalg.norm(n)
        u = x_tag - n * (x_tag @ n)
        self.n, self.u = n, u / np.linalg.norm(u)
        self.v = np.cross(self.n, self.u)

    def _heights(self, tds, sel, fallback):
        ix, n = self.ix, self.n
        hip_h, heel_h = [], []
        for td in tds:
            y = td.target_xyz[sel[td.take_id]]
            flat = self.lying(y, n, 0.3)
            hip_h.append((_mid(y[flat], ix, 'left_hip', 'right_hip') - self.c0) @ n)
            heel_h.append((y[flat][:, [ix['left_heel'], ix['right_heel']]].reshape(-1, 3) - self.c0) @ n)
        hip_h, heel_h = np.concatenate(hip_h), np.concatenate(heel_h)
        self.n_lying = int(np.isfinite(hip_h).sum())
        if self.n_lying < 100 and fallback is not None:          # too few: the pooled hip-to-surface drop
            self.h_hip = float(np.nanmedian(hip_h)) if self.n_lying else fallback.h_hip
            self.h_surface = self.h_hip - (fallback.h_hip - fallback.h_surface)
            return
        self.h_hip = float(np.nanmedian(hip_h))                   # lying hips, the contact model's reference
        self.h_surface = float(np.nanmedian(heel_h)) - SURFACE_BELOW_HEEL_M

    def lying(self, y, n, max_rise):
        t = _mid(y, self.ix, 'left_shoulder', 'right_shoulder') - _mid(y, self.ix, 'left_hip', 'right_hip')
        with np.errstate(invalid='ignore'):
            return np.abs(t @ n) / np.linalg.norm(t, axis=1) < max_rise

    def to_plane(self, p):
        q = p - self.c0
        return np.stack([q @ self.u, q @ self.v, q @ self.n], -1)

    def from_plane(self, q):
        q = np.asarray(q, dtype=np.float64)
        return self.c0 + q[..., :1] * self.u + q[..., 1:2] * self.v + q[..., 2:3] * self.n


class Fitter:
    def __init__(self, bed, tds, sel, rows, cols):
        self.bed, self.ix, self.rows, self.cols = bed, bed.ix, rows, cols
        allp = np.concatenate([bed.to_plane(td.target_xyz[sel[td.take_id]][::10]).reshape(-1, 3) for td in tds])
        allp = allp[np.isfinite(allp).all(1)]
        lo, hi = np.percentile(allp[:, :2], 1, axis=0), np.percentile(allp[:, :2], 99, axis=0)
        self.U0, self.V0 = lo[0] - 1.0, lo[1] - 0.6
        self.Nu = int(np.ceil((hi[0] + 1.0 - self.U0) / D))
        self.Nv = int(np.ceil((hi[1] + 0.6 - self.V0) / D))
        fu, fv = np.fft.fftfreq(self.Nu, D), np.fft.rfftfreq(self.Nv, D)
        self.blur = np.exp(-2 * np.pi ** 2 * SIGMA ** 2 * (fu[:, None] ** 2 + fv[None, :] ** 2))
        L, W = PITCH_M * cols, PITCH_M * rows
        sa = (np.arange(3) + 0.5) / 3                        # 3 x 3 sub-points per cell, offsets from the centre
        cx = ((np.arange(cols)[None, :, None, None] + sa[None, None, :, None]) * PITCH_M - L / 2) * np.ones((rows, 1, 1, 3))
        ry = ((np.arange(rows)[:, None, None, None] + sa[None, None, None, :]) * PITCH_M - W / 2) * np.ones((1, cols, 3, 1))
        cx, ry = cx.reshape(rows, cols, 9), ry.reshape(rows, cols, 9)
        self.configs = [(f, th) for f in FLIPS for th in THETAS]
        self.index = []
        for (sx, sy), th in self.configs:
            x, y = sx * cx, sy * ry
            du, dv = np.cos(th) * x - np.sin(th) * y, np.sin(th) * x + np.cos(th) * y
            iu = np.round(du / D).astype(int) % self.Nu
            iv = np.round(dv / D).astype(int) % self.Nv
            self.index.append((iu * self.Nv + iv).ravel())
        self.S = np.linspace(0, 1, 10)

    def contact(self, h):
        return np.clip(1 - (h - self.bed_now.h_hip - 0.05) / 0.15, 0, 1)

    def body_image(self, P):
        """One frame's joints (plane coordinates) -> where the body meets the mattress, on the fit grid."""
        ix, pts, wts = self.ix, [], []
        for a, b, wt in SEGS:
            A, B = P[ix[a]], P[ix[b]]
            if not (np.isfinite(A).all() and np.isfinite(B).all()):
                continue
            q = A[None] + self.S[:, None] * (B - A)[None]
            pts.append(q)
            wts.append(wt / len(self.S) * self.contact(q[:, 2]))
        ls, rs, lh, rh = (P[ix[k]] for k in ('left_shoulder', 'right_shoulder', 'left_hip', 'right_hip'))
        s_, t_ = np.meshgrid(np.linspace(0, 1, 6), np.linspace(0, 1, 6))
        s_, t_ = s_.ravel()[:, None], t_.ravel()[:, None]
        q = (1 - t_) * ((1 - s_) * ls + s_ * rs) + t_ * ((1 - s_) * lh + s_ * rh)
        pts.append(q)
        wts.append(3.0 / len(q) * self.contact(q[:, 2]))
        for k, wt in (('nose', 1.5), ('left_wrist', 0.5), ('right_wrist', 0.5)):
            if np.isfinite(P[ix[k]]).all():
                pts.append(P[ix[k]][None])
                wts.append(np.array([wt * self.contact(P[ix[k]][2])]))
        q, w = np.concatenate(pts), np.concatenate(wts)
        ok = np.isfinite(q).all(1) & (w > 0)
        iu = np.round((q[ok, 0] - self.U0) / D).astype(int)
        iv = np.round((q[ok, 1] - self.V0) / D).astype(int)
        inside = (iu >= 0) & (iu < self.Nu) & (iv >= 0) & (iv < self.Nv)
        img = np.zeros((self.Nu, self.Nv))
        np.add.at(img, (iu[inside], iv[inside]), w[ok][inside])
        return img

    def peak(self, acc):
        c = np.fft.irfft2(acc, s=(self.Nu, self.Nv))
        k = np.unravel_index(np.argmax(c), c.shape)
        return float(c[k]), self.U0 + k[0] * D, self.V0 + k[1] * D

    def fit(self, td, frames, bed=None):
        """frames: indices with someone on the mat; bed: this take's Bed (default the pooled one) -> placement."""
        self.bed_now = bed = bed or self.bed
        if len(frames) > MAX_FRAMES:
            frames = frames[np.linspace(0, len(frames) - 1, MAX_FRAMES).astype(int)]
        Pp = bed.to_plane(td.target_xyz[frames])
        half = (frames >= np.median(frames)).astype(int)
        acc = np.zeros((len(self.configs), 2, self.Nu, self.Nv // 2 + 1), complex)
        for j, f in enumerate(frames):
            FB = np.fft.rfft2(self.body_image(Pp[j])) * self.blur
            p = np.sqrt(np.clip(td.frames[f].astype(np.float64) - 30, 0, 1500) / 1500)
            vals = np.repeat((p - p.mean()).ravel(), 9)
            for c, idx in enumerate(self.index):
                img = np.bincount(idx, weights=vals, minlength=self.Nu * self.Nv).reshape(self.Nu, self.Nv)
                acc[c, half[j]] += np.conj(np.fft.rfft2(img)) * FB

        def best(groups):
            pk = [self.peak(acc[c][groups].sum(0)) for c in range(len(self.configs))]
            b = int(np.argmax([x[0] for x in pk]))
            return b, pk

        b, pk = best([0, 1])
        other = max(p[0] for c, p in enumerate(pk) if self.configs[c][0] != self.configs[b][0])
        h = [best([k]) for k in (0, 1)]
        hp = [(hk[1][hk[0]][1], hk[1][hk[0]][2], np.degrees(self.configs[hk[0]][1])) for hk in h]
        (sx, sy), th = self.configs[b]
        return {'u': pk[b][1], 'v': pk[b][2], 'theta': float(th), 'flip': (sx, sy), 'frames': int(len(frames)),
                'flip_margin': pk[b][0] / other if other > 0 else float('inf'),
                'halves_cm': [round(float(hp[0][0] - hp[1][0]) * 100, 1), round(float(hp[0][1] - hp[1][1]) * 100, 1)],
                'halves_deg': round(float(hp[0][2] - hp[1][2]), 1)}

    def corners(self, r, bed=None):
        """r1c1, r1cN, rRcN, rRc1 in the tag frame."""
        bed = bed or self.bed
        L, W = PITCH_M * self.cols, PITCH_M * self.rows
        (sx, sy), th = r['flip'], r['theta']
        out = []
        for cx, ry in ((-L / 2, -W / 2), (L / 2, -W / 2), (L / 2, W / 2), (-L / 2, W / 2)):
            x, y = sx * cx, sy * ry
            du, dv = np.cos(th) * x - np.sin(th) * y, np.sin(th) * x + np.cos(th) * y
            out.append(bed.from_plane([r['u'] + du, r['v'] + dv, bed.h_surface]))
        return np.array(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--sessions', type=Path, nargs='*', help="folders of takes (default: the recorder's sessions/)")
    ap.add_argument('--takes', nargs='*', help='only fit these take ids (the bed plane still uses every take)')
    ap.add_argument('--tag', type=int, default=1, help='the AprilTag fixed to the bed (default 1)')
    ap.add_argument('--write', action='store_true', help='write <take>/mat.json (never over a measured one)')
    args = ap.parse_args(argv)

    cfg = load_config(DEFAULT_CONFIG, [f'data.frame="tag:{args.tag}"', 'data.contact=null'])
    tds = []
    for folder in takes_mod.find_takes(args.sessions or [takes_mod.DEFAULT_SESSIONS]):
        try:
            tds.append(takes_mod.load(folder, cfg))
        except ValueError as e:
            print(f'skipped {folder.name}: {e}')
    if not tds:
        raise SystemExit('no takes with a 3D skeleton that saw the tag')
    J = tds[0].joints
    ix = {n: J.index(n) for n in J}
    sel = {}
    core = [ix[n] for n in ('left_hip', 'right_hip', 'left_shoulder', 'right_shoulder')]
    for td in tds:
        ok = (td.target_w[:, core] > 0).all(1) & np.isfinite(td.target_xyz[:, core]).all((1, 2))
        on = (td.frames > 100).sum((1, 2)) >= 20
        sel[td.take_id] = np.flatnonzero(ok & on)
    tds = [td for td in tds if len(sel[td.take_id]) >= 50]
    up, n_up = standing_up(tds, ix)
    bed = Bed(tds, sel, ix, up=up)
    print(f'all takes: up {np.round(bed.n, 3)} from {n_up} standing frames ({bed.up_source}), long axis '
          f'{np.round(bed.u, 3)} (tag {args.tag} frame); mat surface {(bed.h_hip - bed.h_surface) * 100:.0f} cm '
          f'below lying hips ({bed.n_lying} lying frames)')
    rows, cols = tds[0].frames.shape[1:]
    fitter = Fitter(bed, tds, sel, rows, cols)
    wanted = set(args.takes or [])
    for td in tds:
        if wanted and not any(td.take_id.startswith(w) for w in wanted):
            continue
        t0 = time.time()
        up_t, n_t = standing_up([td], ix)
        own = up_t is not None and n_t >= MIN_STANDING
        bed_t = Bed([td], sel, ix, up=up_t if own else bed.n, fallback=bed)
        r = fitter.fit(td, sel[td.take_id], bed_t)
        c = fitter.corners(r, bed_t)
        tilt = np.degrees(np.arccos(min(1.0, float(bed_t.n @ bed.n))))
        print(f"{td.take_id}: up {'own' if own else 'pooled'} ({n_t} standing frames, {tilt:.1f} deg from all), "
              f"rotation {np.degrees(r['theta']):+.1f} deg, centre u {r['u'] * 100:+.1f} v {r['v'] * 100:+.1f} cm, "
              f"column 1 at the {'-' if r['flip'][0] > 0 else '+'}u end, halves differ {r['halves_cm'][0]:+.0f} / "
              f"{r['halves_cm'][1]:+.0f} cm / "
              f"{r['halves_deg']:+.1f} deg, orientation margin x{r['flip_margin']:.2f} ({time.time() - t0:.0f} s)")
        if not args.write:
            continue
        path = Path(td.folder) / 'mat.json'
        if path.exists():
            try:
                old = json.loads(path.read_text())
            except (OSError, ValueError):
                old = {}
            if old.get('source') != 'fit':
                print(f'  kept {path} (not a fit)')
                continue
        keys = ['r1c1', f'r1c{cols}', f'r{rows}c{cols}', f'r{rows}c1']
        path.write_text(json.dumps({
            'tag_id': args.tag, 'rows': int(rows), 'cols': int(cols),
            'corners_m': {k: [round(float(v), 4) for v in p] for k, p in zip(keys, c)},
            'up_m': [round(float(v), 4) for v in bed_t.n],
            'source': 'fit',
            'fit': {'tool': 'mat2pose.matfit', 'at': dt.datetime.now().isoformat(timespec='seconds'),
                    'frames': r['frames'], 'rotation_deg': round(float(np.degrees(r['theta'])), 1),
                    'up_from': f"{'this take' if own else 'all takes'}: {n_t if own else n_up} standing frames",
                    'halves_cm': r['halves_cm'], 'halves_deg': r['halves_deg'],
                    'orientation_margin': round(float(r['flip_margin']), 3)}}, indent=1) + '\n')
        print(f'  wrote {path}')


if __name__ == '__main__':
    main()
