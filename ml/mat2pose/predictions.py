"""Predictions for playback: what a model said for every frame of a take, next to what the cameras saw.

Written by train.py for each test take, and by evaluate.py --playback, into
runs/<run>/[fold_<x>/]predictions/<take_id>.bin + .json. Every window with someone on the mat gets a prediction,
including frames where the camera skeleton is partial or missing (its err_mm then covers only the joints the
cameras have, or is NaN). The take's metrics in the .json count only the frames with at least
data.min_joint_fraction of the joints, like the run's test metrics, so they stay comparable. The dashboard's take playback (▶ in Recent takes)
lists them under Model and draws the predicted skeleton over the camera one.

A model with a hand-contact output (train.support_weight) also gets <take_id>.support.npy: float32 (n, 4), the
probability per frame (same order as the .bin) of each of posture.SUPPORT (hand left / right pushing on the
mattress, forearm left / right pressed into it), by the skeleton's own left / right labels.

The joints are converted back to the take's own world frame (the one its pose3d.csv and cameras.json use),
whatever frame the model trained in, so playback needs no calibration of its own.
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import struct
import sys

import numpy as np

MAGIC = b'MDEPRD1\0'
LAYOUT = ('little-endian: 8 bytes magic "MDEPRD1\\0", uint32 n (frames), uint32 j (joints, names in the .json); '
          'float64 t_s[n] at 16 (middle of the mat frame\'s scan, take clock); float32 xyz[n][j][3] at 16 + 8n '
          "(metres, the take's world frame; NaN = none); float32 err_mm[n] at 16 + 8n + 12nj (mean joint error "
          'against the camera skeleton; NaN = no label)')


def frame_errors_mm(pred, y, w):
    """Mean joint error per frame (mm), over the joints that have a label; NaN without any."""
    e = np.linalg.norm(pred - y, axis=-1)
    valid = (w > 0) & np.isfinite(e)          # a missing joint's y is NaN: keep it out of the sum, not just weighted 0
    out = np.where(valid.any(1), np.where(valid, e, 0.0).sum(1) / np.maximum(valid.sum(1), 1), np.nan)
    return out * 1000.0


def write(out_dir, td, frames, pred, run, in_training, metrics=None, cfg=None, off_mat_s=None, labels=None,
          support=None):
    """pred (n, J, 3) in the training frame for td's frames (indices). off_mat_s: [[start, end], ...] seconds
    where nobody touches the mat (no prediction there by design). labels: how many of the frames the metrics
    count (see write_dataset). support (n, 4): the model's hand-contact probabilities, if it has them. Returns the
    .bin path."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = np.asarray(frames)
    order = np.argsort(frames, kind='stable')
    frames, pred = frames[order], np.asarray(pred)[order]
    support = None if support is None else np.asarray(support, dtype=np.float32)[order]
    err = frame_errors_mm(pred, td.target_xyz[frames], td.target_w[frames])
    world = td.to_world(pred)
    n, j = pred.shape[:2]
    data = (struct.pack('<8sII', MAGIC, n, j) + (td.t_mid_ns[frames] / 1e9).astype('<f8').tobytes()
            + world.astype('<f4').tobytes() + err.astype('<f4').tobytes())
    path = out_dir / f'{td.take_id}.bin'
    tmp = path.with_suffix('.tmp')
    tmp.write_bytes(data)
    tmp.replace(path)
    meta = {'format': 'mde-predictions', 'version': 1, 'take_id': td.take_id, 'run': run, 'joints': td.joints,
            'trained_in_frame': td.frame, 'in_training': bool(in_training), 'frames': int(n),
            'metrics': metrics or {}, 'window': (cfg or {}).get('data', {}).get('window'),
            'target': (cfg or {}).get('data', {}).get('target'),
            'off_mat_s': off_mat_s if off_mat_s is not None else [],
            'labels': labels or {},
            'created_at': datetime.now().astimezone().isoformat(timespec='seconds'), 'layout': LAYOUT}
    (out_dir / f'{td.take_id}.json').write_text(json.dumps(meta, indent=2) + '\n')
    sup_path = out_dir / f'{td.take_id}.support.npy'
    if support is not None:
        np.save(sup_path, support)
    elif sup_path.exists():                                 # an older model's, not this one's
        sup_path.unlink()
    # the postures and movement events of the model's skeleton (posture.py), for playback's model lane and labels;
    # a convenience, so it never fails the run
    try:
        from . import posture
        posture.write_for_prediction(out_dir / f'{td.take_id}.posture.json', td, frames, pred, run, cfg, support)
    except Exception as e:                                  # noqa: BLE001
        print(f'posture labels for {td.take_id} not written: {e}', file=sys.stderr)
    return path


def write_dataset(out_dir, ds, pred, run, train_take_ids, joints, cfg, score_fraction=None, support=None):
    """Split a WindowDataset's predictions by take and write each. The metrics count the frames whose camera
    skeleton has at least score_fraction of the joints (default data.min_joint_fraction). support (n, 4): the
    model's hand-contact probabilities per item, if any. Returns the paths."""
    from . import contact, dataset, metrics
    by_take = {}
    for k, ((t, i, _), p) in enumerate(zip(ds.items, pred)):
        by_take.setdefault(t, ([], [], []))
        by_take[t][0].append(i)
        by_take[t][1].append(p)
        by_take[t][2].append(k)
    paths = []
    for t, (frames, ps, ks) in by_take.items():
        td = ds.takes[t]
        ps = np.stack(ps)
        frames = np.asarray(frames)
        have = (td.target_w[frames] > 0).mean(axis=1)
        scored = have >= (dataset.data_settings(cfg)['min_joint_fraction'] if score_fraction is None
                          else score_fraction)
        rep = metrics.report(ps[scored], td.target_xyz[frames][scored], td.target_w[frames][scored], joints) \
            if scored.any() else {}
        labels = {'scored_frames': int(scored.sum()), 'partial_frames': int(((have > 0) & ~scored).sum()),
                  'unlabelled_frames': int((have == 0).sum()),
                  'scored_min_joint_fraction': float(dataset.data_settings(cfg)['min_joint_fraction']
                                                     if score_fraction is None else score_fraction)}
        on = dataset.take_contact(td, cfg)
        paths.append(write(out_dir, td, frames, ps, run, td.take_id in set(train_take_ids),
                           {k: rep[k] for k in ('frames', 'mpjpe_mm', 'pa_mpjpe_mm', 'pck@100mm', 'pck@150mm',
                                                'per_axis_mm', 'per_joint_mm') if k in rep}, cfg,
                           contact.off_intervals(td.t_mid_ns / 1e9, on) if on is not None else [], labels,
                           None if support is None else np.asarray(support)[ks]))
    return paths
