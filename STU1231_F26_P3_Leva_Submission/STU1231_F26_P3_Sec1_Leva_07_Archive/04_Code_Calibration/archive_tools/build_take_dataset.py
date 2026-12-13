"""Write the "representative takes" of 05_Empirical_Data as plain CSV: one row per mat frame, with the camera
skeleton at the same instant, in the mat frame.

    ml/.venv/bin/python -I build_take_dataset.py --repo REPO --export EXPORT --postures SESSIONS \
        --out ../../05_Empirical_Data/takes T0024_20261130_173910 T0016_20261130_135321 ...

  REPO      the code repository (needs tools/cineremote_sync and ml/)
  EXPORT    a pseudonymized export from tools/cineremote_sync/export_takes.py (EXPORT/takes/<take id>/...)
  SESSIONS  the recorder's sessions/ folder, only for each take's posture.json (the camera skeleton's postures and
            movements, from `python -m mat2pose.posture`); it holds no names, and the output is checked for them

Per take, into OUT/<take id>_<pseudonym>/:
  mat_frames.csv      frame, t_s (middle of the frame's scan, s since the take started), t_unix, time_quality,
                      board_seq, on_bed (contact gate), mat_load_mv, then r01c01 ... r18c64 (mV; row 1 = the row the
                      board drives first, column 1 = the head end)
  skeleton_3d.csv     the same frames: t_s, posture, n_joints, then <joint>_x/_y/_z in metres, mat frame
                      (origin at the centre of the mat's top surface, x along the mat from column 1 to 64, z up out
                      of the mat, y = z cross x); the camera skeleton (two iPhones, MediaPipe, triangulated)
                      interpolated to the frame's time; empty where the cameras had no joint within 90 ms
  postures.csv        start_s, end_s, posture (bouts)
  movements.csv       type, t_s, end_s, duration_s, from, to, hands, details (the rest, JSON)
  take.json, mat.json the pseudonymized manifest and the fitted mat registration, as exported
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from pathlib import Path

import numpy as np

JOINT_SET = 'body17'


def unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def mat_frame(corners, up):
    """Same definition as tools/cineremote_sync/export_live_replays.py: origin at the centre of the top surface,
    x along the length (column 1 -> 64), z its normal (up), y = z x x. Returns (origin, R rows = x, y, z)."""
    c = np.asarray(corners, float)
    origin = c.mean(axis=0)
    x = unit((c[1] - c[0]) + (c[2] - c[3]))
    up = np.asarray(up, float)
    z = unit(up - up.dot(x) * x)
    return origin, np.stack([x, np.cross(z, x), z])


def posture_at(segments, t_s):
    out = np.full(len(t_s), '', dtype=object)
    for a, b, name in segments:
        out[(t_s >= a) & (t_s < b)] = name
    return out


def build(repo, export, postures, out, take_id):
    import load_take
    from mat2pose import contact, posture, takes

    src = export / 'takes' / take_id
    manifest = json.loads((src / 'take.json').read_text(encoding='utf-8'))
    subject = manifest.get('subject') or 'unknown'
    dst = out / f'{take_id}_{subject}'
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)

    cfg = {'data': {'frame': 'tag:1', 'joints': JOINT_SET, 'bridge_frames': 0, 'max_pose_gap_ms': 90}}
    td = takes.load(src, cfg)
    raw = load_take.load_take(src)
    n = td.n
    assert n == len(raw.pressure), (n, len(raw.pressure))
    frames = np.asarray(td.frames).reshape(n, 18, 64)
    t_s = td.t_mid_ns / 1e9
    t_unix = (manifest['clock']['anchor_unix_ns'] + td.t_mid_ns) / 1e9

    reg = json.loads((src / 'mat.json').read_text(encoding='utf-8'))
    assert reg.get('tag_id') == 1, 'mat.json must be relative to AprilTag 1 (the frame the skeleton is in)'
    k = reg['corners_m']
    origin, R = mat_frame([k['r1c1'], k['r1c64'], k['r18c64'], k['r18c1']], reg['up_m'])
    xyz = (np.asarray(td.target_xyz, float) - origin) @ R.T          # (n, J, 3) in the mat frame

    s = contact.settings({'data': {'contact': {}}})
    on_bed = contact.frame_contact(frames.astype(np.float32), s)
    load = posture.mat_load(frames, s)

    pj = json.loads((postures / take_id / 'posture.json').read_text(encoding='utf-8'))
    post = posture_at(pj.get('segments') or [], t_s)

    with (dst / 'mat_frames.csv').open('w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['frame', 't_s', 't_unix', 'time_quality', 'board_seq', 'on_bed', 'mat_load_mv']
                   + [f'r{r + 1:02d}c{c + 1:02d}' for r in range(18) for c in range(64)])
        seq = raw.board_seq if raw.board_seq is not None else [''] * n
        for i in range(n):
            w.writerow([i, f'{t_s[i]:.4f}', f'{t_unix[i]:.4f}', td.time_quality[i], int(seq[i]) if seq[i] != '' else '',
                        int(on_bed[i]), int(round(load[i]))] + frames[i].reshape(-1).tolist())

    with (dst / 'skeleton_3d.csv').open('w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['frame', 't_s', 'posture', 'n_joints'] + [f'{j}_{a}' for j in td.joints for a in 'xyz'])
        for i in range(n):
            p = xyz[i]
            ok = np.isfinite(p[:, 0])
            row = [i, f'{t_s[i]:.4f}', post[i], int(ok.sum())]
            for jj in range(len(td.joints)):
                row += [f'{v:.4f}' for v in p[jj]] if ok[jj] else ['', '', '']
            w.writerow(row)

    with (dst / 'postures.csv').open('w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['start_s', 'end_s', 'posture'])
        for a, b, name in pj.get('segments') or []:
            w.writerow([f'{a:.3f}', f'{b:.3f}', name])

    with (dst / 'movements.csv').open('w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['type', 't_s', 'end_s', 'duration_s', 'from', 'to', 'hands', 'details'])
        for e in pj.get('events') or []:
            rest = {kk: v for kk, v in e.items() if kk not in ('type', 't', 'end', 'duration_s', 'from', 'to', 'hands')}
            w.writerow([e['type'], e.get('t', ''), e.get('end', ''), e.get('duration_s', ''), e.get('from', ''),
                        e.get('to', ''), e.get('hands', ''), json.dumps(rest, separators=(',', ':')) if rest else ''])

    for name in ('take.json', 'mat.json'):
        shutil.copyfile(src / name, dst / name)
    with_skel = int(np.isfinite(xyz[:, :, 0]).all(axis=1).sum())
    print(f'{dst.name}: {n} frames, {int(on_bed.sum())} on the bed, {with_skel} with all {len(td.joints)} joints, '
          f'{len(pj.get("events") or [])} movements')
    return dst


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--repo', type=Path, required=True)
    ap.add_argument('--export', type=Path, required=True)
    ap.add_argument('--postures', type=Path, required=True)
    ap.add_argument('--key', type=Path, help='pseudonyms.json, to check the output for names (export_takes.py)')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('takes', nargs='+')
    a = ap.parse_args(argv)
    sys.path[:0] = [str(a.repo / 'ml'), str(a.repo / 'tools' / 'cineremote_sync')]
    a.out.mkdir(parents=True, exist_ok=True)
    for t in a.takes:
        build(a.repo, a.export, a.postures, a.out, t)
    if a.key:
        import export_takes
        _, key = export_takes.load_key(a.key.parent)
        sc = export_takes.Scrubber(key, user_paths=[str(a.repo), str(Path.home())])
        problems = export_takes.verify(a.out, sc)
        if problems:
            raise SystemExit('identifying text left in\n  ' + '\n  '.join(problems[:20]))
        print('checked: no names, device ids or local paths in', a.out)


if __name__ == '__main__':
    main()
