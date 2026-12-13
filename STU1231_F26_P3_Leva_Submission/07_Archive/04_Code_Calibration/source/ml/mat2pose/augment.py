"""Training augmentations, on a window in mV (M, rows, cols) and its target (joints (J, 3), weights (J,)).

Each one runs with probability p (cfg['augment'][name]['p']); set p to 0 to turn it off. Defaults are in
DEFAULTS; the fold-short ones come from the spikes measured in the 2026-11-25 takes (see clean.py).

  fold_short   a short circuit where the mat folds: one cell (sometimes two, along a crease) reads near the
               ceiling, through a contact resistance; while the other rows are read the shorted row is held
               low, so the rest of that column is pulled towards 0 (circuit model below). Observed in the
               data, unexplained, and so optional (row_drop_p): the rest of the row drops too. Lasts the whole
               window or starts / ends inside it.
  gain         overall sensitivity (fabric, temperature, humidity): x * U(lo, hi).
  line_gain    per-row and per-column sensitivity: each line * U(1 - s, 1 + s).
  noise        Gaussian noise (sigma in mV) on pressed cells, and rare one-frame single-cell blips.
  dead_line    a broken trace: one row or column reads 0 for the whole window.
  frame_drop   a frame the board skipped (Bluetooth): a frame repeats the one before it.
  mirror       reflect the pressure image and the skeleton with it, and swap left / right joints (a mirrored
               person's left arm is where the right one was). `flips` picks from "ends" (head and foot ends
               swap: columns reversed, the exit side stays where it is) and "sides" (the two long sides swap:
               rows reversed).
  shift        move the pressure image by whole cells and the skeleton by as many cell pitches; only shifts
               that push (almost) no pressure off the mat.
               Both need to know where the mat is (a mat registration, see matreg.py / matfit.py); takes
               without one skip them. They work in any training frame: the skeleton is moved in mat
               coordinates and brought back.
  time_jitter  is applied by the dataset: the target is taken up to +-ms off the frame's time (sync error).
  body_jitter  is applied by the dataset when the model gets height / weight (model.body): Gaussian noise on them
               (sd in cm and kg), so with a handful of people the exact numbers can't act as a name tag.
"""
from __future__ import annotations

import numpy as np

from . import skeleton

DEFAULTS = {
    'fold_short': {'p': 0.15, 'cells': [1, 2], 'contact_ohms': [0.0, 400.0], 'whole_window_p': 0.6,
                   'row_drop_p': 0.7, 'row_drop': [0.0, 0.3]},
    'gain': {'p': 0.5, 'range': [0.8, 1.2]},
    'line_gain': {'p': 0.3, 'spread': 0.08},
    'noise': {'p': 0.5, 'sigma_mv': [0.0, 10.0], 'blip_p': 0.002},
    'dead_line': {'p': 0.05},
    'frame_drop': {'p': 0.1},
    'mirror': {'p': 0.0, 'flips': ['ends']},       # off: it cost 4-5 mm (README, 2026-11-30)
    'shift': {'p': 0.5, 'max_rows': 2, 'max_cols': 6, 'max_lost': 0.02},
    'time_jitter': {'p': 0.0, 'ms': 30.0},
    'body_jitter': {'p': 1.0, 'height_cm': 2.0, 'weight_kg': 3.0},
}


def settings(cfg):
    out = {k: dict(v) for k, v in DEFAULTS.items()}
    for k, v in (cfg.get('augment') or {}).items():
        if k not in out:
            raise ValueError(f'augment: unknown augmentation {k!r} (known: {", ".join(out)})')
        out[k].update(v)
    return out


def shunt(v_mv, contact_ohms, circuit):
    """What a column reads with a short of contact_ohms from it to a row held low. Each reading V0 came
    from a source R_src = Rpd (Vdd - V0) / V0 into the pulldown Rpd; the short adds Rsh = contact + row
    resistance in parallel with Rpd."""
    vdd = circuit['row_drive_v'] * 1000.0
    rpd, rrow = circuit['pulldown_ohms'], circuit['row_ohms']
    v0 = np.clip(v_mv, 0.0, 0.999 * vdd)
    rsh = contact_ohms + rrow
    rp = rpd * rsh / (rpd + rsh)
    with np.errstate(divide='ignore', invalid='ignore'):
        rsrc = np.where(v0 > 0, rpd * (vdd - v0) / np.maximum(v0, 1e-9), np.inf)
        out = np.where(v0 > 0, vdd * rp / (rsrc + rp), 0.0)
    return out


def short_reading(contact_ohms, circuit, saturation_mv):
    """The shorted cell itself: the row drives the column through row + contact resistance."""
    vdd = circuit['row_drive_v'] * 1000.0
    rpd, rrow = circuit['pulldown_ohms'], circuit['row_ohms']
    return min(saturation_mv, vdd * rpd / (rpd + rrow + contact_ohms))


class Augmenter:
    def __init__(self, cfg, joints, rng, geometry=None, circuit=None, saturation_mv=3165.0):
        self.s = settings(cfg)
        self.rng = rng
        self.geometry = geometry
        self.circuit = circuit
        self.sat = saturation_mv
        self.mirror_idx = np.array(skeleton.mirror_index(joints))

    def _on(self, name):
        p = self.s[name]['p']
        return p > 0 and self.rng.random() < p

    def __call__(self, x, y, w, geometry=None, circuit=None, saturation_mv=None):
        """x (M, R, C) mV float32 (modified copy returned); y (J, 3); w (J,)."""
        geometry = geometry if geometry is not None else self.geometry
        circuit = circuit or self.circuit
        sat = saturation_mv or self.sat
        x = np.array(x, dtype=np.float32, copy=True)
        y = np.array(y, dtype=np.float32, copy=True)
        w = np.array(w, dtype=np.float32, copy=True)
        rng = self.rng
        M, R, C = x.shape
        if geometry is not None:
            mirror, shift = self._on('mirror'), self._on('shift')
            if mirror or shift:
                y = geometry.to_mat(y).astype(np.float32)
                if mirror:
                    flips = self.s['mirror']['flips']
                    x, y, w = self.mirror(x, y, w, geometry, flips[int(rng.integers(0, len(flips)))])
                if shift:
                    x, y = self.shift(x, y, geometry)
                y = geometry.from_mat(y).astype(np.float32)
        if self._on('gain'):
            lo, hi = self.s['gain']['range']
            x *= rng.uniform(lo, hi)
        if self._on('line_gain'):
            sp = self.s['line_gain']['spread']
            x *= rng.uniform(1 - sp, 1 + sp, size=(1, R, 1)).astype(np.float32)
            x *= rng.uniform(1 - sp, 1 + sp, size=(1, 1, C)).astype(np.float32)
        if self._on('noise'):
            lo, hi = self.s['noise']['sigma_mv']
            x += (x > 0) * rng.normal(0, rng.uniform(lo, hi), size=x.shape).astype(np.float32)
            blips = rng.random(x.shape) < self.s['noise']['blip_p']
            x[blips] += rng.uniform(20, 300, size=int(blips.sum())).astype(np.float32)
        if self._on('dead_line'):
            if rng.random() < 0.5:
                x[:, int(rng.integers(0, R)), :] = 0
            else:
                x[:, :, int(rng.integers(0, C))] = 0
        if self._on('fold_short'):
            x = self.fold_short(x, circuit, sat)
        if self._on('frame_drop') and M > 1:
            k = int(rng.integers(1, M))
            x[k] = x[k - 1]
        np.clip(x, 0, sat, out=x)
        return x, y, w

    def fold_short(self, x, circuit, sat):
        s, rng = self.s['fold_short'], self.rng
        M, R, C = x.shape
        n = int(rng.integers(s['cells'][0], s['cells'][1] + 1))
        r, c = int(rng.integers(0, R)), int(rng.integers(0, C))
        cells = [(r, c)]
        for _ in range(n - 1):                         # a crease: the next cell along a row or a column
            dr, dc = ((0, 1) if rng.random() < 0.5 else (1, 0))
            r2, c2 = min(R - 1, cells[-1][0] + dr), min(C - 1, cells[-1][1] + dc)
            cells.append((r2, c2))
        if rng.random() < s['whole_window_p']:
            k0, k1 = 0, M
        else:
            k0 = int(rng.integers(0, M))
            k1 = int(rng.integers(k0 + 1, M + 1))
        for r, c in dict.fromkeys(cells):
            ohms = float(rng.uniform(*s['contact_ohms']))
            others = np.arange(R) != r
            col = x[k0:k1, :, c]
            col[:, others] = shunt(col[:, others], ohms, circuit)
            if rng.random() < s['row_drop_p']:
                keep = np.arange(C) != c
                x[k0:k1, r, keep] *= rng.uniform(*s['row_drop'])
            col[:, r] = short_reading(ohms, circuit, sat) * rng.uniform(0.97, 1.0)
        return x

    def mirror(self, x, y, w, g, flip):
        """y in mat coordinates. flip 'ends': columns reversed, x -> W - x (head and foot ends swap);
        'sides': rows reversed, y -> H - y (the long sides swap)."""
        if flip == 'sides':
            x = x[:, ::-1, :]
            y[:, 1] = g.height_m - y[:, 1]
        elif flip == 'ends':
            x = x[:, :, ::-1]
            y[:, 0] = g.width_m - y[:, 0]
        else:
            raise ValueError(f"augment.mirror.flips: 'ends' or 'sides', not {flip!r}")
        return np.ascontiguousarray(x), y[self.mirror_idx], w[self.mirror_idx]

    def shift(self, x, y, g):
        """y in mat coordinates."""
        s, rng = self.s['shift'], self.rng
        total = float(x.sum())
        for _ in range(4):                             # a few tries for a shift that loses (almost) nothing
            dr = int(rng.integers(-s['max_rows'], s['max_rows'] + 1))
            dc = int(rng.integers(-s['max_cols'], s['max_cols'] + 1))
            out = np.zeros_like(x)
            R, C = x.shape[1:]
            src_r = slice(max(0, -dr), R - max(0, dr))
            dst_r = slice(max(0, dr), R - max(0, -dr))
            src_c = slice(max(0, -dc), C - max(0, dc))
            dst_c = slice(max(0, dc), C - max(0, -dc))
            out[:, dst_r, dst_c] = x[:, src_r, src_c]
            if total <= 0 or (total - float(out.sum())) / total <= s['max_lost']:
                y = y.copy()
                y[:, 0] += dc * g.pitch_x
                y[:, 1] += dr * g.pitch_y
                return out, y
        return x, y
