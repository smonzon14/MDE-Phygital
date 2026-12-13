#!/usr/bin/env python3
"""Figures for Leva's Empirical Summary, drawn from 07_Archive/05_Empirical_Data only.

    python make_figures.py --data ../../05_Empirical_Data --out ../../05_Empirical_Data/figures

fig01 reads figures/fig01_frames.csv: the four frames it draws, cut from full take folders (the format of
05_Empirical_Data/takes, written by build_take_dataset.py). Three of them come from takes that are not in takes/, so
the extract is kept next to the figure. To cut it again from a folder holding those takes:

    python make_figures.py --data ../../05_Empirical_Data --out ../../05_Empirical_Data/figures --fig01-takes TAKES

Needs numpy and matplotlib (opencv-python for fig06). Writes each figure as .svg (for the PDF) and .png (300 dpi):
  fig01_mat_vs_skeleton   what the mat sees: pressure under four postures, camera skeleton drawn on top
  fig02_posture_agreement posture from the mat model vs the cameras, held-out people
  fig03_movements_found   camera-labelled movements the mat model also found, held-out people
  fig04_joint_error       3D joint error per held-out person and per joint
  fig05_standup_trace     one stand-up: trunk tilt, hip height and mat load, with its clinical phases
  fig06_live_page.jpg     a frame of the Live page replay (clips/03_left_the_bed_full_sequence_id207.mp4)
"""
import argparse
import csv
import json
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import patheffects as pe
from matplotlib.colors import LinearSegmentedColormap

# ---- design tokens (Leva brand on the reference chart chrome)
INK, INK2 = '#191919', '#666666'
GRID, AXIS = '#e7e7e7', '#c2c2c2'
SERIES = '#6A86E3'       # Leva periwinkle, categorical slot 1
ACCENT = '#DF8E78'       # Leva salmon, slot 2
MUTED = '#c4c4c4'        # de-emphasis gray
NAVY = '#153968'
SEQ = ['#f4f5f8', '#cce3fd', '#9dc8f7', '#6aabf1', '#338ced', '#2370cd', '#1757ac', '#0e3d7e']
plt.rcParams.update({
    'font.family': 'sans-serif',
    'font.sans-serif': ['Helvetica Neue', 'Helvetica', 'Arial', 'DejaVu Sans'],
    'font.size': 8, 'axes.titlesize': 8.5, 'axes.labelsize': 8, 'xtick.labelsize': 7.5, 'ytick.labelsize': 7.5,
    'text.color': INK, 'axes.labelcolor': INK2, 'xtick.color': INK2, 'ytick.color': INK,
    'axes.edgecolor': AXIS, 'axes.linewidth': 0.75, 'svg.fonttype': 'none',
    'figure.dpi': 100, 'savefig.dpi': 300, 'savefig.bbox': 'tight', 'savefig.pad_inches': 0.04,
})

JOINTS = ['nose', 'left_shoulder', 'right_shoulder', 'left_elbow', 'right_elbow', 'left_wrist', 'right_wrist',
          'left_hip', 'right_hip', 'left_knee', 'right_knee', 'left_ankle', 'right_ankle', 'left_heel', 'right_heel',
          'left_foot_index', 'right_foot_index']
BONES = [('left_shoulder', 'right_shoulder'), ('left_hip', 'right_hip'), ('left_shoulder', 'left_hip'),
         ('right_shoulder', 'right_hip'), ('left_shoulder', 'left_elbow'), ('left_elbow', 'left_wrist'),
         ('right_shoulder', 'right_elbow'), ('right_elbow', 'right_wrist'), ('left_hip', 'left_knee'),
         ('left_knee', 'left_ankle'), ('right_hip', 'right_knee'), ('right_knee', 'right_ankle'),
         ('left_ankle', 'left_heel'), ('left_heel', 'left_foot_index'), ('right_ankle', 'right_heel'),
         ('right_heel', 'right_foot_index')]
PRETTY = {'back': 'Lying on back', 'left side': 'Lying on left side', 'right side': 'Lying on right side',
          'stomach': 'Lying on stomach', 'reclined': 'Reclined', 'sitting in bed': 'Sitting up in bed',
          'sitting at edge': 'Sitting at the edge', 'standing': 'Standing (hands or legs on the mat)'}
MOVES = {'sit_up': 'Sit-up', 'sit_down': 'Sit back down', 'stand_up': 'Stand-up', 'lie_down': 'Lie down',
         'edge_sit': 'Sitting at the edge (bout)', 'turn': 'Turn in bed', 'rise_attempt': 'Rise attempt',
         'sit_up_attempt': 'Sit-up attempt'}


def save(fig, out, name):
    fig.savefig(out / f'{name}.svg')
    fig.savefig(out / f'{name}.png')
    plt.close(fig)


def clean_axes(ax, grid_axis='x'):
    for s in ('top', 'right', 'left'):
        ax.spines[s].set_visible(False)
    ax.spines['bottom'].set_color(AXIS)
    ax.tick_params(axis='y', length=0, pad=4)
    ax.tick_params(axis='x', length=0, pad=3)
    ax.set_axisbelow(True)
    ax.grid(axis=grid_axis, color=GRID, linewidth=0.75)


def hbars(ax, values, color, thickness_pt=7.5):
    """Horizontal bars with a rounded data end and a square end at the baseline (two overlaid lines)."""
    colors = color if isinstance(color, list) else [color] * len(values)
    fig = ax.figure
    fig.canvas.draw()
    x0, x1 = ax.get_xlim()
    pts_per_unit = ax.get_window_extent().width / fig.dpi * 72 / (x1 - x0)
    r = thickness_pt / 2 / pts_per_unit                     # round end lands exactly at the value
    for i, (v, c) in enumerate(zip(values, colors)):
        if v <= 2 * r:
            ax.plot([0, v], [i, i], color=c, linewidth=thickness_pt, solid_capstyle='butt', zorder=3)
            continue
        # square body to v - r, then a rounded end: a round-capped stroke of the full thickness ending at v
        ax.plot([0, v - r], [i, i], color=c, linewidth=thickness_pt, solid_capstyle='butt', zorder=3)
        ax.plot([v - r, v - r], [i, i], color=c, linewidth=thickness_pt, solid_capstyle='round', zorder=3)
    return r


def ref_line(ax, x, label, y_top):
    ax.axvline(x, color=INK2, linewidth=1.1, linestyle=(0, (4, 3)), zorder=4)
    ax.text(x, y_top, label, ha='center', va='bottom', fontsize=7, color=INK2)


def read_csv(p):
    with open(p, newline='') as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- fig01: what the mat sees
# The frame drawn for each posture. Lying on back: the middle of S04's longest back-lying bout in takes/T0013.
# The other three: among all full-skeleton frames of that posture on the mat in 17 takes (every exported take that
# could be placed in the mat frame),
# the one the cameras reconstructed most cleanly. Ranked by bone lengths closest to that person's median, joints
# steady over +-4 frames, and the skeleton's torso over the pressure; for sitting, the trunk within 30-40 degrees
# of upright, legs along the mat (sitting up) or knees past the edge (at the edge). Then checked by eye.
FIG01_PICKS = [
    ('back', 'Lying on back', 'T0013_20261129_165206_S04', 54),
    ('left side', 'Lying on left side', 'T0018_20261130_141332_S07', 6868),
    ('sitting in bed', 'Sitting up in bed', 'T0019_20261130_142922_S08', 1484),
    ('sitting at edge', 'Sitting at the edge', 'T0008_20261129_144948_S04', 7955),
]


def extract_fig01(takes, out_csv):
    """Write the FIG01_PICKS frames (pressure and skeleton) from full take folders to one small CSV."""
    rows = []
    for posture, _, take, frame in FIG01_PICKS:
        d = takes / take
        with open(d / 'mat_frames.csv', newline='') as f:
            mat = next(r for r in csv.DictReader(f) if int(r['frame']) == frame)
        with open(d / 'skeleton_3d.csv', newline='') as f:
            sk = next(r for r in csv.DictReader(f) if int(r['frame']) == frame)
        if sk['posture'] != posture or int(sk['n_joints']) != 17:
            raise SystemExit(f'{take} frame {frame}: {sk["posture"]}, {sk["n_joints"]} joints')
        row = {'posture': posture, 'take': take, 'frame': frame, 't_s': mat['t_s']}
        row.update({k: v for k, v in sk.items() if k.endswith(('_x', '_y', '_z'))})
        row.update({k: v for k, v in mat.items() if k.startswith('r') and k[1:3].isdigit()})
        rows.append(row)
    with open(out_csv, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def fig01(data, out):
    src = read_csv(out / 'fig01_frames.csv')
    by_posture = {r['posture']: r for r in src}
    cells_cols = [f'r{r:02d}c{c:02d}' for r in range(1, 19) for c in range(1, 65)]
    picks = []
    for posture, title, take, frame in FIG01_PICKS:
        r = by_posture[posture]
        assert (r['take'], int(r['frame'])) == (take, frame), 'fig01_frames.csv is out of date: --fig01-takes'
        cells = np.array([float(r[k]) for k in cells_cols]).reshape(18, 64)
        xyz = np.array([[float(r[f'{j}_{a}']) for a in 'xyz'] for j in JOINTS])
        picks.append((cells, xyz, title, take[-3:]))
    vmax = 800
    cmap = LinearSegmentedColormap.from_list('leva_seq', SEQ)
    fig, axes = plt.subplots(1, 4, figsize=(6.9, 3.2), gridspec_kw={'wspace': 0.08})
    for ax, (cells, p, title, who) in zip(axes, picks):
        img = np.clip(cells, 0, vmax).T                       # rows of the image = mat columns, head at top
        ax.imshow(img, cmap=cmap, vmin=0, vmax=vmax, extent=[0.225, -0.225, 0.8, -0.8], interpolation='nearest',
                  zorder=1)
        ax.add_patch(plt.Rectangle((-0.225, -0.8), 0.45, 1.6, fill=False, edgecolor=AXIS, linewidth=0.8, zorder=2))
        J = {j: p[k] for k, j in enumerate(JOINTS)}
        ring = [pe.Stroke(linewidth=3.4, foreground='white'), pe.Normal()]
        for a, b in BONES:
            ax.plot([J[a][1], J[b][1]], [J[a][0], J[b][0]], color=ACCENT, linewidth=1.6,
                    solid_capstyle='round', path_effects=ring, zorder=4)
        ax.scatter(p[:, 1], p[:, 0], s=10, color=ACCENT, edgecolor='white', linewidth=0.9, zorder=5)
        ax.set_xlim(-0.3, 0.56)
        ax.set_ylim(0.88, -0.88)
        ax.set_aspect('equal')
        ax.axis('off')
        n = int((cells > 100).sum())
        ax.set_title(title, fontsize=8, color=INK, pad=11)
        ax.text(0.0, 0.97, f'{who} · {n} cells over 100 mV', ha='center', va='top', fontsize=6.8, color=INK2)
    axes[0].text(0.0, -0.835, 'head end', ha='center', va='bottom', fontsize=6.5, color=INK2)
    axes[3].text(0.40, 0.17, 'legs over\nthe side\nof the bed', ha='center', va='bottom', fontsize=6.3, color=INK2)
    cax = fig.add_axes([0.35, 0.0, 0.3, 0.022])
    cb = fig.colorbar(plt.cm.ScalarMappable(cmap=cmap, norm=plt.Normalize(0, vmax)), cax=cax,
                      orientation='horizontal', ticks=[0, 200, 400, 600, 800])
    cb.ax.set_xticklabels(['0', '200', '400', '600', '800+ mV'])
    cb.outline.set_visible(False)
    cb.ax.tick_params(length=0, labelsize=6.8, colors=INK2)
    k = fig.add_axes([0.07, -0.035, 0.25, 0.06])
    k.axis('off')
    k.plot([0.02, 0.14], [0.55, 0.55], color=ACCENT, linewidth=1.6, solid_capstyle='round',
           path_effects=[pe.Stroke(linewidth=3.4, foreground='white'), pe.Normal()])
    k.scatter([0.02, 0.14], [0.55, 0.55], s=10, color=ACCENT, edgecolor='white', linewidth=0.9, zorder=5)
    k.text(0.2, 0.55, 'camera skeleton, seen from above', va='center', fontsize=6.8, color=INK2)
    k.set_xlim(0, 1); k.set_ylim(0, 1)
    save(fig, out, 'fig01_mat_vs_skeleton')
    return [(t, f) for _, _, t, f in FIG01_PICKS]


# ---------------------------------------------------------------- fig02: posture agreement
def fig02(data, out):
    rows = read_csv(data / 'model_results' / 'posture_agreement.csv')
    overall = [r for r in rows if r['camera_posture'] == 'ALL'][0]
    rows = sorted([r for r in rows if r['camera_posture'] != 'ALL'], key=lambda r: float(r['same_label_pct']))
    vals = [float(r['same_label_pct']) for r in rows]
    fig, ax = plt.subplots(figsize=(3.35, 2.5))
    ax.set_xlim(0, 100)
    ax.set_ylim(-0.6, len(rows) - 0.4)
    hbars(ax, vals, SERIES)
    for i, v in enumerate(vals):
        ax.text(v + 1.8, i, f'{v:.0f}%', va='center', fontsize=7.5, color=INK)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([f"{PRETTY[r['camera_posture']].split(' (')[0]}\n{int(r['frames']):,} frames"
                        for r in rows], fontsize=7, linespacing=1.15)
    for t in ax.get_yticklabels():
        t.set_color(INK)
    ax.set_xticks([0, 25, 50, 75, 100])
    ax.set_xticklabels(['0', '25', '50', '75', '100%'])
    clean_axes(ax)
    ref_line(ax, float(overall['same_label_pct']), f"all frames {float(overall['same_label_pct']):.1f}%",
             len(rows) - 0.42)
    ax.set_xlabel('frames where the mat model gives the same posture as the cameras', fontsize=7, color=INK2)
    save(fig, out, 'fig02_posture_agreement')


# ---------------------------------------------------------------- fig03: movements found
def fig03(data, out):
    rows = read_csv(data / 'model_results' / 'movement_detection.csv')
    for r in rows:
        r['pct'] = 100 * int(r['found_by_mat']) / int(r['camera_events'])
        r['usable'] = r['pct'] >= 85 and int(r['extra_mat_only']) <= 0.15 * int(r['camera_events'])
    rows.sort(key=lambda r: r['pct'])
    vals = [r['pct'] for r in rows]
    fig, ax = plt.subplots(figsize=(3.35, 2.5))
    ax.set_xlim(0, 100)
    ax.set_ylim(-0.6, len(rows) - 0.4)
    hbars(ax, vals, [SERIES if r['usable'] else MUTED for r in rows])
    for i, r in enumerate(rows):
        ax.text(r['pct'] + 1.8, i, f"{r['pct']:.0f}%", va='center', fontsize=7.5, color=INK)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([f"{MOVES[r['movement']]}\n{int(r['found_by_mat'])} of {int(r['camera_events'])}, "
                        f"{int(r['extra_mat_only'])} false" for r in rows], fontsize=7, linespacing=1.15)
    for t in ax.get_yticklabels():
        t.set_color(INK)
    ax.set_xticks([0, 25, 50, 75, 100])
    ax.set_xticklabels(['0', '25', '50', '75', '100%'])
    clean_axes(ax)
    ax.set_xlabel('camera-labelled movements the mat model also found (within 1.5 s)', fontsize=7, color=INK2)
    from matplotlib.lines import Line2D
    ax.legend(handles=[Line2D([], [], color=SERIES, linewidth=6, label='usable now'),
                       Line2D([], [], color=MUTED, linewidth=6, label='not yet')],
              loc='lower left', bbox_to_anchor=(0.0, 1.0), ncol=2, frameon=False, fontsize=7, handlelength=1.2,
              borderaxespad=0.1, columnspacing=1.2)
    save(fig, out, 'fig03_movements_found')


# ---------------------------------------------------------------- fig04: joint error
def fig04(data, out):
    subj = read_csv(data / 'model_results' / 'loso_by_subject.csv')
    subj.sort(key=lambda r: -float(r['mpjpe_mm']))
    joints = read_csv(data / 'model_results' / 'loso_per_joint_mm.csv')
    joints.sort(key=lambda r: -float(r['mean_of_subjects']))
    fig, (a, b) = plt.subplots(1, 2, figsize=(6.9, 2.7), gridspec_kw={'wspace': 0.55, 'width_ratios': [1, 1]})
    # (a) per person: model vs mean-pose baseline
    m = [float(r['mpjpe_mm']) for r in subj]
    base = [float(r['mean_pose_baseline_mpjpe_mm']) for r in subj]
    y = np.arange(len(subj))
    for i in y:
        a.plot([m[i], base[i]], [i, i], color=GRID, linewidth=2, zorder=1, solid_capstyle='round')
    a.scatter(base, y, s=30, color=MUTED, edgecolor='white', linewidth=1.2, zorder=3, label='mean-pose baseline')
    a.scatter(m, y, s=30, color=SERIES, edgecolor='white', linewidth=1.2, zorder=4, label='mat model')
    a.set_yticks(y)
    a.set_yticklabels([f"{r['held_out_subject']}" for r in subj], fontsize=7)
    a.set_xlim(0, 450)
    a.set_ylim(-0.7, len(subj) - 0.3)
    a.set_xticks([0, 100, 200, 300, 400])
    clean_axes(a)
    mean_m, mean_b = np.mean(m), np.mean(base)
    a.axvline(mean_m, color=INK2, linewidth=1.1, linestyle=(0, (4, 3)), zorder=2)
    a.text(mean_m, len(subj) - 0.3, f'mean {mean_m:.0f} mm', ha='center', va='bottom', fontsize=7, color=INK2)
    a.axvline(mean_b, color=INK2, linewidth=1.1, linestyle=(0, (4, 3)), zorder=2)
    a.text(mean_b, len(subj) - 0.3, f'baseline {mean_b:.0f} mm', ha='center', va='bottom', fontsize=7, color=INK2)
    a.set_xlabel('mean joint error, mm (held-out person)', fontsize=7, color=INK2)
    a.legend(loc='upper center', bbox_to_anchor=(0.45, -0.2), ncol=2, frameon=False, fontsize=6.8,
             handletextpad=0.2, columnspacing=1.2, scatterpoints=1)
    a.set_title('a  Each person, tested after training on the other 13', loc='left', fontsize=7.8, color=INK,
                pad=14)
    # (b) per joint, mean over the 14 people
    nice = lambda s: s.replace('left_', 'L ').replace('right_', 'R ').replace('foot_index', 'toes').replace('_', ' ')
    v = [float(r['mean_of_subjects']) for r in joints]
    b.set_xlim(0, 260)
    b.set_ylim(-0.6, len(v) - 0.4)
    hbars(b, v, SERIES, thickness_pt=5)
    for i, x in enumerate(v):
        if i in (0, len(v) - 1) or 'hip' in joints[i]['joint'] or 'wrist' in joints[i]['joint']:
            b.text(x + 4, i, f'{x:.0f}', va='center', fontsize=7, color=INK)
    b.set_yticks(range(len(v)))
    b.set_yticklabels([nice(r['joint']) for r in joints], fontsize=7)
    b.set_xticks([0, 50, 100, 150, 200, 250])
    clean_axes(b)
    b.set_xlabel('mean error over the 14 people, mm', fontsize=7, color=INK2)
    b.set_title('b  By joint', loc='left', fontsize=7.8, color=INK, pad=14)
    save(fig, out, 'fig04_joint_error')
    return mean_m, mean_b


# ---------------------------------------------------------------- fig05: one stand-up, from the mat's point of view
def fig05(data, out, take='T0013_20261129_165206_S04', seat_off=90.99):
    td = data / 'takes' / take
    mv = [r for r in read_csv(td / 'movements.csv') if r['type'] == 'stand_up' and abs(float(r['t_s']) - seat_off) < 0.05][0]
    d = json.loads(mv['details'])
    onset, end = float(d['onset']), float(mv['end_s'])
    mat = read_csv(td / 'mat_frames.csv')
    t = np.array([float(r['t_s']) for r in mat])
    load = np.array([float(r['mat_load_mv']) for r in mat])
    sk = read_csv(td / 'skeleton_3d.csv')
    def jp(j):
        return np.array([[float(r[f'{j}_{a}']) if r[f'{j}_{a}'] else np.nan for a in 'xyz'] for r in sk])
    hip = (jp('left_hip') + jp('right_hip')) / 2
    sho = (jp('left_shoulder') + jp('right_shoulder')) / 2
    v = sho - hip
    tilt = np.degrees(np.arccos(np.clip(v[:, 2] / np.linalg.norm(v, axis=1), -1, 1)))   # 0 = upright
    w = (t >= onset - 1.6) & (t <= end + 1.5)
    sitting = np.nanmedian(load[(t >= onset - 2) & (t < onset)])
    tt = t[w] - seat_off
    fig, axes = plt.subplots(3, 1, figsize=(3.35, 3.0), sharex=True, gridspec_kw={'hspace': 0.28})
    series = [(tilt[w], 'trunk tilt from upright (°)', (0, 60)), (hip[w, 2] * 100, 'hip height above\nmattress (cm)', None),
              (100 * load[w] / sitting, 'mat load\n(% of sitting load)', (0, 130))]
    for ax, (yv, lab, lim) in zip(axes, series):
        ax.axvspan(onset - seat_off, 0, color=ACCENT, alpha=0.16, linewidth=0, zorder=0)
        ax.axvspan(0, end - seat_off, color=SERIES, alpha=0.14, linewidth=0, zorder=0)
        ax.plot(tt, yv, color=NAVY, linewidth=1.6, solid_joinstyle='round', solid_capstyle='round', zorder=3)
        ax.set_ylabel(lab, fontsize=6.8, color=INK2, rotation=0, ha='right', va='center', labelpad=4)
        if lim:
            ax.set_ylim(*lim)
        for s in ('top', 'right'):
            ax.spines[s].set_visible(False)
        ax.spines['left'].set_color(AXIS); ax.spines['bottom'].set_color(AXIS)
        ax.tick_params(length=0, labelsize=6.8, colors=INK2)
        ax.grid(axis='y', color=GRID, linewidth=0.75)
        ax.set_axisbelow(True)
    axes[2].axhline(20, color=INK2, linewidth=1.1, linestyle=(0, (4, 3)), zorder=2)
    axes[2].text(tt[0], 23, 'seat-off: under 20%', ha='left', va='bottom', fontsize=6.6, color=INK2)
    lean, rise = float(d['lean_phase_s']), float(d['rise_phase_s'])
    axes[0].text(-0.04, 62, f'forward lean {lean:.2f} s', ha='right', va='bottom', fontsize=6.8)
    axes[0].text(0.04, 62, f'rise {rise:.2f} s', ha='left', va='bottom', fontsize=6.8)
    axes[2].set_xlabel('seconds from seat-off', fontsize=6.8, color=INK2)
    save(fig, out, 'fig05_standup_trace')
    return dict(take=take, onset=onset, seat_off=seat_off, end=end, lean=lean, rise=rise,
                peak_lean=d.get('peak_lean_deg'), hands=mv['hands'], before=d.get('before'))


# ---------------------------------------------------------------- fig06: the Live page
def fig06(data, out, clip='03_left_the_bed_full_sequence_id207.mp4', frame=150):
    import cv2
    cap = cv2.VideoCapture(str(data / 'clips' / clip))
    cap.set(cv2.CAP_PROP_POS_FRAMES, frame)
    ok, img = cap.read()
    assert ok, clip
    cv2.imwrite(str(out / 'fig06_live_page.jpg'), img, [cv2.IMWRITE_JPEG_QUALITY, 88])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--skip-video', action='store_true')
    ap.add_argument('--fig01-takes', type=Path, help='full take folders to cut figures/fig01_frames.csv from')
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    if a.fig01_takes:
        extract_fig01(a.fig01_takes, a.out / 'fig01_frames.csv')
    print('fig01 frames', fig01(a.data, a.out))
    fig02(a.data, a.out)
    fig03(a.data, a.out)
    print('fig04 means', fig04(a.data, a.out))
    print('fig05', fig05(a.data, a.out))
    if not a.skip_video:
        fig06(a.data, a.out)


if __name__ == '__main__':
    main()
