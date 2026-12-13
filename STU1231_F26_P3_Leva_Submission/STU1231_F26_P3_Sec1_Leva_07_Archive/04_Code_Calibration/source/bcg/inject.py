#!/usr/bin/env python3
"""How strong would a heartbeat have to be for this mat to see it?

There is no heart-rate reference for any take, so instead of asking "is this peak the heart?" this asks the
inverse: take real stretches where someone lies still, add a synthetic ballistocardiogram of known rate and
strength, and see whether the heart-rate estimators get the rate back. The smallest strength they recover
is the mat's detection limit, which can then be compared with how strong real BCG forces are.

The synthetic BCG is realistic about everything this setup does to it:
  * a textbook H-I-J-K-L-M beat with beat-to-beat jitter and respiratory sinus arrhythmia, or a "soft"
    version low-passed at 5 Hz the way a mattress smooths it;
  * evaluated at the exact moment each cell was read (row stagger + mux channel stagger), so the 15.4
    frames/s rate folds its 3-10 Hz content exactly as it would fold a real one;
  * added as a fraction of each cell's own load (vertical: every cell pushes the same way; head-foot: the
    head side and foot side push opposite ways, the classic longitudinal BCG), then rounded to whole mV like
    the board's output.

    .venv/bin/python inject.py            # writes out/inject.json
"""
from __future__ import annotations

import argparse
import time

import numpy as np
from scipy import signal

import bcglib as B

AMPS = [1e-4, 2e-4, 5e-4, 1e-3, 2e-3, 5e-3, 1e-2, 2e-2, 5e-2]   # peak-to-peak, fraction of each cell's load
HR_CHOICES = [55.0, 65.0, 72.0, 90.0, 105.0]   # per segment, the first 3 at least 0.1 Hz from any masked line
MODELS = ['vertical', 'head-foot']
WAVES = ['sharp', 'soft']
TOL_HZ = 0.05                      # 3 bpm


def segments():
    out = []
    for name in ('T0014', 'T0015'):
        folder = next(p for p in B.list_takes() if p.name.startswith(name))
        td = B.load(folder)
        for s in B.find_still_segments(td, min_s=25, motion_thr=0.025):
            if s.posture != 'lying':
                continue
            if np.max(np.diff(td.t[s.i0:s.i1])) > 4.5 / td.fs:
                continue
            out.append((td, s))
    return out


def run(seeds=2):
    results = []
    t_start = time.time()
    for td, s in segments():
        X0 = td.P[s.i0:s.i1].astype(np.float64)
        cells = B.clean_cells(X0)
        _, _, lines = B.classify_lines(td, s, X0, cells)
        mask = [ln['f'] for ln in lines if ln['verdict'] == 'folded']
        hrs = [h for h in HR_CHOICES if all(abs(h / 60 - m) > 0.1 for m in mask)][:3]
        idx = np.flatnonzero(cells.ravel())
        t = td.t[s.i0:s.i1]

        tg0, Xu0, _ = B.uniform_arrays(t, X0, td.fs, td.row_offset)
        noise_var = np.maximum(B.bandpass(signal.detrend(Xu0.reshape(len(Xu0), -1)[:, idx], axis=0), td.fs,
                                          *B.HR_BAND).var(0), 0.1)

        def estimate(X, oracle_gain=None):
            tg, Xu, _ = B.uniform_arrays(t, X, td.fs, td.row_offset)
            Xc = Xu.reshape(len(Xu), -1)[:, idx]
            out = [B.hr_median_psd(Xc, td.fs, mask), B.hr_harmonic_psd(Xc, td.fs, mask),
                   B.hr_coherence(Xc, tg, td.fs, mask)]
            if oracle_gain is not None:   # matched filter: expected signal per cell / noise variance
                w = (mean * oracle_gain).ravel()[idx] / noise_var
                out.append(B.hr_oracle(Xc, w / np.abs(w).sum(), td.fs, mask))
            return out
        T = B.cell_read_times(td, s.i0, s.i1)
        mean = X0.mean(0)
        colpos = np.arange(B.COLS)
        cop = (mean.sum(0) * colpos).sum() / mean.sum()
        gains = {'vertical': np.ones((B.ROWS, B.COLS)),
                 'head-foot': np.where(colpos[None, :] < cop, 1.0, -1.0) * np.ones((B.ROWS, 1))}
        base = dict(take=td.take_id, subject=td.subject, t0=s.t0, t1=s.t1, cells=int(cells.sum()),
                    mask_hz=mask, lines=[{k: v for k, v in ln.items() if k not in ('pattern', 'V')} for ln in lines])
        # what the estimators report on the untouched data
        (f1, r1), (f3, r3), (f2, r2) = estimate(X0)
        results.append(dict(base, amp=0.0, model=None, wave=None, hr=None, seed=None,
                            est_psd=f1, ratio_psd=r1, est_harm=f3, score_harm=r3, est_coh=f2, ratio_coh=r2))
        print(f'{s.label()}: real data -> psd {f1 * 60:.1f} bpm (x{r1:.1f}), harmonic {f3 * 60:.1f} bpm, '
              f'coherence {f2 * 60:.1f} bpm (x{r2:.2f}); masked {np.round(mask, 3).tolist()}; test HRs {hrs}', flush=True)
        for wave in WAVES:
            for hr in hrs:
                for seed in range(seeds):
                    rng = np.random.default_rng(1000 * seed + int(hr))
                    y, _ = B.synth_bcg(T.ravel(), hr, rng, soft=(wave == 'soft'))
                    y = y.reshape(T.shape)
                    for model in MODELS:
                        for amp in AMPS:
                            X = np.round(X0 + amp * mean[None] * gains[model][None] * y)
                            (f1, r1), (f3, r3), (f2, r2), (f4, r4) = estimate(X, gains[model])
                            results.append(dict(base, amp=amp, model=model, wave=wave, hr=hr, seed=seed,
                                                est_psd=f1, ratio_psd=r1, est_harm=f3, score_harm=r3,
                                                est_coh=f2, ratio_coh=r2,
                                                ok_psd=bool(abs(f1 - hr / 60) <= TOL_HZ),
                                                ok_harm=bool(abs(f3 - hr / 60) <= TOL_HZ),
                                                ok_coh=bool(abs(f2 - hr / 60) <= TOL_HZ),
                                                est_oracle=f4, ok_oracle=bool(abs(f4 - hr / 60) <= TOL_HZ)))
            print(f'  {wave} done ({time.time() - t_start:.0f} s)', flush=True)
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--seeds', type=int, default=2)
    args = ap.parse_args()
    res = run(args.seeds)
    B.save_json(dict(amps=AMPS, hr_choices=HR_CHOICES, models=MODELS, waves=WAVES, tol_hz=TOL_HZ, results=res),
                B.OUT / 'inject.json')
    inj = [r for r in res if r['amp'] > 0]
    print('\ndetection rate (median-PSD / harmonic / coherence / oracle estimators, all segments) by amplitude:')
    for model in MODELS:
        for wave in WAVES:
            row = []
            for a in AMPS:
                sel = [r for r in inj if r['amp'] == a and r['model'] == model and r['wave'] == wave]
                row.append(f"{a * 100:g}%:{np.mean([r['ok_psd'] for r in sel]):.0%}/"
                           f"{np.mean([r['ok_harm'] for r in sel]):.0%}/{np.mean([r['ok_coh'] for r in sel]):.0%}/"
                           f"{np.mean([r['ok_oracle'] for r in sel]):.0%}")
            print(f'  {model:9s} {wave:5s} ' + '  '.join(row))


if __name__ == '__main__':
    main()
