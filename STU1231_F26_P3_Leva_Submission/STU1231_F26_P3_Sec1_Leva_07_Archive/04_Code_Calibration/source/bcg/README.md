# bcg: can the mat see a heartbeat?

An exploration of ballistocardiography (BCG) on the 18 x 64 pressure mat: heart rate from the tiny body
movements each heartbeat causes, measured while someone lies on the mat. Standalone. It reads take folders
through `tools/cineremote_sync/load_take.py` (imported, never modified) and changes no existing code.

**Short answer (2026-11-29): not in the recordings we have.** The full write-up with figures is
`out/report.html` (rebuilt by `report.py`).

- The mat takes one frame every ~65 ms (15.3-15.4 frames/s). Each cell is a ~50 us snapshot with no
  filtering before it, so anything faster than 7.7 Hz folds back into 0-7.7 Hz.
- Only one subject lies still for long (~6 minutes across T0014/T0015, all the same person). The others are moving most of
  the time.
- Every sharp line in the heart-rate band is a folded artefact. Electrical pickup near 60.3 Hz lands at
  1.25-1.38 Hz (75-83 bpm), exactly where a resting heart rate would be, and is much stronger when sitting.
  A ~35 Hz vibration lands at 4.13-4.18 Hz. Neither appears on the empty mat.
- The scan order identifies them with no reference: rows are read 3.6 ms apart and mux channels 0.21 ms
  apart, so a folded fast signal shows phase steps between rows and at mux boundaries that a real slow signal
  (breathing, heartbeat) can't have. See `bcglib.scan_phase_test_norm` / `classify_lines`.
- Synthetic heartbeats added to the real still stretches (`inject.py`) are found only once they swing each
  cell's load by ~1% (best blind estimator, 50% hit rate) or ~0.5% (an oracle that knows the spatial
  pattern). Published BCG forces are 0.1-4 N, about 0.02-0.6% of body weight, so at best the strongest real
  beats would be borderline.

## Next steps

1. Record one reference take: lie still on your back for 5 min wearing the WHOOP or a chest strap (the
   capture logs `hr.csv` with RR intervals), plus 2 min of the empty mat. Then `track.py <take>` plots the mat's
   estimate against the strap.
2. Add a grounded conductive layer under the cover to remove the body-coupled 60 Hz pickup. Find the ~35 Hz
   source near the bed.
3. Firmware BCG mode (not done here): scan only the 5-6 torso rows (~45-50 frames/s), average more ADC samples
   per cell, and make the frame period a whole number of mains cycles so leftover 60 Hz folds to 0 Hz.

## Files

| file | what it does |
|---|---|
| `bcglib.py` | loading, still-stretch finder, uniform grid with row-stagger correction, glitchy-cell filter, spectra, scan-timing line classifier, three heart-rate estimators plus an oracle, synthetic BCG generator |
| `inject.py` | detection-limit runs: synthetic BCG at known rates/sizes added to real still stretches -> `out/inject.json` |
| `figures.py` | figures (light + dark) and numbers -> `out/fig/`, `out/summary.json` |
| `report.py` | `out/report.html` from the above |
| `track.py` | heart-rate track for one take, against the WHOOP when the take has `hr.csv` -> `out/track_<take>.png/.csv` |

## Run

```bash
cd bcg
python3 -m venv .venv && .venv/bin/pip install numpy scipy matplotlib
.venv/bin/python inject.py      # ~2 min
.venv/bin/python figures.py
.venv/bin/python report.py
.venv/bin/python track.py T0015
```

`out/` and `.venv/` are git-ignored (see `bcg/.gitignore`). The out/ files hold derived data from the takes,
which are themselves private.
