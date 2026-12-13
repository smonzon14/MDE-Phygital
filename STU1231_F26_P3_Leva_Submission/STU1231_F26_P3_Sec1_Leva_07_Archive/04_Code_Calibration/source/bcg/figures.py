#!/usr/bin/env python3
"""Figures and numbers for the BCG feasibility write-up (out/report.html, built by report.py).

Every figure is drawn twice, for a light and a dark page (out/fig/<name>_light.png, _dark.png), and the
numbers the report quotes go to out/summary.json.

    .venv/bin/python figures.py         # needs out/inject.json from inject.py
"""
from __future__ import annotations

import json

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402
from scipy import signal  # noqa: E402

import bcglib as B  # noqa: E402

FIG = B.OUT / 'fig'
SHOWCASE = ('T0015', 371.0, 458.0)       # the longest, stillest lying stretch
TIMELINE = 'T0015'

THEMES = {
    'light': dict(surface='#ffffff', ink='#191919', ink2='#666666', grid='#e7e7e7', axis='#c2c2c2',
                  s1='#257de0', s2='#f47230', s3='#00b894', s4='#f2a600', s7='#6a4ce2', wash=0.10,
                  seq=['#ffffff', '#cce3fd', '#84b9f3', '#338ced', '#1b64be', '#0e3d7e']),
    'dark': dict(surface='#191919', ink='#efefef', ink2='#9c9c9c', grid='#303030', axis='#474747',
                 s1='#338ced', s2='#e76624', s3='#00a888', s4='#d28e05', s7='#9887ef', wash=0.16,
                 seq=['#191919', '#0e3d7e', '#1757ac', '#2370cd', '#519ced', '#b6d5f8']),
}


def style(th):
    plt.rcParams.update({
        'figure.facecolor': th['surface'], 'axes.facecolor': th['surface'], 'savefig.facecolor': th['surface'],
        'text.color': th['ink'], 'axes.labelcolor': th['ink2'], 'axes.edgecolor': th['axis'],
        'xtick.color': th['ink2'], 'ytick.color': th['ink2'], 'axes.titlecolor': th['ink'],
        'axes.grid': True, 'grid.color': th['grid'], 'grid.linewidth': 0.7, 'grid.linestyle': '-',
        'axes.spines.top': False, 'axes.spines.right': False, 'axes.linewidth': 0.8,
        'font.family': ['Helvetica Neue', 'Helvetica', 'Arial', 'DejaVu Sans'], 'font.size': 10,
        'axes.titlesize': 11, 'axes.titleweight': 'bold', 'axes.titlelocation': 'left',
        'legend.frameon': False, 'legend.fontsize': 9, 'lines.linewidth': 1.5, 'lines.solid_capstyle': 'round',
    })


def seq_cmap(th):
    return LinearSegmentedColormap.from_list('seq', th['seq'])


def save(fig, name, mode):
    FIG.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG / f'{name}_{mode}.png', dpi=150, bbox_inches='tight')
    plt.close(fig)


def take(prefix):
    return B.load(next(p for p in B.list_takes() if p.name.startswith(prefix)))


# ------------------------------------------------------------------------------------------ analysis pieces

def analyse_segment(td, t0, t1):
    i0, i1 = np.searchsorted(td.t, t0), np.searchsorted(td.t, t1)
    seg = B.Segment(td.take_id, td.subject, int(i0), int(i1), float(td.t[i0]), float(td.t[i1 - 1]), 'lying', 0, 0, 0)
    g, X, fill = B.uniform_chunk(td, i0, i1)
    C = B.clean_cells(X)
    F, pm, lines = B.classify_lines(td, seg, td.P[i0:i1].astype(np.float64), C)
    return dict(seg=seg, g=g, X=X, C=C, F=F, pm=pm, lines=lines, i0=i0, i1=i1)


def row_phases(V, cells):
    """Phase of each row relative to the first usable row (degrees), chained through adjacent-row cross
    products. Rows with no cell overlap with the previous row inherit the median step so the chain goes on;
    rows without usable cells are NaN."""
    steps = np.full(B.ROWS, np.nan)
    for r in range(1, B.ROWS):
        ok = cells[r] & cells[r - 1]
        if ok.sum() >= 2:
            steps[r] = np.degrees(np.angle((V[r] * np.conj(V[r - 1]))[ok].sum()))
    med = np.nanmedian(steps) if np.isfinite(steps).any() else 0.0
    ph = np.zeros(B.ROWS)
    for r in range(1, B.ROWS):
        ph[r] = ph[r - 1] + (steps[r] if np.isfinite(steps[r]) else med)
    ph[~cells.any(1)] = np.nan
    first = np.flatnonzero(np.isfinite(ph))
    return ph - (ph[first[0]] if first.size else 0)


# ------------------------------------------------------------------------------------------ figures

def fig_folding(th, mode, lines_seen):
    """Where a true frequency lands after sampling at 15.4 frames/s."""
    fs = 15.39
    f = np.linspace(0, 66, 4000)
    a = B.fold(f, fs)
    fig, ax = plt.subplots(figsize=(10, 3.8))
    ax.axhspan(*B.HR_BAND, color=th['s1'], alpha=th['wash'] * 1.4, lw=0)
    ax.text(11, 2.5 + 0.12, 'heart-rate band 42-150 bpm', ha='left', va='bottom', color=th['ink2'], fontsize=9)
    ax.axvspan(3, 10, color=th['s4'], alpha=th['wash'], lw=0)
    ax.text(6.5, 8.0, 'BCG beat shape\n(I-J-K waves, 3-10 Hz)', ha='center', va='bottom', fontsize=9, color=th['ink2'])
    ax.plot(f, a, color=th['ink2'], lw=1.2)
    ax.axhline(fs / 2, color=th['axis'], lw=0.8)
    ax.text(11, fs / 2 + 0.12, 'Nyquist 7.7 Hz: anything faster folds back below it', fontsize=9, color=th['ink2'])
    for ft, lab, col in lines_seen:
        y = float(B.fold(ft, fs))
        ax.plot([ft], [y], 'o', ms=8, color=col, mec=th['surface'], mew=2, zorder=5)
        right = ft < 50
        ax.annotate(f'{lab}\n{ft:.1f} Hz, seen at {y:.2f} Hz', (ft, y), xytext=(10 if right else -10, 4),
                    textcoords='offset points', ha='left' if right else 'right', va='bottom', fontsize=9, color=th['ink'])
    ax.set_xlim(0, 66)
    ax.set_ylim(0, 9.6)
    ax.set_xlabel('true frequency (Hz)')
    ax.set_ylabel('frequency in the mat data (Hz)')
    save(fig, 'folding', mode)


def fig_showcase(th, mode, A):
    X, C, F, pm, lines = A['X'], A['C'], A['F'], A['pm'], A['lines']
    m = X.mean(0)
    fig = plt.figure(figsize=(11, 6.6))
    gs = fig.add_gridspec(2, 2, width_ratios=[1, 1.5], height_ratios=[1, 1], hspace=0.45, wspace=0.32)
    ax0 = fig.add_subplot(gs[0, 0])
    im = ax0.imshow(m, aspect='auto', cmap=seq_cmap(th), vmin=0, interpolation='nearest')
    ax0.set_title('Mean pressure (mV)')
    ax0.set_xlabel('column (head end at 1)')
    ax0.set_ylabel('row')
    ax0.grid(False)
    cb = fig.colorbar(im, ax=ax0, fraction=0.04, pad=0.02)
    cb.outline.set_visible(False)
    ax0.text(8, 1.2, 'head', color=th['ink'], fontsize=9, ha='center')
    ax0.text(58, 6.5, 'feet', color=th['ink'], fontsize=9, ha='center')
    ax1 = fig.add_subplot(gs[0, 1])
    ax1.axvspan(*B.HR_BAND, color=th['s1'], alpha=th['wash'], lw=0)
    ax1.semilogy(F, pm, color=th['ink'], lw=1.2)
    for ln in lines:
        col = th['s2'] if ln['verdict'] == 'folded' else th['s1']
        k = np.argmin(np.abs(F - ln['f']))
        ax1.plot(F[k], pm[k], 'o', ms=8, color=col, mec=th['surface'], mew=2, zorder=5)
        lab = (f"{ln['f']:.2f} Hz\nfolded from ~{ln['f_true']:.1f} Hz" if ln['verdict'] == 'folded'
               else f"{ln['f']:.2f} Hz\nslow")
        ax1.annotate(lab, (F[k], pm[k]), xytext=(6, 6), textcoords='offset points', fontsize=8.5, color=th['ink'])
    ax1.set_xlim(0.4, 7.6)
    ax1.set_title('Spectrum: median over the loaded cells')
    ax1.set_xlabel('Hz')
    ax1.set_ylabel('relative power')
    ax1.text(1.6, ax1.get_ylim()[0] * 1.6, 'heart-rate band', ha='center', fontsize=8.5, color=th['ink2'])
    ax1.plot([], [], 'o', ms=7, color=th['s2'], label='folded fast signal (artefact)')
    ax1.plot([], [], 'o', ms=7, color=th['s1'], label='slow signal')
    ax1.legend(loc='upper right')
    # band power map + the strongest line's pattern
    x = signal.detrend(X, axis=0)
    xb = B.bandpass(x.reshape(len(x), -1), 15.39, *B.HR_BAND).reshape(x.shape)
    rel = np.where(C, xb.std(0) / np.maximum(m, 1), np.nan) * 100
    ax2 = fig.add_subplot(gs[1, 0])
    im = ax2.imshow(rel, aspect='auto', cmap=seq_cmap(th), vmin=0, vmax=np.nanpercentile(rel, 98),
                    interpolation='nearest')
    ax2.set_title('Heart-rate-band fluctuation, % of load')
    ax2.set_xlabel('column')
    ax2.set_ylabel('row')
    ax2.grid(False)
    cb = fig.colorbar(im, ax=ax2, fraction=0.04, pad=0.02)
    cb.outline.set_visible(False)
    folded = sorted([ln for ln in lines if ln['verdict'] == 'folded'], key=lambda d: -d['ratio'])
    ax3 = fig.add_subplot(gs[1, 1])
    if folded:
        pats = folded[:2]
        combo = np.full((B.ROWS, B.COLS * 2 + 3), np.nan)
        for j, ln in enumerate(pats):
            p = np.where(C, ln['pattern'], np.nan)
            combo[:, j * (B.COLS + 3): j * (B.COLS + 3) + B.COLS] = p / np.nanmax(p)
        ax3.imshow(combo, aspect='auto', cmap=seq_cmap(th), vmin=0, vmax=1, interpolation='nearest')
        ax3.set_xticks([B.COLS / 2, B.COLS + 3 + B.COLS / 2][:len(pats)])
        ax3.set_xticklabels([f"{ln['f']:.2f} Hz line (~{ln['f_true']:.0f} Hz source)" for ln in pats])
        ax3.set_yticks([])
        ax3.set_title('Where the artefact lines live (relative strength)')
        ax3.grid(False)
        for sp in ax3.spines.values():
            sp.set_visible(False)
    save(fig, 'showcase', mode)


def fig_scan_test(th, mode, A, td):
    """Measured phase steps vs what a slow signal and a folded fast signal would give."""
    lines = sorted(A['lines'], key=lambda d: d['f'])
    C = A['C']
    ref = B.scan_phase_test_norm(td, A['i0'], A['i1'], 0.45, C)   # breathing / posture: certainly mechanical
    items = [(ref, '0.45 Hz  breathing, posture')] + [(ln, f"{ln['f']:.2f} Hz line") for ln in lines]
    wrap = lambda x: (x + 180) % 360 - 180  # noqa: E731
    fig, axes = plt.subplots(1, 2, figsize=(11, 0.9 + 0.75 * len(items)), sharey=True)
    for ax, key, title, mult in ((axes[0], 'row_step', 'Phase step from one row to the next (3.6 ms later)', None),
                                 (axes[1], 'mux_step', 'Phase step across a mux boundary (columns 16|17, 32|33, 48|49)', 15)):
        for y, (ln, lab) in enumerate(items):
            dt = ln['row_dt'] if mult is None else -ln['ch_dt'] * mult
            slow = wrap(360 * ln['f'] * dt)
            ax.plot([slow], [y], 'D', ms=9, color=th['s1'], mec=th['surface'], mew=2, zorder=4,
                    label='expected if slow' if y == 0 else None)
            if ln is not ref and ln['verdict'] == 'folded':
                fold = wrap(ln['f_true_sign'] * 360 * ln['f_true'] * dt)
                ax.plot([fold], [y], 'D', ms=9, color=th['s2'], mec=th['surface'], mew=2, zorder=4,
                        label='expected if folded' if y == len(items) - 1 else None)
                ax.annotate(f"{ln['f_true']:.1f} Hz source", (fold, y), xytext=(0, 9), textcoords='offset points',
                            ha='center', fontsize=8, color=th['ink2'])
            ax.plot([ln[key]], [y], 'o', ms=8, color=th['ink'], mec=th['surface'], mew=2, zorder=5,
                    label='measured' if y == 0 else None)
        ax.axvline(0, color=th['axis'], lw=0.8)
        ax.set_xlim(-180, 180)
        ax.set_xticks([-180, -90, 0, 90, 180])
        ax.set_xlabel('degrees')
        ax.set_title(title, fontsize=10)
        ax.set_ylim(-0.6, len(items) - 0.4)
        ax.grid(axis='y', visible=False)
    axes[0].set_yticks(range(len(items)))
    axes[0].set_yticklabels([lab for _, lab in items])
    h, lab = [], []
    for ax in axes:
        for hh, ll in zip(*ax.get_legend_handles_labels()):
            if ll not in lab:
                h.append(hh)
                lab.append(ll)
    axes[1].legend(h, lab, loc='lower right', fontsize=8)
    save(fig, 'scan_test', mode)


def fig_timeline(th, mode, td):
    P = td.P.astype(np.float64)
    fs = td.fs
    win, hop = int(12 * fs), int(2 * fs)
    mot = B.motion_index(td.P)
    tot = P.sum((1, 2))
    cols, times, still = [], [], []
    F = None
    for a in range(0, len(P) - win, hop):
        seg = P[a:a + win]
        m = seg.mean(0)
        L = (m > B.LOADED_MV) & ~(seg > B.SPIKE_MV).any(0)
        times.append(td.t[a + win // 2])
        q = np.percentile(mot[a:a + win], 90)
        still.append(q < 0.03 and tot[a:a + win].min() > 15000)
        if L.sum() < 20 or tot[a:a + win].min() < 15000:
            cols.append(None)
            continue
        Fw, pw = B.cell_spectrum(seg[:, L], fs, win)
        F = Fw
        cols.append(pw)
    S = np.array([c if c is not None else np.full(len(F), np.nan) for c in cols])
    S[~np.array(still)] = np.nan
    fig, ax = plt.subplots(figsize=(11, 3.8))
    lg = np.log10(S)
    ax.pcolormesh(np.array(times) / 60, F, lg.T, shading='nearest', cmap=seq_cmap(th),
                  vmin=np.nanpercentile(lg, 20), vmax=np.nanpercentile(lg, 99.5))
    ax.axhspan(*B.HR_BAND, color=th['s1'], alpha=0.0)
    for y in B.HR_BAND:
        ax.axhline(y, color=th['ink2'], lw=0.6)
    ax.set_ylim(0.4, 7.6)
    ax.set_xlabel(f'minutes into {td.take_id[:5]}; blank = moving or off the mat')
    ax.set_ylabel('Hz')
    ax.set_title('Spectrum over time, still stretches only (12 s windows)')
    ax.grid(False)
    ax.text(0.2, 2.55, 'heart-rate band', fontsize=8.5, color=th['ink2'], va='bottom')
    x_end = times[-1] / 60
    for y, lab in ((4.17, '~35 Hz vibration, folded'), (1.33, '~60 Hz pickup, folded'),
                   (5.0, 'pickup near 100 Hz, folded')):
        ax.annotate(lab, (x_end, y), xytext=(10, 0), textcoords='offset points', va='center', fontsize=8.5,
                    color=th['ink2'], annotation_clip=False)
    save(fig, 'timeline', mode)


def fig_injection(th, mode, inj):
    res = [r for r in inj['results'] if r['amp'] > 0]
    amps = np.array(inj['amps'])
    est = [('ok_psd', 'median spectrum', th['s1']), ('ok_harm', 'harmonic sum', th['s2']),
           ('ok_coh', 'spatial coherence', th['s3']), ('ok_oracle', 'best case (knows the pattern)', th['s4'])]
    est = [e for e in est if e[0] in res[0]]
    fig, axes = plt.subplots(1, 2, figsize=(11, 3.8), sharey=True)
    for ax, wave, title in zip(axes, ['sharp', 'soft'],
                               ['Sharp textbook beat', 'Mattress-smoothed beat (5 Hz low-pass)']):
        ax.axvspan(0.02, 0.6, color=th['s7'], alpha=th['wash'], lw=0)
        ax.text(0.11, 1.04, 'published BCG force range\n(0.1-4 N, ~0.02-0.6% of body weight)', ha='center',
                va='bottom', fontsize=8, color=th['ink2'])
        for key, lab, col in est:
            rate = [np.mean([r[key] for r in res if r['wave'] == wave and r['amp'] == a]) for a in amps]
            ax.plot(amps * 100, rate, '-o', color=col, lw=2, ms=6, mec=th['surface'], mew=1.5, label=lab)
        ax.set_xscale('log')
        ax.set_xticks([0.01, 0.1, 1, 5])
        ax.set_xticklabels(['0.01%', '0.1%', '1%', '5%'])
        ax.minorticks_off()
        ax.set_ylim(-0.03, 1.25)
        ax.set_yticks([0, 0.25, 0.5, 0.75, 1.0])
        ax.set_yticklabels(['0%', '25%', '50%', '75%', '100%'])
        ax.set_xlabel('heartbeat strength, peak-to-peak % of each cell\'s load')
        ax.set_title(title)
    axes[0].set_ylabel('heart rate recovered (within 3 bpm)')
    h, lab = axes[0].get_legend_handles_labels()
    fig.legend(h, lab, loc='lower center', ncol=4, bbox_to_anchor=(0.5, 1.0))
    save(fig, 'injection', mode)


def fig_track(th, mode, td, segs, rows):
    """What a heart-rate tracker reports from the mat over a whole take (no reference available)."""
    fig, ax = plt.subplots(figsize=(11, 3.6))
    for sg in segs:
        ax.axvspan((sg.t0 + td.t_origin) / 60, (sg.t1 + td.t_origin) / 60, color=th['ink2'], alpha=0.07, lw=0)
    tt = np.array([r['t_s'] for r in rows]) / 60
    ax.plot(tt, [r['bpm_spectrum'] for r in rows], 'o', ms=5, color=th['s1'], mec=th['surface'], mew=1,
            label='median spectrum')
    ax.plot(tt, [r['bpm_harmonic'] for r in rows], 'o', ms=5, color=th['s2'], mec=th['surface'], mew=1,
            label='harmonic sum')
    ax.set_ylim(40, 152)
    ax.set_xlim(0, (td.t[-1] + td.t_origin) / 60)
    ax.set_ylabel('estimated heart rate (bpm)')
    ax.set_xlabel(f'minutes into {td.take_id[:5]}; shaded = still stretches, 20 s windows every 2 s')
    ax.set_title('Heart-rate estimates from the mat alone')
    ax.legend(loc='upper right', ncol=2)
    save(fig, 'track', mode)


# ------------------------------------------------------------------------------------------ main

def main():
    inj = json.loads((B.OUT / 'inject.json').read_text())
    td = take(SHOWCASE[0])
    A = analyse_segment(td, SHOWCASE[1], SHOWCASE[2])
    folded = sorted([ln for ln in A['lines'] if ln['verdict'] == 'folded'], key=lambda d: -d['ratio'])
    import track as TR
    tsegs, trows = TR.track(td)
    for mode, th in THEMES.items():
        style(th)
        seen = [(ln['f_true'], 'vibration?' if ln['f_true'] < 50 else 'electrical pickup', th['s2'])
                for ln in folded[:2]]
        fig_folding(th, mode, seen)
        fig_showcase(th, mode, A)
        fig_scan_test(th, mode, A, td)
        fig_timeline(th, mode, td)
        fig_injection(th, mode, inj)
        fig_track(th, mode, td, tsegs, trows)

    # numbers for the report
    segs = []
    for r in inj['results']:
        if r['amp'] == 0:
            segs.append({k: r.get(k) for k in ('take', 'subject', 't0', 't1', 'cells', 'mask_hz', 'lines',
                                               'est_psd', 'est_harm', 'est_coh')})
    res = [r for r in inj['results'] if r['amp'] > 0]
    det = {}
    for wave in inj['waves']:
        for key in [k for k in ('ok_psd', 'ok_harm', 'ok_coh', 'ok_oracle') if k in res[0]]:
            det[f'{wave}/{key}'] = [float(np.mean([r[key] for r in res if r['wave'] == wave and r['amp'] == a]))
                                    for a in inj['amps']]
    takes = []
    for p in B.list_takes():
        t = B.load(p)
        s = B.find_still_segments(t)
        takes.append(dict(take=t.take_id, subject=t.subject, fs=t.fs, frames=len(t.P),
                          still_lying_s=float(sum(x.duration for x in s if x.posture == 'lying'))))
    B.save_json(dict(showcase=dict(take=td.take_id, t0=A['seg'].t0, t1=A['seg'].t1, cells=int(A['C'].sum()),
                                   lines=[{k: v for k, v in ln.items() if k not in ('pattern', 'V')}
                                          for ln in A['lines']]),
                     segments=segs, detection=det, amps=inj['amps'], takes=takes),
                B.OUT / 'summary.json')
    print('wrote', FIG, 'and', B.OUT / 'summary.json')


if __name__ == '__main__':
    main()
