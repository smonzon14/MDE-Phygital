#!/usr/bin/env python3
"""Heart-rate track from the mat for one take, next to the WHOOP's when the take has hr.csv rows.

For every still stretch (someone on the mat, barely moving, at least --win seconds), the artefact lines are
found and classified once with the scan-timing test (bcglib.classify_lines), then a --win second window
slides along in --hop steps and two estimators give a rate:
  * harmonic: bcglib.hr_harmonic_psd, the one that did best in inject.py;
  * spectrum: bcglib.hr_median_psd.
With a WHOOP in the take, its bpm and its beat-to-beat rate (60000 / RR) are drawn on the same axes and the
mean absolute difference over the still stretches is printed. Writes out/track_<take>.png and .csv.

    .venv/bin/python track.py T0015
    .venv/bin/python track.py T0016 --win 20 --hop 2 --motion 0.03
"""
from __future__ import annotations

import argparse
import csv

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

import bcglib as B  # noqa: E402


def track(td, win=20.0, hop=2.0, motion=0.025):
    rows = []
    segs = [s for s in B.find_still_segments(td, min_s=win, motion_thr=motion)]
    for s in segs:
        try:
            g, X, fill = B.uniform_chunk(td, s.i0, s.i1)
        except ValueError:
            continue
        C = B.clean_cells(X)
        if C.sum() < 30:
            continue
        _, _, lines = B.classify_lines(td, s, td.P[s.i0:s.i1].astype(np.float64), C)
        mask = [ln['f'] for ln in lines if ln['verdict'] == 'folded']
        n, h = int(win * td.fs), max(1, int(hop * td.fs))
        Xc = X.reshape(len(X), -1)[:, C.ravel()]
        for a in range(0, len(g) - n + 1, h):
            fh, sc = B.hr_harmonic_psd(Xc[a:a + n], td.fs, mask)
            fp, rp = B.hr_median_psd(Xc[a:a + n], td.fs, mask)
            rows.append(dict(t_s=float(g[a + n // 2] + td.t_origin), segment=s.label(), posture=s.posture,
                             bpm_harmonic=fh * 60, score_harmonic=sc, bpm_spectrum=fp * 60, ratio_spectrum=rp,
                             masked_hz=';'.join(f'{m:.3f}' for m in mask)))
    return segs, rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('take', help='take folder name or prefix, e.g. T0015')
    ap.add_argument('--win', type=float, default=20.0, help='window length, s (default 20)')
    ap.add_argument('--hop', type=float, default=2.0, help='window step, s (default 2)')
    ap.add_argument('--motion', type=float, default=0.025, help='stillness threshold (motion index, default 0.025)')
    args = ap.parse_args()
    folder = next(p for p in B.list_takes() if p.name.startswith(args.take))
    td = B.load(folder)
    segs, rows = track(td, args.win, args.hop, args.motion)
    B.OUT.mkdir(parents=True, exist_ok=True)
    out_csv = B.OUT / f'track_{td.take_id}.csv'
    with out_csv.open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ['t_s'])
        w.writeheader()
        w.writerows(rows)

    fig, ax = plt.subplots(2, 1, figsize=(12, 6), sharex=True, gridspec_kw={'height_ratios': [1, 2]})
    t_take = td.t + td.t_origin
    ax[0].plot(t_take / 60, td.P.sum((1, 2)) / 1000, color='0.4', lw=0.8)
    for s in segs:
        ax[0].axvspan((s.t0 + td.t_origin) / 60, (s.t1 + td.t_origin) / 60, color='tab:blue', alpha=0.15, lw=0)
    ax[0].set_ylabel('total load (V)')
    ax[0].set_title(f'{td.take_id} ({td.subject}): still stretches shaded')
    if rows:
        tt = np.array([r['t_s'] for r in rows]) / 60
        ax[1].plot(tt, [r['bpm_harmonic'] for r in rows], 'o', ms=4, color='tab:orange', label='mat, harmonic')
        ax[1].plot(tt, [r['bpm_spectrum'] for r in rows], 's', ms=3, color='tab:blue', alpha=0.6, label='mat, spectrum')
    if td.hr is not None:
        ax[1].plot(td.hr['t_s'] / 60, td.hr['bpm'], color='k', lw=1.5, label='WHOOP bpm')
        if td.beats is not None and len(td.beats['rr_ms']):
            ok = ~td.beats['rejected'].astype(bool)
            ax[1].plot(td.beats['t_s'][ok] / 60, 60000 / td.beats['rr_ms'][ok], '.', ms=3, color='0.5',
                       label='WHOOP beat-to-beat')
        if rows:
            ref = np.interp([r['t_s'] for r in rows], td.hr['t_s'], td.hr['bpm'])
            for key in ('bpm_harmonic', 'bpm_spectrum'):
                err = np.abs(np.array([r[key] for r in rows]) - ref)
                print(f'{key}: mean |mat - WHOOP| {err.mean():.1f} bpm, within 5 bpm {np.mean(err <= 5):.0%} '
                      f'of {len(err)} windows')
    else:
        print('no heart-rate rows in this take: nothing to compare against')
    ax[1].set_ylim(40, 150)
    ax[1].set_ylabel('bpm')
    ax[1].set_xlabel('minutes into the take')
    ax[1].legend(loc='upper right', fontsize=8)
    out_png = B.OUT / f'track_{td.take_id}.png'
    fig.tight_layout()
    fig.savefig(out_png, dpi=110)
    print(f'{len(segs)} still stretches, {len(rows)} windows -> {out_png}, {out_csv}')


if __name__ == '__main__':
    main()
