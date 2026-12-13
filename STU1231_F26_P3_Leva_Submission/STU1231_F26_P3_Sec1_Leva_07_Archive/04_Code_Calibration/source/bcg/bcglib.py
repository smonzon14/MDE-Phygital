"""Shared helpers for the ballistocardiogram (BCG) exploration.

Reads take folders through tools/cineremote_sync/load_take.py (imported, never modified), finds stretches where
someone lies still on the mat, puts each one on a uniform time grid, and provides the spectral tools the
analysis scripts use.

Mat facts this relies on (see docs/session_format.md):
  * 18 rows (across the bed, 2.5 cm) x 64 columns (along the bed, 2.5 cm); column 1 is at the head end.
  * One frame about every 65 ms (~15.4 frames/s), so nothing above ~7.7 Hz can be seen.
  * Rows are read one after another across the ~64 ms scan: row r is read at
    t_sample + (r + 0.5) * scan / 18. That stagger is what lets us tell a real slow signal (same phase on every
    row) from electrical interference near 60 Hz that the frame rate folds down into the heart-rate band
    (phase jumps ~77 degrees from row to row).
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy import signal

REPO = Path(__file__).resolve().parent.parent
CAPTURE = REPO / 'tools' / 'cineremote_sync'
SESSIONS = CAPTURE / 'sessions'
OUT = Path(__file__).resolve().parent / 'out'

if str(CAPTURE) not in sys.path:
    sys.path.insert(0, str(CAPTURE))
from load_take import load_take  # noqa: E402  (read-only use of the capture tools)

ROWS, COLS = 18, 64
CELL_CM = 2.5
SPIKE_MV = 1500          # fold-short spikes reach ~3000 mV; body pressure p99.9 is ~1000 mV
LOADED_MV = 80           # a cell counts as "under the body" above this mean level
HR_BAND = (0.7, 2.5)     # 42-150 bpm
MAINS_HZ = 60.0


# --------------------------------------------------------------------------------------------- loading

@dataclass
class TakeData:
    take_id: str
    subject: str | None
    folder: Path
    P: np.ndarray            # (n, 18, 64) float32 mV, arrival order
    t: np.ndarray            # (n,) float64 s, scan start of each frame (take clock)
    scan: np.ndarray         # (n,) float64 s, scan duration
    seq: np.ndarray | None   # board frame number (None on old takes)
    quality: str
    t_origin: float = 0.0    # take-clock seconds of frame 0 (t = take clock - t_origin)
    hr: dict | None = None   # load_take's hr table (WHOOP notifications) when the take has one
    beats: dict | None = None
    fs: float = field(init=False)

    def __post_init__(self):
        self.fs = 1.0 / float(np.median(np.diff(self.t)))

    @property
    def row_offset(self) -> np.ndarray:
        """(18,) seconds after t at which each row is read (middle of its share of the scan)."""
        return (np.arange(ROWS) + 0.5) / ROWS * float(np.median(self.scan))


def list_takes():
    return sorted(p for p in SESSIONS.glob('T*') if (p / 'take.json').exists())


def load(folder) -> TakeData:
    folder = Path(folder)
    if not folder.is_absolute() and not folder.exists():
        folder = SESSIONS / folder
    tk = load_take(folder)
    t = (tk.t_sample_ns - tk.t_sample_ns[0]).astype(np.float64) / 1e9
    scan = tk.scan_ns.astype(np.float64) / 1e9
    seq = None if tk.board_seq is None else tk.board_seq.astype(np.int64)
    order = np.argsort(t, kind='stable')
    return TakeData(take_id=tk.take_id, subject=tk.manifest.get('subject'), folder=folder,
                    P=tk.pressure[order].astype(np.float32), t=t[order], scan=scan[order],
                    seq=None if seq is None else seq[order],
                    quality=(tk.manifest.get('mat_time') or {}).get('quality', '?'),
                    t_origin=float(tk.t_sample_ns[0]) / 1e9,
                    hr=tk.hr if tk.hr is not None and len(tk.hr.get('t_ns', [])) else None,
                    beats=tk.beats if tk.beats is not None and len(tk.beats.get('t_ns', [])) else None)


# --------------------------------------------------------------------------------------------- stillness

def motion_index(P: np.ndarray) -> np.ndarray:
    """Frame-to-frame change relative to the load: sum|dP| / sum P. ~0.003-0.01 lying still, >0.05 moving."""
    tot = P.sum((1, 2))
    d = np.abs(np.diff(P, axis=0)).sum((1, 2)) / np.maximum(tot[1:], 1.0)
    return np.r_[d[:1], d]


def contact_extent(P: np.ndarray, thr=50) -> np.ndarray:
    """How many columns (along the bed) the contact spans, per frame."""
    on = (P > thr).any(1)                         # (n, 64)
    first = np.where(on.any(1), on.argmax(1), 0)
    last = np.where(on.any(1), COLS - 1 - on[:, ::-1].argmax(1), 0)
    return np.where(on.any(1), last - first + 1, 0)


@dataclass
class Segment:
    take_id: str
    subject: str | None
    i0: int                  # first frame (index into TakeData arrays)
    i1: int                  # one past the last frame
    t0: float
    t1: float
    posture: str             # 'lying' or 'sitting'
    motion_p90: float
    load_mv: float
    extent_cols: float

    @property
    def duration(self):
        return self.t1 - self.t0

    def label(self):
        return f'{self.take_id[:5]} {self.t0:.0f}-{self.t1:.0f}s {self.posture}'


def find_still_segments(td: TakeData, min_s=20.0, motion_thr=0.02, trim_s=1.5, empty_mv=15000,
                        lying_cols=40) -> list[Segment]:
    """Stretches where someone is on the mat and barely moving (motion index, smoothed over 1 s, below
    motion_thr), at least min_s long after trimming trim_s off each end. Split at Bluetooth gaps > 1 s."""
    P = td.P
    mot = motion_index(P)
    k = max(1, int(round(td.fs)))
    mot_s = np.convolve(mot, np.ones(k) / k, mode='same')
    tot = P.sum((1, 2))
    ok = (mot_s < motion_thr) & (tot > empty_mv)
    gap = np.r_[False, np.diff(td.t) > 1.0]
    segs = []
    i = 0
    n = len(P)
    while i < n:
        if not ok[i]:
            i += 1
            continue
        j = i + 1
        while j < n and ok[j] and not gap[j]:
            j += 1
        a = np.searchsorted(td.t, td.t[i] + trim_s)
        b = np.searchsorted(td.t, td.t[j - 1] - trim_s)
        if b > a and td.t[b - 1] - td.t[a] >= min_s:
            ext = float(np.median(contact_extent(P[a:b])))
            segs.append(Segment(td.take_id, td.subject, int(a), int(b), float(td.t[a]), float(td.t[b - 1]),
                                'lying' if ext >= lying_cols else 'sitting',
                                float(np.percentile(mot[a:b], 90)), float(np.median(tot[a:b])), ext))
        i = j
    return segs


# --------------------------------------------------------------------------------------------- uniform grid

def uniform_arrays(t: np.ndarray, X: np.ndarray, fs: float, row_offset: np.ndarray, max_gap_frames=3):
    """Put frames X (times t = scan starts) on a uniform grid at fs, shifting every row to the grid with its
    own read time (row_offset, removes the 0-60 ms row stagger). Gaps of up to max_gap_frames missing frames
    are linearly interpolated; a longer gap raises ValueError. Returns (t_grid, X_grid, filled_fraction)."""
    X = np.asarray(X, dtype=np.float64)
    dt = 1.0 / fs
    if len(t) < 2 or np.max(np.diff(t)) > (max_gap_frames + 1.5) * dt:
        raise ValueError('gap too long')
    grid = np.arange(t[0] + row_offset[-1], t[-1], dt)
    out = np.empty((len(grid), ROWS, COLS))
    for r in range(ROWS):
        tr = t + row_offset[r]
        idx = np.clip(np.searchsorted(tr, grid), 1, len(tr) - 1)
        w = ((grid - tr[idx - 1]) / (tr[idx] - tr[idx - 1]))[:, None]
        out[:, r, :] = X[idx - 1, r, :] * (1 - w) + X[idx, r, :] * w
    j = np.clip(np.searchsorted(t, grid), 1, len(t) - 1)
    near = np.minimum(np.abs(grid - t[j - 1]), np.abs(t[j] - grid))
    return grid, out, float(np.mean(near > 0.75 * dt))


def uniform_chunk(td: TakeData, i0: int, i1: int, max_gap_frames=3, correct_rows=True):
    """uniform_arrays on frames i0:i1 of a take (correct_rows=False keeps every row on the frame clock)."""
    offs = td.row_offset if correct_rows else np.zeros(ROWS)
    return uniform_arrays(td.t[i0:i1], td.P[i0:i1], td.fs, offs, max_gap_frames)


def clean_cells(X: np.ndarray, loaded_mv=LOADED_MV):
    """Mask of cells usable for BCG in a still segment: loaded, never spiking (fold shorts), not stuck, and
    without one-frame jumps (an intermittent contact, e.g. T0015 r14 c59 flips between ~880 and ~100 mV)."""
    m = X.mean(0)
    spiky = (X > SPIKE_MV).any(0)
    flat = X.std(0) < 0.3
    jumpy = np.abs(np.diff(X, axis=0)).max(0) > 0.3 * m + 30
    return (m > loaded_mv) & ~spiky & ~flat & ~jumpy


# --------------------------------------------------------------------------------------------- spectra

def mains_aliases(fs: float, harmonics=4, mains=MAINS_HZ):
    """Where mains interference (and its harmonics) lands after sampling at fs."""
    out = []
    for k in range(1, harmonics + 1):
        f = k * mains
        a = abs(((f / fs) + 0.5) % 1.0 - 0.5) * fs
        out.append(a)
    return np.array(out)


def bandpass(x, fs, lo, hi, order=2, axis=0):
    b, a = signal.butter(order, [lo, hi], btype='band', fs=fs)
    return signal.filtfilt(b, a, x, axis=axis)


def cell_spectrum(Xc: np.ndarray, fs: float, nperseg: int, norm_band=(0.6, 7.0)):
    """Median over cells of each cell's PSD normalised to unit power in norm_band. Xc: (m, cells).
    Normalising per cell stops a handful of high-pressure cells from dominating; the median is robust to
    cells with their own artefacts."""
    x = signal.detrend(Xc, axis=0)
    fr, p = signal.welch(x, fs=fs, nperseg=min(nperseg, len(x)), axis=0)
    band = (fr > norm_band[0]) & (fr < norm_band[1])
    p = p / np.maximum(p[band].sum(0, keepdims=True), 1e-12)
    return fr, np.median(p, 1)


def row_phase_test(td: TakeData, i0: int, i1: int, f: float, cells: np.ndarray):
    """Is a spectral line at f a real slow signal or something faster folded down by the frame rate?
    Demodulates every cell at f on the frame clock and measures the phase step between adjacent rows.
    A true f-Hz signal steps 360*f*row_dt (~2 deg); interference near 60 Hz steps ~+/-77 deg.
    Returns (step_deg, coherence 0..1, expected_true_deg, expected_mains_deg)."""
    t = td.t[i0:i1]
    X = signal.detrend(td.P[i0:i1].astype(np.float64), axis=0)
    Z = (X * np.exp(-2j * np.pi * f * t)[:, None, None]).sum(0)
    pair = cells[1:] & cells[:-1]
    cross = (Z[1:] * np.conj(Z[:-1]))[pair]
    if cross.size == 0:
        return np.nan, 0.0, np.nan, np.nan
    s = cross.sum()
    row_dt = float(np.median(td.scan[i0:i1])) / ROWS
    wrap = lambda a: (a + 180.0) % 360.0 - 180.0  # noqa: E731
    return (float(np.degrees(np.angle(s))), float(np.abs(s) / np.abs(cross).sum()),
            float(wrap(360 * f * row_dt)), float(abs(wrap(360 * MAINS_HZ * row_dt))))


MUX_CHANNELS = 16
CH_DT_FRACTION = (1 - 130e-6 / 3.578e-3) / MUX_CHANNELS   # one mux channel step as a fraction of a row


def scan_phase_test(td: TakeData, i0: int, i1: int, f: float, cells: np.ndarray, sub_s=10.0):
    """Classify a spectral line at f from the scan's own timing (no reference needed).

    The firmware reads row after row (~3.58 ms apart) and, within a row, mux channel after channel (~0.21 ms
    apart; column c = mux*16 + channel). The line's spatial pattern (top eigenvector of the cells' cross-spectrum
    at f, from sub_s-long sub-windows) carries those read-time differences as phase steps of 360 * f_true * dt:
      * a real slow signal (heartbeat, breathing, movement) steps ~0 deg between rows and between columns;
      * a fast signal folded down by the 15.4 frames/s rate (60 Hz pickup, a 35 Hz vibration) steps by tens
        of degrees between rows, and its column step jumps at every mux boundary (15->16, 31->32, 47->48).
    Returns the measured steps with their coherence (0..1), the eigenvector's share of the power at f, the
    most likely true frequency among k*fs +/- f (k = 0..8), and a verdict 'slow' / 'folded'."""
    t = td.t[i0:i1]
    X = signal.detrend(td.P[i0:i1].astype(np.float64), axis=0)
    n = int(sub_s * td.fs)
    hop = max(1, n // 2)
    w = np.hanning(n)
    idx = np.flatnonzero(cells.ravel())
    Xf = X.reshape(len(X), -1)[:, idx]
    Zk = []
    for a in range(0, len(X) - n + 1, hop):
        e = np.exp(-2j * np.pi * f * t[a:a + n]) * w
        Zk.append(e @ Xf[a:a + n])
    Zk = np.array(Zk)
    if len(Zk) < 2:
        Zk = (np.exp(-2j * np.pi * f * t) @ Xf)[None]
    _, S, Vh = np.linalg.svd(Zk, full_matrices=False)
    share = float(S[0] ** 2 / (S ** 2).sum())
    V = np.zeros(ROWS * COLS, complex)
    V[idx] = Vh[0]
    V = V.reshape(ROWS, COLS)
    row_dt = float(np.median(td.scan[i0:i1])) / ROWS
    ch_dt = row_dt * CH_DT_FRACTION
    pair = cells[1:] & cells[:-1]
    rc = (V[1:] * np.conj(V[:-1]))[pair]
    within, across = [], []
    for c in range(COLS - 1):
        ok = cells[:, c] & cells[:, c + 1]
        cr = (V[:, c + 1] * np.conj(V[:, c]))[ok]
        (across if c % MUX_CHANNELS == MUX_CHANNELS - 1 else within).extend(cr.tolist())
    within, across = np.array(within), np.array(across)

    def step(v):
        if v.size == 0:
            return np.nan, 0.0
        s = v.sum()
        return float(np.degrees(np.angle(s))), float(np.abs(s) / np.abs(v).sum())

    row_step, row_coh = step(rc)
    col_step, col_coh = step(within)
    mux_step, mux_coh = step(across)
    wrap = lambda a: (a + 180.0) % 360.0 - 180.0  # noqa: E731
    best = None
    for k in range(0, 9):
        for sign in (+1, -1):
            if k == 0 and sign == -1:
                continue
            ft = k * td.fs + f if sign > 0 else k * td.fs - f
            if ft <= 0:
                continue
            # the line at +f is the +f_true image (sign +1) or the -f_true image (sign -1)
            pred = (wrap(sign * 360 * ft * row_dt), wrap(sign * 360 * ft * ch_dt),
                    wrap(-sign * 360 * ft * ch_dt * (MUX_CHANNELS - 1)))
            err = sum(coh * abs(wrap(meas - p)) for meas, coh, p in
                      ((row_step, row_coh, pred[0]), (col_step, col_coh, pred[1]), (mux_step, mux_coh, pred[2]))
                      if np.isfinite(meas))
            if best is None or err < best[0]:
                best = (err, ft)
    folded = (abs(row_step) > 20 and row_coh > 0.3) or (np.isfinite(mux_step) and abs(mux_step) > 25 and mux_coh > 0.5)
    return dict(f=float(f), share=share, row_step=row_step, row_coh=row_coh, col_step=col_step, col_coh=col_coh,
                mux_step=mux_step, mux_coh=mux_coh, f_true=float(best[1]) if best else float('nan'),
                verdict='folded' if folded else 'slow', pattern=np.abs(V))


def fine_cell_spectrum(Xc: np.ndarray, fs: float, nfft=8192, norm_band=(0.6, 7.0)):
    """Like cell_spectrum but one Hann-windowed, zero-padded FFT of the whole stretch (finer peak positions)."""
    x = signal.detrend(Xc, axis=0) * np.hanning(len(Xc))[:, None]
    F = np.fft.rfftfreq(nfft, 1 / fs)
    p = np.abs(np.fft.rfft(x, n=nfft, axis=0)) ** 2
    band = (F > norm_band[0]) & (F < norm_band[1])
    p /= np.maximum(p[band].sum(0, keepdims=True), 1e-20)
    return F, np.median(p, 1)


def find_lines(F, pm, lo=0.6, hi=None, min_ratio=1.8, width_hz=0.4):
    """Narrow peaks standing min_ratio above a running-median baseline (width_hz wide)."""
    hi = hi if hi is not None else F[-1] - 0.05
    df = F[1] - F[0]
    k = max(3, int(width_hz / df) | 1)
    base = np.exp(signal.medfilt(np.log(pm + 1e-20), k))
    ratio = pm / base
    sel = (F > lo) & (F < hi)
    pk, _ = signal.find_peaks(np.where(sel, ratio, 0), height=min_ratio, distance=max(1, int(0.08 / df)))
    return [(float(F[i]), float(ratio[i])) for i in pk]


def refine_peak(fr, p, f0, half=0.05):
    sel = np.abs(fr - f0) <= half
    if not sel.any():
        return f0
    k = np.flatnonzero(sel)[np.argmax(p[sel])]
    if 0 < k < len(p) - 1:   # parabolic interpolation on log power
        a, b, c = np.log(p[k - 1:k + 2] + 1e-20)
        d = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
        return float(fr[k] + d * (fr[1] - fr[0]))
    return float(fr[k])


def save_json(obj, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, default=float))


# --------------------------------------------------------------------------------------------- line masking

def classify_lines(td: TakeData, seg, X, cells, min_ratio=1.8):
    """Find narrow lines in a still segment and classify each one with the scan-timing test, with every cell
    band-passed around the line and scaled to unit variance so each cell gets one equal vote (otherwise the
    few heaviest cells, e.g. the head, and their slow movements decide the answer)."""
    F, pm = fine_cell_spectrum(X[:, cells], td.fs)
    out = []
    for f, ratio in find_lines(F, pm, min_ratio=min_ratio):
        r = scan_phase_test_norm(td, seg.i0, seg.i1, f, cells)
        r['ratio'] = ratio
        out.append(r)
    return F, pm, out


def scan_phase_test_norm(td: TakeData, i0: int, i1: int, f: float, cells: np.ndarray, sub_s=20.0):
    """scan_phase_test with per-cell band-pass (f +/- 0.4 Hz) and unit variance (see classify_lines)."""
    P = td.P
    t = td.t[i0:i1]
    idx = np.flatnonzero(cells.ravel())
    Xf = signal.detrend(P[i0:i1].reshape(i1 - i0, -1)[:, idx].astype(np.float64), axis=0)
    Xf = bandpass(Xf, td.fs, max(0.3, f - 0.4), min(td.fs / 2 - 0.05, f + 0.4))
    Xf /= np.maximum(Xf.std(0), 1e-9)
    n = min(int(sub_s * td.fs), len(t))
    hop = max(1, n // 2)
    w = np.hanning(n)
    Zk = np.array([(np.exp(-2j * np.pi * f * t[a:a + n]) * w) @ Xf[a:a + n]
                   for a in range(0, len(t) - n + 1, hop)])
    _, S, Vh = np.linalg.svd(Zk, full_matrices=False)
    V = np.zeros(ROWS * COLS, complex)
    V[idx] = Vh[0]
    V = V.reshape(ROWS, COLS)
    row_dt = float(np.median(td.scan[i0:i1])) / ROWS
    ch_dt = row_dt * CH_DT_FRACTION

    def step(v):
        v = np.asarray(v)
        if v.size == 0:
            return float('nan'), 0.0
        s = v.sum()
        return float(np.degrees(np.angle(s))), float(np.abs(s) / np.abs(v).sum())

    pair = cells[1:] & cells[:-1]
    row_step, row_coh = step((V[1:] * np.conj(V[:-1]))[pair])
    within, across = [], []
    for c in range(COLS - 1):
        ok = cells[:, c] & cells[:, c + 1]
        cr = (V[:, c + 1] * np.conj(V[:, c]))[ok]
        (across if c % MUX_CHANNELS == MUX_CHANNELS - 1 else within).extend(cr.tolist())
    col_step, col_coh = step(within)
    mux_step, mux_coh = step(across)
    # per-row phase (relative to the row-weighted mean) for plotting
    row_phase = []
    for r in range(ROWS):
        v = V[r][cells[r]]
        row_phase.append(np.nan if v.size == 0 else v.sum())
    wrap = lambda a: (a + 180.0) % 360.0 - 180.0  # noqa: E731
    best = None
    for k in range(0, 9):
        for sign in (+1, -1):
            if k == 0 and sign == -1:
                continue
            ft = k * td.fs + f if sign > 0 else k * td.fs - f
            if ft <= 0:
                continue
            pred = (wrap(sign * 360 * ft * row_dt), wrap(sign * 360 * ft * ch_dt),
                    wrap(-sign * 360 * ft * ch_dt * (MUX_CHANNELS - 1)))
            err = sum(coh * abs(wrap(meas - p)) for meas, coh, p in
                      ((row_step, row_coh, pred[0]), (col_step, col_coh, pred[1]), (mux_step, mux_coh, pred[2]))
                      if np.isfinite(meas))
            if best is None or err < best[0]:
                best = (err, ft, sign)
    folded = (abs(row_step) > 20 and row_coh > 0.3) or (np.isfinite(mux_step) and abs(mux_step) > 25 and mux_coh > 0.5)
    return dict(f=float(f), share=float(S[0] ** 2 / (S ** 2).sum()), row_step=row_step, row_coh=row_coh,
                col_step=col_step, col_coh=col_coh, mux_step=mux_step, mux_coh=mux_coh,
                f_true=float(best[1]), f_true_sign=int(best[2]), row_dt=row_dt, ch_dt=ch_dt,
                verdict='folded' if folded else 'slow', pattern=np.abs(V), V=V)


# --------------------------------------------------------------------------------------------- HR estimators

def _masked_band(F, lo, hi, mask_hz, half=0.07):
    sel = (F >= lo) & (F <= hi)
    for m in mask_hz:
        sel &= np.abs(F - m) > half
    return sel


def hr_median_psd(Xc: np.ndarray, fs: float, mask_hz=(), band=HR_BAND):
    """Estimator 1 (polarity-blind): the peak of the median, per-cell-normalised spectrum in the HR band,
    ignoring +/-0.07 Hz around known artefact lines. Returns (f_hz, peak / band median)."""
    F, pm = fine_cell_spectrum(Xc, fs)
    sel = _masked_band(F, band[0], band[1], mask_hz)
    k = np.flatnonzero(sel)[np.argmax(pm[sel])]
    return float(F[k]), float(pm[k] / np.median(pm[sel]))


def fold(f, fs):
    """Where a frequency f lands after sampling at fs."""
    return np.abs(((np.asarray(f) / fs) + 0.5) % 1.0 - 0.5) * fs


def hr_harmonic_psd(Xc: np.ndarray, fs: float, mask_hz=(), band=HR_BAND, harmonics=4, step=0.005):
    """Estimator 3 (polarity-blind, harmonic-aware): a BCG beat is sharp, so most of its energy sits in
    harmonics 2-6 of the heart rate, folded by the frame rate. Scores each candidate rate f by the mean
    log-ratio (power over a running-median baseline) at fold(h*f), h = 1..harmonics, skipping harmonics
    that land on a masked artefact line. Returns (f_hz, score)."""
    F, pm = fine_cell_spectrum(Xc, fs)
    df = F[1] - F[0]
    k = max(3, int(0.6 / df) | 1)
    lr = np.log(pm + 1e-20) - signal.medfilt(np.log(pm + 1e-20), k)
    cand = np.arange(band[0], band[1] + step / 2, step)
    score = np.full(len(cand), -np.inf)
    for i, f in enumerate(cand):
        if any(abs(f - m) <= 0.07 for m in mask_hz):
            continue
        vals = []
        for h in range(1, harmonics + 1):
            fh = float(fold(h * f, fs))
            if fh < 0.5 or any(abs(fh - m) <= 0.07 for m in mask_hz):
                continue
            vals.append(np.interp(fh, F, lr))
        if vals:
            score[i] = np.mean(vals)
    j = int(np.argmax(score))
    return float(cand[j]), float(score[j])


def hr_oracle(Xc: np.ndarray, weights: np.ndarray, fs: float, mask_hz=(), band=HR_BAND, harmonics=4):
    """Best case: combine the cells with weights that match the (known) spatial pattern of the injected
    heartbeat, then run the harmonic-sum estimator on that single channel. Real data never offers this
    (nobody knows the true pattern), so it shows how much a smarter algorithm could at most gain."""
    y = signal.detrend(Xc, axis=0) @ weights
    return hr_harmonic_psd(y[:, None], fs, mask_hz, band, harmonics)


def coherence_spectrum(Xc: np.ndarray, t: np.ndarray, fs: float, freqs: np.ndarray, sub_s=15.0):
    """Share of the cross-cell power at each frequency carried by one spatial pattern (top singular value
    of the sub-window x cell matrix of Fourier coefficients). Cells are z-scored first. A source common to
    many cells (heartbeat, breathing, interference) pushes it up; independent sensor noise does not."""
    x = signal.detrend(Xc, axis=0)
    x = bandpass(x, fs, 0.4, min(7.5, fs / 2 - 0.1))
    x /= np.maximum(x.std(0), 1e-9)
    n = min(int(sub_s * fs), len(x))
    hop = max(1, n // 4)
    w = np.hanning(n)
    starts = list(range(0, len(x) - n + 1, hop))
    E = np.exp(-2j * np.pi * freqs[:, None] * np.arange(n)[None, :] / fs) * w[None, :]   # (nf, n)
    Z = np.stack([E @ x[a:a + n] for a in starts], 1)                                     # (nf, K, cells)
    share = np.empty(len(freqs))
    for i in range(len(freqs)):
        s = np.linalg.svd(Z[i], compute_uv=False)
        share[i] = s[0] ** 2 / (s ** 2).sum()
    return share


def hr_coherence(Xc: np.ndarray, t: np.ndarray, fs: float, mask_hz=(), band=HR_BAND, step=0.01):
    """Estimator 2 (spatially coherent): the peak of coherence_spectrum in the HR band, lines masked."""
    freqs = np.arange(band[0], band[1] + step / 2, step)
    sh = coherence_spectrum(Xc, t, fs, freqs)
    sel = _masked_band(freqs, band[0], band[1], mask_hz)
    k = np.flatnonzero(sel)[np.argmax(sh[sel])]
    return float(freqs[k]), float(sh[k] / np.median(sh[sel]))


# --------------------------------------------------------------------------------------------- synthetic BCG

# One heartbeat of a textbook head-to-foot BCG (H I J K L M waves), seconds after the R peak: (time, amplitude,
# width). Peak-to-peak is normalised to 1 below.
BCG_WAVES = [(0.08, 0.25, 0.020), (0.15, -0.55, 0.020), (0.21, 1.00, 0.022),
             (0.28, -0.75, 0.025), (0.36, 0.35, 0.030), (0.44, -0.20, 0.030)]


def bcg_beat(tau, soft=False):
    y = sum(a * np.exp(-0.5 * ((tau - c) / w) ** 2) for c, a, w in BCG_WAVES)
    return y


def synth_bcg(t_eval: np.ndarray, hr_bpm: float, rng, hrv=0.04, resp_hz=0.25, rsa=0.03, soft=False):
    """BCG force (peak-to-peak 1) evaluated at arbitrary times. Beat times have random beat-to-beat jitter
    (hrv, fraction of RR) and respiratory sinus arrhythmia (rsa). soft=True passes it through a mattress-like
    2nd-order low-pass at 5 Hz (more energy near the heart-rate fundamental)."""
    t0, t1 = t_eval.min() - 2, t_eval.max() + 1
    rr0 = 60.0 / hr_bpm
    beats = [t0 + rng.uniform(0, rr0)]
    ph = rng.uniform(0, 2 * np.pi)
    while beats[-1] < t1:
        rr = rr0 * (1 + rsa * np.sin(2 * np.pi * resp_hz * beats[-1] + ph) + hrv * rng.standard_normal())
        beats.append(beats[-1] + rr)
    beats = np.array(beats)
    if not soft:
        y = np.zeros_like(t_eval, dtype=np.float64)
        for b in beats:
            tau = t_eval - b
            m = (tau > 0) & (tau < 0.7)
            y[m] += bcg_beat(tau[m])
        return y / 1.75, beats
    # soft: render finely, filter, then interpolate
    fine_fs = 500.0
    tf = np.arange(t0, t1, 1 / fine_fs)
    yf = np.zeros_like(tf)
    for b in beats:
        tau = tf - b
        m = (tau > 0) & (tau < 0.7)
        yf[m] += bcg_beat(tau[m])
    bb, aa = signal.butter(2, 5.0, fs=fine_fs)
    yf = signal.lfilter(bb, aa, yf)
    yf /= max(np.ptp(yf[len(yf) // 4:]), 1e-9)
    return np.interp(t_eval, tf, yf), beats


def cell_read_times(td: TakeData, i0: int, i1: int) -> np.ndarray:
    """(frames, 18, 64) seconds: when each cell of each frame was read (row stagger + mux channel stagger)."""
    t = td.t[i0:i1]
    scan = td.scan[i0:i1]
    row_dt = scan / ROWS
    r = np.arange(ROWS)[None, :, None]
    ch = (np.arange(COLS) % MUX_CHANNELS)[None, None, :]
    return (t[:, None, None] + row_dt[:, None, None] * r + 100e-6
            + row_dt[:, None, None] * CH_DT_FRACTION * (ch + 0.5))
