#!/usr/bin/env python3
"""Build out/report.html from out/summary.json, out/inject.json and the figures in out/fig/.

    .venv/bin/python report.py
"""
from __future__ import annotations

import html
import json

import numpy as np

import bcglib as B

CSS = r"""
<style>
/* Layout: one reading column (~70ch) with full-width figure cards; summary first, evidence after. */
:root {
  --bg: #f7f9fb; --fg: #15191e; --muted: #59626d; --rule: #dfe4ea; --surface: #ffffff;
  --accent: #1f6fc9; --artefact: #c4521c; --artefact-bg: #fdeee6; --slow-bg: #e7f0fb;
  --font-head: "IBM Plex Sans Condensed", "Helvetica Neue", Arial, sans-serif;
  --font-body: "IBM Plex Sans", "Helvetica Neue", Arial, sans-serif;
  --font-mono: "IBM Plex Mono", ui-monospace, Menlo, monospace;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --bg: #0f1114; --fg: #e8ecf0; --muted: #9aa3ad; --rule: #2a2f36; --surface: #191919;
  --accent: #5aa2f0; --artefact: #f0874f; --artefact-bg: #3a2216; --slow-bg: #15263a; color-scheme: dark; } }
:root[data-theme="dark"] {
  --bg: #0f1114; --fg: #e8ecf0; --muted: #9aa3ad; --rule: #2a2f36; --surface: #191919;
  --accent: #5aa2f0; --artefact: #f0874f; --artefact-bg: #3a2216; --slow-bg: #15263a; color-scheme: dark; }
body { background: var(--bg); color: var(--fg); font-family: var(--font-body); font-size: 16px; line-height: 1.6;
  padding-left: max(16px, env(safe-area-inset-left, 0px)); padding-right: max(16px, env(safe-area-inset-right, 0px));
  padding-block: 32px 64px; }
main { max-width: 980px; margin: 0 auto; display: flex; flex-direction: column; gap: 40px; }
.prose { max-width: 70ch; }
h1, h2, h3 { font-family: var(--font-head); text-wrap: balance; margin: 0; line-height: 1.2; }
h1 { font-size: 2.1rem; font-weight: 600; letter-spacing: -0.01em; }
h2 { font-size: 1.45rem; font-weight: 600; }
h3 { font-size: 1.1rem; font-weight: 600; }
p { margin: 0; }
section { display: flex; flex-direction: column; gap: 14px; }
.eyebrow { font-family: var(--font-mono); font-size: 0.78rem; letter-spacing: 0.06em; text-transform: uppercase; color: var(--muted); }
.lede { font-size: 1.08rem; color: var(--fg); }
.verdict { border-top: 3px solid var(--fg); padding-top: 18px; display: grid; gap: 14px; }
.facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 16px; }
.fact { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.fact .num { font-family: var(--font-mono); font-size: 1.5rem; font-weight: 500; }
.fact .lab { color: var(--muted); font-size: 0.92rem; }
figure { margin: 0; background: var(--surface); border: 1px solid var(--rule); border-radius: 6px; padding: 12px;
  display: flex; flex-direction: column; gap: 8px; }
figure img { width: 100%; height: auto; display: block; }
figcaption { color: var(--muted); font-size: 0.9rem; max-width: 80ch; }
.dk { display: none !important; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) .lt { display: none !important; }
  :root:not([data-theme="light"]) .dk { display: block !important; } }
:root[data-theme="dark"] .lt { display: none !important; }
:root[data-theme="dark"] .dk { display: block !important; }
.tablewrap { overflow-x: auto; border: 1px solid var(--rule); border-radius: 6px; background: var(--surface); }
table { border-collapse: collapse; width: 100%; font-size: 0.9rem; }
th, td { text-align: left; padding: 8px 12px; border-bottom: 1px solid var(--rule); vertical-align: top; }
th { font-weight: 600; color: var(--muted); font-size: 0.8rem; letter-spacing: 0.03em; text-transform: uppercase; }
tr:last-child td { border-bottom: none; }
td.num, th.num { text-align: right; font-family: var(--font-mono); font-variant-numeric: tabular-nums; white-space: nowrap; }
.chip { display: inline-block; font-family: var(--font-mono); font-size: 0.78rem; padding: 1px 7px; border-radius: 4px; white-space: nowrap; }
.chip.art { background: var(--artefact-bg); color: var(--artefact); }
.chip.slow { background: var(--slow-bg); color: var(--accent); }
ol.recs { margin: 0; padding-left: 1.3em; display: flex; flex-direction: column; gap: 10px; max-width: 75ch; }
ol.recs li::marker { font-family: var(--font-mono); color: var(--muted); }
code { font-family: var(--font-mono); font-size: 0.88em; background: var(--slow-bg); padding: 0 4px; border-radius: 3px; }
pre { font-family: var(--font-mono); font-size: 0.85rem; background: var(--surface); border: 1px solid var(--rule);
  border-radius: 6px; padding: 12px; overflow-x: auto; margin: 0; }
a { color: var(--accent); }
.muted { color: var(--muted); }
@media (max-width: 520px) { h1 { font-size: 1.7rem; } body { font-size: 15px; } }
</style>
"""


def fig(name, caption, alt):
    return (f'<figure><img class="lt" src="fig/{name}_light.png" alt="{html.escape(alt)}">'
            f'<img class="dk" src="fig/{name}_dark.png" alt="{html.escape(alt)}">'
            f'<figcaption>{caption}</figcaption></figure>')


def pct(x):
    return f'{x * 100:.0f}%'


def main():
    S = json.loads((B.OUT / 'summary.json').read_text())
    inj = json.loads((B.OUT / 'inject.json').read_text())
    amps = S['amps']
    det = S['detection']
    sc = S['showcase']
    still = sorted(S['takes'], key=lambda d: -d['still_lying_s'])
    total_still = sum(t['still_lying_s'] for t in S['takes'])
    # The page is meant to be shared, so subjects appear as letters, in order of first appearance.
    alias = {}
    for t in S['takes']:
        alias.setdefault(t['subject'], f'Subject {chr(65 + len(alias))}')
    n_subjects = len(alias)
    by_subject = {}
    for t in S['takes']:
        by_subject[t['subject']] = by_subject.get(t['subject'], 0) + t['still_lying_s']
    fs_lo = min(t['fs'] for t in S['takes'])
    fs_hi = max(t['fs'] for t in S['takes'])
    fs_med = float(np.median([t['fs'] for t in S['takes']]))

    # first amplitude where an estimator reaches 50 %
    def first50(key):
        out = []
        for wave in ('sharp', 'soft'):
            rates = det.get(f'{wave}/{key}')
            if not rates:
                out.append(None)
                continue
            hit = [a for a, r in zip(amps, rates) if r >= 0.5]
            out.append(hit[0] if hit else None)
        return out

    def fmt_amp(a):
        return 'not reached' if a is None else f'{a * 100:g}%'

    # segment table
    seg_rows = []
    for sg in S['segments']:
        chips = []
        for ln in sg['lines']:
            if ln['verdict'] == 'folded':
                chips.append(f'<span class="chip art">{ln["f"]:.2f} Hz &larr; {ln["f_true"]:.1f} Hz</span>')
            else:
                chips.append(f'<span class="chip slow">{ln["f"]:.2f} Hz slow</span>')
        seg_rows.append(
            f'<tr><td>{html.escape(sg["take"][:5])}</td><td>{html.escape(alias.get(sg["subject"], "?"))}</td>'
            f'<td class="num">{sg["t0"]:.0f}&ndash;{sg["t1"]:.0f}</td><td class="num">{sg["t1"] - sg["t0"]:.0f}</td>'
            f'<td class="num">{sg["cells"]}</td><td>{" ".join(chips) or "&ndash;"}</td>'
            f'<td class="num">{sg["est_psd"] * 60:.0f}</td><td class="num">{sg["est_harm"] * 60:.0f}</td>'
            f'<td class="num">{sg["est_coh"] * 60:.0f}</td></tr>')

    # detection table
    est_names = [('ok_psd', 'Median spectrum'), ('ok_harm', 'Harmonic sum'), ('ok_coh', 'Spatial coherence'),
                 ('ok_oracle', 'Best case: knows the pattern')]
    est_names = [e for e in est_names if f'sharp/{e[0]}' in det]
    det_head = ''.join(f'<th class="num">{a * 100:g}%</th>' for a in amps)
    det_rows = []
    for key, lab in est_names:
        for wave in ('sharp', 'soft'):
            cells = ''.join(f'<td class="num">{pct(r)}</td>' for r in det[f'{wave}/{key}'])
            det_rows.append(f'<tr><td>{lab}</td><td>{wave}</td>{cells}</tr>')
    harm50 = first50('ok_harm')
    orac50 = first50('ok_oracle') if 'sharp/ok_oracle' in det else [None, None]
    n_runs = len([r for r in inj['results'] if r['amp'] > 0])

    folded = sorted([ln for ln in sc['lines'] if ln['verdict'] == 'folded'], key=lambda d: d['f'])
    l60 = next((ln for ln in folded if ln['f_true'] > 50), None)
    l35 = next((ln for ln in folded if ln['f_true'] < 50), None)

    est_ranges = dict(psd=[sg['est_psd'] * 60 for sg in S['segments']],
                      harm=[sg['est_harm'] * 60 for sg in S['segments']],
                      coh=[sg['est_coh'] * 60 for sg in S['segments']])

    body = f"""<title>Mat BCG Feasibility</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans+Condensed:wght@600&family=IBM+Plex+Sans:wght@400;600&display=swap">
{CSS}
<main>
<header class="verdict">
  <span class="eyebrow">18 &times; 64 pressure mat &middot; ballistocardiography check &middot; {len(S['takes'])} takes, no heart-rate reference</span>
  <h1>Can the mat see a heartbeat?</h1>
  <p class="lede prose">Not in the recordings we have. Every peak in the heart-rate band traces back to
  electrical pickup or building vibration that the mat's {fs_med:.1f} frames/s rate folds down into that band.
  When synthetic heartbeats were added to the real data, the best detector needed each cell's load to swing by
  about {fmt_amp(harm50[1])} before it found the rate, while published BCG forces are around 0.02&ndash;0.6% of body
  weight. Whether a heartbeat is there at all can only be settled by one take with a heart-rate strap on.</p>
  <div class="facts">
    <div class="fact"><span class="num">{fs_lo:.1f}&ndash;{fs_hi:.1f} fps</span><span class="lab">mat frame rate: nothing above {fs_med / 2:.1f} Hz is seen directly; faster signals fold back</span></div>
    <div class="fact"><span class="num">{total_still / 60:.1f} min</span><span class="lab">of lying-still data across all takes, all from one of the {n_subjects} subjects ({html.escape(alias[max(by_subject, key=by_subject.get)])})</span></div>
    <div class="fact"><span class="num">{'%.2f Hz' % l60['f'] if l60 else '&ndash;'}</span><span class="lab">electrical pickup near 60 Hz folds to here: {('%.0f bpm' % (l60['f'] * 60)) if l60 else ''}, a plausible resting heart rate</span></div>
    <div class="fact"><span class="num">{fmt_amp(harm50[1])}</span><span class="lab">load swing the best blind detector needs for a 50% hit rate (mattress-smoothed beat)</span></div>
  </div>
</header>

<section>
  <span class="eyebrow">1 &middot; What the mat can sample</span>
  <h2>Every cell is a snapshot, once every 65 ms</h2>
  <p class="prose">The board reads row 1 to row 18, one every 3.6 ms, and within a row the four muxes step through
  their 16 channels about 0.21 ms apart. Each cell is a 4-sample average lasting roughly 50 &micro;s, taken once per
  frame. Nothing filters out faster signals first, so 60 Hz pickup, motor vibration and the sharp 3&ndash;10 Hz
  I-J-K waves of a real BCG beat all land somewhere between 0 and {fs_med / 2:.1f} Hz. The heart-rate fundamental
  (0.7&ndash;2.5 Hz) is slow enough to pass, but very little of a beat's energy sits there.</p>
  {fig('folding', 'Folding at 15.4 frames/s. Any true frequency (x) shows up in the mat data at its folded position (y). The two dots are the sources found in the data below.', 'Sawtooth folding diagram from true frequency to observed frequency')}
</section>

<section>
  <span class="eyebrow">2 &middot; What is in the data</span>
  <h2>Two sharp lines, both artefacts</h2>
  <p class="prose">The stillest lying stretch is {sc['take'][:5]} {sc['t0']:.0f}&ndash;{sc['t1']:.0f} s
  ({sc['cells']} loaded cells). Its spectrum has two narrow lines and otherwise a smooth background that falls with
  frequency. One line sits at {l60['f']:.2f} Hz ({l60['f'] * 60:.0f} bpm), right where a resting heart rate could be,
  and the other at {l35['f']:.2f} Hz. Neither shows up on the empty mat. Both cover the whole body
  contact, not the chest, and both hold the same frequency for minutes and across takes, which a heart rate doesn't.</p>
  {fig('showcase', f"{sc['take'][:5]} {sc['t0']:.0f}&ndash;{sc['t1']:.0f} s. Top left: mean pressure, head at column 1. Top right: per-cell spectrum, normalised and then the median over cells. Bottom left: how much each cell moves in the heart-rate band, as a percentage of its load; the brightest cells sit on the contact edges, where small shifts matter most. Bottom right: where each artefact line's energy lies.", 'Pressure map, spectrum with two marked lines, band-fluctuation map and line patterns')}
  {fig('timeline', 'The whole of T0015 (21 min), still stretches only. The 4.2 Hz and 1.3 Hz lines run through every lying stretch. In the sitting stretch near minute 20 the same pickup is much stronger and brings a family of other folded lines with it.', 'Spectrogram of T0015 still stretches with constant artefact lines')}
</section>

<section>
  <span class="eyebrow">3 &middot; How the artefacts were identified</span>
  <h2>The scan order works as a second clock</h2>
  <p class="prose">A real slow signal, such as breathing or a heartbeat, is effectively the same on row 1 and on row 2
  read 3.6 ms later, so its phase barely changes from row to row. A 60 Hz signal turns 77&deg; in those 3.6 ms. The
  column order gives a second check: across a mux boundary (columns 16&rarr;17, 32&rarr;33, 48&rarr;49) the read time
  jumps back by 15 channels. Fitting both steps gives each line's true frequency with no reference signal:
  {l60['f']:.2f} Hz comes from about {l60['f_true']:.1f} Hz, likely pickup through the body (it is strongest when
  sitting), and {l35['f']:.2f} Hz from about {l35['f_true']:.1f} Hz, possibly a fan or pump coupling through the bed.
  The pickup's exact frequency is a little above the grid's 60.00 Hz, so its source may not be the mains itself.</p>
  {fig('scan_test', 'Phase steps measured across all loaded cells (black) against what a slow signal (blue) and the best-fitting folded source (orange) would give. Breathing and posture changes at 0.45 Hz behave as slow signals. Both lines match folded sources on both tests.', 'Dot plot of measured versus predicted phase steps')}
</section>

<section>
  <span class="eyebrow">4 &middot; What a heart-rate estimator reports anyway</span>
  <h2>Estimates scatter; the three methods disagree</h2>
  <p class="prose">With the artefact lines masked out, three estimators ran on every still lying stretch. They don't
  agree with each other, and their answers hug the edges of the band (median spectrum
  {min(est_ranges['psd']):.0f}&ndash;{max(est_ranges['psd']):.0f} bpm, where the low-frequency background rises) or
  jump around (harmonic sum {min(est_ranges['harm']):.0f}&ndash;{max(est_ranges['harm']):.0f} bpm). That is what
  noise looks like. A real heartbeat would give one slowly drifting value from every method.</p>
  {fig('track', 'Sliding 20 s windows through T0015. A detectable heartbeat would trace a smooth line here.', 'Scatter of heart-rate estimates over time with no consistent track')}
  <div class="tablewrap"><table>
    <thead><tr><th>Take</th><th>Subject</th><th class="num">Seconds</th><th class="num">Length</th><th class="num">Cells</th>
    <th>Lines found (seen &larr; true source)</th><th class="num">Spectrum bpm</th><th class="num">Harmonic bpm</th><th class="num">Coherence bpm</th></tr></thead>
    <tbody>{''.join(seg_rows)}</tbody></table></div>
</section>

<section>
  <span class="eyebrow">5 &middot; How strong would a heartbeat need to be?</span>
  <h2>Detection limit from synthetic heartbeats</h2>
  <p class="prose">With no reference, the question was turned around. Synthetic BCG beats of known rate and size
  were added to the real still stretches ({n_runs} runs: 5 stretches, 2 beat shapes, 2 body patterns, 3 rates, 2 random
  seeds, 9 sizes). The beats had realistic beat-to-beat variation and breathing modulation, and each one was evaluated
  at the exact moment each cell was read, then rounded to whole mV the way the board does. The size is the beat's
  peak-to-peak swing as a share of each cell's own load. A hit means the rate came back within 3 bpm.</p>
  {fig('injection', f"Share of runs where the rate came back, against beat size. Purple band: published BCG force amplitudes (0.1&ndash;4 N, about 0.02&ndash;0.6% of a 65 kg body's weight). The harmonic estimator reaches 50% at {fmt_amp(harm50[0])} (sharp beat) and {fmt_amp(harm50[1])} (smoothed beat); the best case, which is given the true pattern, at {fmt_amp(orac50[0])} and {fmt_amp(orac50[1])}.", 'Detection rate versus heartbeat strength for four estimators')}
  <div class="tablewrap"><table>
    <thead><tr><th>Estimator</th><th>Beat</th>{det_head}</tr></thead>
    <tbody>{''.join(det_rows)}</tbody></table></div>
  <p class="prose muted">A whole-body force as a share of body weight and a single cell's pressure swing are not the
  same quantity: a heartbeat could move pressure around under the body more than it changes the total. Read the
  comparison as orders of magnitude. It says the mat would need the stronger end of real BCG to show up, with every
  cell working together.</p>
</section>

<section>
  <span class="eyebrow">6 &middot; What would make it possible</span>
  <h2>Next steps, cheapest first</h2>
  <ol class="recs">
    <li><b>One reference take.</b> Someone lies still on their back for 5 minutes wearing the WHOOP or a chest
    strap; the capture already logs <code>hr.csv</code> with beat-to-beat intervals. Then run
    <code>track.py &lt;take&gt;</code> to see the mat's estimate next to the strap's. This settles whether anything is
    there at all. Also record 2 minutes of the empty mat as a noise reference.</li>
    <li><b>Kill the body-coupled pickup.</b> A grounded conductive layer (conductive fabric tied to circuit ground)
    between the cover and the sensor should remove the 60 Hz line. Find what runs at about 35 Hz near the bed
    (HVAC, a pump, a fan) and move it or isolate the bed from it.</li>
    <li><b>A BCG mode in firmware.</b> Scan only the 5&ndash;6 rows under the torso to get roughly 45&ndash;50
    frames/s, enough to see the I-J-K waves instead of folding them; average more ADC samples per cell; and set the
    frame period to a whole number of mains cycles so any leftover 60 Hz lands at 0 Hz instead of in the heart-rate
    band.</li>
    <li><b>Keep the scan-timing test.</b> <code>bcglib.classify_lines</code> recognises folded artefacts automatically
    and works on any take, so it is worth running whatever the frame rate.</li>
  </ol>
</section>

<section>
  <span class="eyebrow">Files</span>
  <h2>Rerun it</h2>
  <p class="prose">Everything lives in <code>bcg/</code> in the repo, with its own virtual environment. It reads take
  folders through <code>tools/cineremote_sync/load_take.py</code> and changes no existing code.</p>
  <pre>cd bcg
python3 -m venv .venv &amp;&amp; .venv/bin/pip install numpy scipy matplotlib
.venv/bin/python inject.py      # detection-limit runs  -> out/inject.json
.venv/bin/python figures.py     # figures + numbers     -> out/fig/, out/summary.json
.venv/bin/python report.py      # this page             -> out/report.html
.venv/bin/python track.py T0016 # heart-rate track for one take, vs the WHOOP if it has hr.csv</pre>
</section>
</main>
"""
    (B.OUT / 'report.html').write_text(body)
    print('wrote', B.OUT / 'report.html')


if __name__ == '__main__':
    main()
