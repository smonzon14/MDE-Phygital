"""How much paired data we have, per take and per subject, next to Intelligent Carpet (Luo et al., CVPR 2021).

    .venv/bin/python -m mat2pose.inventory [--sessions DIR ...] [--json]

A "paired frame" is a mat frame whose skeleton (at the middle of its scan) has at least 80% of the training
joints. Takes without a 3D skeleton yet count as mat-only.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import takes as takes_mod

# From the paper (CVPR 2021, sec. 3): 9,216 sensors (96 x 96), 0.375 in spacing, over 36 ft^2, 14 Hz; "over
# 1,800,000 synchronized tactile and visual frames for 10 volunteers performing 15 actions"; 2 cameras,
# OpenPose 2D keypoints triangulated to 21 keypoints; < 10 cm average keypoint error.
CARPET = {'frames': 1_800_000, 'hz': 14.0, 'people': 10, 'actions': 15, 'sensors': 9216}


def main(argv=None):
    ap = argparse.ArgumentParser(description='Paired mat + skeleton data per take and subject.')
    ap.add_argument('--sessions', type=Path, nargs='*')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--frame', default='auto', help='auto | mat | tag:<id> (see takes.py)')
    args = ap.parse_args(argv)
    roots = args.sessions or [takes_mod.DEFAULT_SESSIONS]
    cfg = {'data': {'frame': args.frame}}
    rows, loaded = [], []
    for folder in takes_mod.find_takes(roots):
        try:
            td = takes_mod.load(folder, cfg)
            loaded.append(td)
            rows.append(takes_mod.summary(td))
        except (ValueError, OSError) as e:
            rows.append({'take_id': folder.name, 'error': str(e)})
    layout = dict(zip((t.take_id for t in loaded), takes_mod.frame_groups(loaded)))
    for r in rows:
        if 'error' not in r:
            r['layout'] = r['frame'] if r['frame'] != 'world' else layout[r['take_id']]
    good = [r for r in rows if 'error' not in r]
    subjects = {}
    for r in good:
        s = subjects.setdefault(r['subject'], {'takes': 0, 'minutes': 0.0, 'paired_frames': 0, 'body': r.get('body') or []})
        s['takes'] += 1
        s['minutes'] += r['minutes']
        s['paired_frames'] += r['paired_frames']
    paired = sum(r['paired_frames'] for r in good)
    minutes = sum(r['minutes'] for r in good)
    named = [s for s in subjects if s != 'unknown']
    carpet_hours = CARPET['frames'] / CARPET['hz'] / 3600
    comparison = {
        'ours': {'paired_frames': paired, 'hours': round(minutes / 60, 2), 'people_labelled': len(named),
                 'takes': len(good), 'sensors': 18 * 64},
        'intelligent_carpet': {**CARPET, 'hours_if_frames_are_pairs': round(carpet_hours, 1)},
        'carpet_over_ours': round(CARPET['frames'] / paired, 1) if paired else None,
    }
    if args.json:
        print(json.dumps({'takes': rows, 'subjects': subjects, 'comparison': comparison}, indent=2))
        return 0
    print(f"{'take':24} {'subject':12} {'link':4} {'min':>5} {'frames':>7} {'paired':>7} {'frame':>7}  timing")
    for r in rows:
        if 'error' in r:
            print(f"{r['take_id']:24} -- {r['error']}")
        else:
            print(f"{r['take_id']:24} {r['subject'][:12]:12} {r['link']:4} {r['minutes']:5.1f} {r['frames']:7d} "
                  f"{r['paired_frames']:7d} {str(r['layout']):>7}  {r['time_quality']}")
    if len({r.get('layout') for r in good}) > 1:
        print('frame: the coordinate frame of the skeleton. Numbers are AprilTag layouts (tags moved between them); '
              'positions only carry over within one layout, or everywhere once the mat is registered (mat.json).')
    print()
    for s, v in sorted(subjects.items()):
        body = 'height + weight' if len(v['body']) == 2 else ('only ' + v['body'][0]) if v['body'] else 'no height / weight'
        print(f"subject {s:12} {v['takes']:3d} takes {v['minutes']:6.1f} min {v['paired_frames']:8d} paired frames   {body}")
    if any(len(v['body']) < 2 for s, v in subjects.items() if s != 'unknown'):
        print('(height and weight: subjects.json in the sessions folder; model.body uses them)')
    print()
    print(f"ours:  {paired:,} paired frames, {minutes / 60:.2f} h, {len(named)} labelled people, 1,152 sensors")
    print(f"Intelligent Carpet: {CARPET['frames']:,} frames (~{carpet_hours:.0f} h at 14 Hz), {CARPET['people']} people, "
          f"{CARPET['actions']} actions, 9,216 sensors")
    if paired:
        print(f"-> they have {CARPET['frames'] / paired:.0f}x our paired frames")
    return 0


if __name__ == '__main__':
    sys.exit(main())
