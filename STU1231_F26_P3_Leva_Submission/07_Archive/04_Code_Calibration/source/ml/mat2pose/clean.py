"""Cleanup and input encoding of mat windows (applied per sample, after augmentation).

Spikes. When the mat folds onto itself a row conductor can touch a column conductor directly, bypassing the
piezoresistive fabric. That cell then reads close to the ADC ceiling: ~3.3 V x 4.7k / (4.7k + 270 ohm) = 3.1 V
less any contact resistance. In the 2026-11-25 takes, body pressure stays under ~1000 mV (99.9th percentile)
while these cells read 3000-3080 mV, in 4-9% of frames, usually one cell, lasting a median 2 frames
(75% under 8, longest 157). At a spike's onset the rest of its COLUMN drops to ~0 (median ratio 0.00, against
1.0 for random cells): while other rows are read, the shorted row is held low and drags the column with it.
The rest of its ROW drops too (median 0.02); a plain short doesn't explain that one (the crease may lift that
strip of mat), but it is in the data. So a spike makes its whole row and column unreliable, not just one cell.

Options (cfg['clean']):
  floor_mv         cells below are 0. 20 by default: the board sends cells under 20 mV as 0 over Bluetooth, so
                   this makes USB and Bluetooth takes look alike.
  spike_mv         a cell at or above this is a suspected short (default 1500, between the two populations).
  spikes           keep (default: the model learns to ignore them, helped by the mask) | clip | zero | median
                   (3x3 median of the non-spike neighbours).
  spike_mask       none | cells | lines (default: the spike's row and column too) -> one extra input channel
                   per frame, 1 where readings are suspect.
  transform        linear (mV / saturation) | sqrt | conductance (V / (Vdd - V): proportional to the cell's
                   conductance if it were alone on its column; see the crosstalk note in README.md).

Crosstalk (not modelled yet): every pressed cell on a column also connects that column to the rows that are
held low, in parallel with the 4.7k pulldown, so a cell reads less when others on its column are pressed. The
dashboard's Decouple mode solves this network; a decoupled input is a natural later option here.
"""
from __future__ import annotations

import numpy as np

DEFAULTS = {'floor_mv': 20.0, 'spike_mv': 1500.0, 'spikes': 'keep', 'spike_mask': 'lines', 'transform': 'linear'}


def settings(cfg):
    return dict(DEFAULTS, **(cfg.get('clean') or {}))


def suspect_mask(x, spike_mv, mode):
    """(M, R, C) float32 mask: 1 at suspected shorts ('cells'), plus their whole row and column ('lines')."""
    spikes = x >= spike_mv
    if mode == 'none':
        return None
    if mode == 'cells':
        return spikes.astype(np.float32)
    rows = spikes.any(axis=2, keepdims=True)
    cols = spikes.any(axis=1, keepdims=True)
    return (rows | cols).astype(np.float32)


def _median_fill(frame, bad):
    out = frame.copy()
    R, C = frame.shape
    for r, c in zip(*np.nonzero(bad)):
        r0, r1, c0, c1 = max(0, r - 1), min(R, r + 2), max(0, c - 1), min(C, c + 2)
        nb = frame[r0:r1, c0:c1][~bad[r0:r1, c0:c1]]
        out[r, c] = np.median(nb) if nb.size else 0.0
    return out


def encode(x, s, saturation_mv, circuit):
    """Window in mV (M, R, C) -> model input (channels, R, C) float32: the frames, then (if enabled) the
    suspect masks. x is not modified."""
    x = np.asarray(x, dtype=np.float32).copy()
    x[x < s['floor_mv']] = 0.0
    mask = suspect_mask(x, s['spike_mv'], s['spike_mask'])
    spikes = x >= s['spike_mv']
    if spikes.any() and s['spikes'] != 'keep':
        if s['spikes'] == 'clip':
            np.minimum(x, s['spike_mv'], out=x)
        elif s['spikes'] == 'zero':
            x[spikes] = 0.0
        elif s['spikes'] == 'median':
            for k in range(len(x)):
                if spikes[k].any():
                    x[k] = _median_fill(x[k], spikes[k])
        else:
            raise ValueError(f"clean.spikes: unknown mode {s['spikes']!r}")
    t = s['transform']
    if t == 'linear':
        x = x / saturation_mv
    elif t == 'sqrt':
        x = np.sqrt(np.clip(x / saturation_mv, 0, None))
    elif t == 'conductance':
        vdd = circuit['row_drive_v'] * 1000.0
        v = np.clip(x, 0, 0.98 * vdd)
        x = v / (vdd - v)
    else:
        raise ValueError(f'clean.transform: unknown {t!r}')
    return np.concatenate([x, mask]) if mask is not None else x


def channels(window, s):
    return window * (2 if s['spike_mask'] != 'none' else 1)
