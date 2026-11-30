"""Is someone in contact with the mat? A gate on the pressure image, used to train, test and predict only
while there is something to see.

Once a person has fully left the mat, the pressure image holds nothing about their pose, so a pose model has
nothing to learn from those frames and no business predicting them. A frame counts as contact when BOTH:

  - at least min_cells cells read over cell_mv (blankets and things on the bed light up a few cells, but
    lightly and few), and
  - the summed pressure reaches min_total_mv, over cells above floor_mv, each capped at clip_mv (a fold short
    reads ~3000 mV in a single cell, which must not count as a body).

Thresholds measured on the 2026-11 takes (13 takes, ~94k frames, people labelled lying / sitting / standing by
the cameras): with the person standing clear of the bed (only blankets on the mat) at most 16 cells read over
100 mV and the capped total stays under 6,000 mV (99th percentile); sitting and lying are far above
(5th percentile: 126 cells / 41,000 mV sitting, 242 cells / 63,000 mV lying).

A sample (a window of frames) is used when ANY frame in its window has contact. Contact ends when the buttocks
lift (hips ~18 cm above their lying height, median of 339 exits); the hips are almost upright (+38 cm) a median
0.33 s later, 0.65 s for 90% of exits. A 9-frame window (~0.55 s) lets the model follow most of that rise
from the last frames of contact, and never asks it about a window with nothing on the mat.
"""
from __future__ import annotations

import numpy as np

DEFAULTS = {'cell_mv': 100.0, 'min_cells': 20, 'floor_mv': 30.0, 'clip_mv': 1500.0, 'min_total_mv': 8000.0}


def settings(cfg):
    """data.contact: {} or missing = the defaults; null / false = no gate (every frame counts)."""
    raw = (cfg.get('data') or {}).get('contact', {})
    if raw is None or raw is False:
        return None
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ValueError(f'data.contact: unknown {", ".join(sorted(unknown))} (known: {", ".join(DEFAULTS)})')
    return dict(DEFAULTS, **raw)


def frame_contact(frames, s):
    """frames (n, rows, cols) mV -> bool (n,). s = settings(); None = all True."""
    frames = np.asarray(frames)
    if s is None:
        return np.ones(len(frames), dtype=bool)
    out = np.empty(len(frames), dtype=bool)
    for k in range(0, len(frames), 4096):                 # chunks: a long take is ~20k frames
        f = frames[k:k + 4096].astype(np.float32)
        cells = (f > s['cell_mv']).sum((1, 2))
        total = np.where(f > s['floor_mv'], np.minimum(f, s['clip_mv']), 0).sum((1, 2))
        out[k:k + 4096] = (cells >= s['min_cells']) & (total >= s['min_total_mv'])
    return out


def window_contact(contact, window, target):
    """bool (n,): the window whose target is frame i holds a frame with contact (same window shape as
    dataset.sample_index; frames outside the take count as no contact)."""
    contact = np.asarray(contact, dtype=bool)
    back = window - 1 if target == 'last' else window // 2
    ahead = 0 if target == 'last' else window - 1 - window // 2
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
