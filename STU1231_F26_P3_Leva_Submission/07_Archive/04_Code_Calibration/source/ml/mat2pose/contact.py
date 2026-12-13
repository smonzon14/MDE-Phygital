"""Is someone touching the mat, and is someone on it? Gates on the pressure image: the model is trained, tested and
asked for a skeleton only while someone touches the mat, and the movement events (posture.py) count someone as on
the bed only while a body is on it.

Once a person has fully left the mat, the pressure image holds nothing about their pose, so a pose model has
nothing to learn from those frames and no business predicting them. Each frame is measured, above the empty bed's
own reading (below), two ways: the cells reading over cell_mv, and the summed pressure over cells above floor_mv,
each capped at clip_mv (a fold short reads ~3000 mV in a single cell, which must not count as a body). Two levels:

  - touch (frame_touch: the model's gate): at least min_cells cells AND min_total_mv. A hand on the mattress
    while standing beside the bed counts: the model's skeleton for it is a person standing there, turned the way
    the hand says (it was trained on such frames), and
  - contact (frame_contact: someone on the bed, for the events), with hysteresis: it starts at a frame with at
    least start_cells cells AND start_total_mv (a body, not a touch), lasts while the frames keep the touch
    level (a body lifting off, sitting lightly at the very edge) and at least end_fraction of the highest summed
    pressure of its last end_frames frames (~10 s), and ends at the first frame below either.

With the person standing clear of the bed (only blankets on the mat) at most 16 cells read over 100 mV and the
capped total stays under 6,000 mV (99th percentile over the 2026-11 takes, people labelled by the camera skeleton:
23 takes, ~171k frames), hence min_cells / min_total_mv. On the live page (2026-12-06), standing beside the bed
and touching it lit up to 69 cells and 22,900 mV; when touches counted as someone on the bed, the live page logged
sit-down / stand-up / exit cycles for them. None reach start_cells / start_total_mv. Inside a stretch of contact,
frames can fall lower without the person leaving (0.5th percentile: sitting at the edge 70 cells / 28,000 mV,
reclined or sitting up in bed 53 / 21,700, lying 115 / 39,600), which the touch level keeps. Across the 23 takes
(a held-out voxel model against the camera skeleton, events matched within 2 s), the hysteresis against the touch
level alone: stand-ups matched 88.7% (87.7%), sit-downs 91.1% (90.4%), the model's rise attempts with no camera
counterpart 20 (24), and with the camera skeleton 13 more exits found where touches had kept contact flickering
on while the person stood beside the bed. Of the 547 stretches of touch in those takes, 34 never became contact.
Contact starts a median 0.13 s after the first touch at a sit-down (90% within 0.4 s) and ends where touch does.

The empty bed's reading (baseline_frames): the mat does not read zero once people have sat on it, and what it keeps
reading creeps up. On the live page (2026-12-06) the pressure left 1 to 2.5 s after each stand-up grew over the
session from 1.5% of the sitting load to 13%: 30 to 40 cells and 8,000 to 10,000 mV, static, in the rows along the
edge people sit on, with nobody on the bed. Against zero, that kept contact (and the skeleton) on for 4.1 s after a
stand-up, which was logged late with no lean and its real start as a rise attempt; a single 20-cell gate would have
kept the skeleton up indefinitely. So each frame is measured above a per-cell baseline: the minimum of the last
baseline_frames frames without contact (~10 s at 15 Hz), held while there is contact and started afresh when
contact ends, so what a person leaves behind when they get up is the empty bed from then on. A touch held perfectly
still for that long becomes part of it too (a pillow or a bag put on the bed is not a touch for ever); a frame
whose own summed pressure reaches start_total_mv never enters it, so a body is never taken for the empty bed.
While someone is on the bed the baseline cannot follow, so what they leave could hold contact on if it reaches the
touch level above the reading from before they sat; end_fraction ends contact anyway once the pressure has fallen
under 10% of the person's own recent peak. Frames on the bed (camera postures, 23 takes) fall under 15% of the
highest of their 10 s before in 0.05% of frames, under 10.6% in 0.01%. With
it, that stand-up's contact ends 0.09 s after seat-off (load under 20% of the sitting load) and nothing is left to
touch; the other stand-ups that day ended where they did. In the 23 takes the baseline never exceeds 8,300 mV
and the share of on-bed frames in contact is unchanged (98.90%, was 98.91%). 0 = no baseline (against zero).

Both run along a stream of frames, so compute them over a take's frames in order (frame_gates), or frame by frame
with a Gate (as stream.py does live), not over a subset of them.

A sample (a window of frames) is used when ANY frame in its window has a touch. Contact ends when the buttocks
lift (hips ~18 cm above their lying height, median of 339 exits); the hips are almost upright (+38 cm) a median
0.33 s later, 0.65 s for 90% of exits. The default window's 8 frames of past (~0.5 s) let the model follow
most of that rise from the last frames of contact, and it is never asked about a window with nothing on the mat.
"""
from __future__ import annotations

from collections import deque

import numpy as np

DEFAULTS = {'cell_mv': 100.0, 'min_cells': 20, 'floor_mv': 30.0, 'clip_mv': 1500.0, 'min_total_mv': 8000.0,
            'start_cells': 80, 'start_total_mv': 25000.0, 'baseline_frames': 150, 'end_fraction': 0.1,
            'end_frames': 150}


def settings(cfg):
    """data.contact: {} or missing = the defaults; null / false = no gate (every frame counts). start_cells /
    start_total_mv no higher than min_cells / min_total_mv: a single threshold (no hysteresis)."""
    raw = (cfg.get('data') or {}).get('contact', {})
    if raw is None or raw is False:
        return None
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ValueError(f'data.contact: unknown {", ".join(sorted(unknown))} (known: {", ".join(DEFAULTS)})')
    return dict(DEFAULTS, **raw)


class Gate:
    """Touch and contact frame by frame, in order. The state: whether the frame before was in contact, and the empty
    bed's baseline (the last baseline_frames frames without contact, since contact last ended)."""

    def __init__(self, s):
        self.s = s
        self.on = False                 # contact: someone on the bed
        self.touch = False              # this frame: someone touching the mat (or on it)
        self.k = int(s.get('baseline_frames') or 0)
        self.buf, self.n, self.pos, self.base = None, 0, 0, None
        self.i = 0
        self.peaks = deque()            # (frame, summed mV) during contact, decreasing: the highest of end_frames

    def _total(self, x):
        s = self.s
        return float(np.where(x > s['floor_mv'], np.minimum(x, s['clip_mv']), 0).sum())

    def levels(self, frame):
        """(cells, summed mV) of one frame (rows, cols) mV above the baseline."""
        f = np.asarray(frame, dtype=np.float32)
        x = f if self.base is None else np.maximum(f - self.base, 0)
        return int(np.count_nonzero(x > self.s['cell_mv'])), self._total(x)

    def step(self, frame):
        """The next frame (rows, cols) mV -> in contact (bool); self.touch: touched."""
        s = self.s
        f = np.asarray(frame, dtype=np.float32)
        cells, total = self.levels(f)
        was = self.on
        self.touch = cells >= s['min_cells'] and total >= s['min_total_mv']
        if was:
            while self.peaks and self.peaks[0][0] <= self.i - int(s['end_frames']):
                self.peaks.popleft()
            self.on = self.touch and total >= s['end_fraction'] * (self.peaks[0][1] if self.peaks else 0.0)
        else:
            self.on = self.touch and cells >= s['start_cells'] and total >= s['start_total_mv']
        if self.on:
            while self.peaks and self.peaks[-1][1] <= total:
                self.peaks.pop()
            self.peaks.append((self.i, total))
        else:
            self.peaks.clear()
        self.i += 1
        if self.k and not self.on:
            if was:                                             # just got up: what is left is the empty bed now
                self.n = self.pos = 0
            if (total if self.base is None else self._total(f)) < s['start_total_mv']:
                if self.buf is None or self.buf.shape[1:] != f.shape:
                    self.buf, self.n, self.pos = np.empty((self.k,) + f.shape, dtype=np.float32), 0, 0
                self.buf[self.pos] = f
                self.pos, self.n = (self.pos + 1) % self.k, min(self.n + 1, self.k)
                self.base = self.buf[:self.n].min(axis=0)
        return self.on


def frame_gates(frames, s, gate=None):
    """frames (n, rows, cols) mV, consecutive -> (touch (n,), contact (n,)) bool. s = settings(); None = all True.
    gate: a Gate to carry on from (streaming); None = a new one (the take's first frame)."""
    frames = np.asarray(frames)
    if s is None:
        return np.ones(len(frames), dtype=bool), np.ones(len(frames), dtype=bool)
    gate = gate or Gate(s)
    touch, on = np.empty(len(frames), dtype=bool), np.empty(len(frames), dtype=bool)
    for i, f in enumerate(frames):
        on[i] = gate.step(f)
        touch[i] = gate.touch
    return touch, on


def frame_contact(frames, s, gate=None):
    """Someone on the bed, per frame (bool (n,)); see frame_gates."""
    return frame_gates(frames, s, gate)[1]


def frame_touch(frames, s, gate=None):
    """Someone touching the mat (or on it), per frame (bool (n,)); see frame_gates."""
    return frame_gates(frames, s, gate)[0]


def window_contact(contact, back, ahead):
    """bool (n,): the window whose target is frame i (frames i-back .. i+ahead, dataset.window_shape) holds a
    frame with contact; frames outside the take count as no contact."""
    contact = np.asarray(contact, dtype=bool)
    c = np.r_[0, np.cumsum(contact.astype(np.int64))]
    n = len(contact)
    i = np.arange(n)
    lo, hi = np.clip(i - back, 0, n), np.clip(i + ahead + 1, 0, n)
    return (c[hi] - c[lo]) > 0


def off_intervals(t_s, on):
    """[[start_s, end_s], ...]: the stretches where `on` is False, from frame times (seconds)."""
    t_s, on = np.asarray(t_s, dtype=np.float64), np.asarray(on, dtype=bool)
    out = []
    d = np.diff(np.r_[0, (~on).astype(np.int8), 0])        # +1 where an off stretch starts, -1 after it ends
    for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
        out.append([round(float(t_s[a]), 3), round(float(t_s[b - 1]), 3)])
    return out
