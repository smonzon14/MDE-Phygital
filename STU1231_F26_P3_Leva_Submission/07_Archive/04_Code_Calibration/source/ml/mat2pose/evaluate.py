"""Evaluate a trained model (runs/<run>/model.pt) on takes, and optionally write its predictions.

    .venv/bin/python -m mat2pose.evaluate runs/<run>/model.pt --takes T0007_20261125_165921
    .venv/bin/python -m mat2pose.evaluate runs/<run>/model.pt --predictions preds.csv

(--predictions: frame counts the take's frames including stand-ins for skipped ones, data.bridge_frames;
stand_in marks those.)

Without --takes it uses every take the model was NOT trained on.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys

import numpy as np

from . import dataset as ds_mod, metrics, predictions, takes as takes_mod
from .train import device_for, load_takes, predict, predict_all


def load_model(path, device):
    import torch
    from . import model as model_mod
    ck = torch.load(path, map_location='cpu', weights_only=False)
    mc = dict({'name': 'cnn', 'width': 32, 'hidden': 512, 'dropout': 0.2}, **(ck['config'].get('model') or {}))
    net = model_mod.build(mc['name'], in_channels=ck['channels'], n_joints=len(ck['joints']), rows=ck['rows'],
                          cols=ck['cols'], width=mc['width'], hidden=mc['hidden'], dropout=mc['dropout'],
                          mean_pose=ck['mean_pose'], scale=ck['scale'], n_body=len(ck.get('body_features') or []),
                          **(ck.get('model_kwargs') or {}))
    net.load_state_dict(ck['state_dict'])
    return net.to(device).eval(), ck


def main(argv=None):
    ap = argparse.ArgumentParser(description='Evaluate a trained pressure -> skeleton model.')
    ap.add_argument('model', type=Path)
    ap.add_argument('--sessions', type=Path, nargs='*')
    ap.add_argument('--takes', nargs='*')
    ap.add_argument('--predictions', type=Path, help='write one row per frame: take, frame, t_ns, joint x/y/z')
    ap.add_argument('--playback', action='store_true',
                    help="write predictions next to the model for the dashboard's take playback (▶)")
    ap.add_argument('--device', default='auto')
    args = ap.parse_args(argv)
    device = device_for(args.device)
    net, ck = load_model(args.model, device)
    cfg = ck['config']
    roots = args.sessions or [Path(cfg.get('data', {}).get('sessions') or takes_mod.DEFAULT_SESSIONS)]
    exclude = None if args.takes else ck.get('train_takes')
    tds = load_takes(roots, cfg, args.takes, exclude)
    if not tds:
        raise SystemExit('No takes to evaluate')
    align = ck.get('mat_align')
    if align:                                        # the model's own reference mat, from its training takes
        tds = [takes_mod.align_to_mat(t, align['reference'], align['along'], align['across']) for t in tds]
    if any(t.frame != ck['frame'] for t in tds):
        raise SystemExit(f"The model works in the {ck['frame']} frame; these takes are not all in it")
    ds = ds_mod.WindowDataset(tds, cfg, train=False)
    pred, y, w = predict(net, ds, device)
    joints = ck['joints']
    out = {'takes': [t.take_id for t in tds], 'model': metrics.report(pred, y, w, joints),
           'mean_pose_baseline': metrics.report(np.broadcast_to(ck['mean_pose'], y.shape), y, w, joints)}
    print(json.dumps({k: (v if k == 'takes' else {kk: vv for kk, vv in v.items() if kk != 'per_joint_mm'})
                      for k, v in out.items()}, indent=2))
    print('per joint (mm):', json.dumps(out['model']['per_joint_mm']))
    if args.playback:
        runs = args.model.resolve().parent
        name = runs.name if runs.parent.name == 'runs' else f'{runs.parent.name}/{runs.name}'
        ds_play = ds_mod.WindowDataset(tds, cfg, train=False, min_joint_fraction=0.0)    # partial skeletons too
        pp, _, _, psup = predict_all(net, ds_play, device)
        for path in predictions.write_dataset(runs / 'predictions', ds_play, pp, name, ck.get('train_takes') or [],
                                              joints, cfg, support=None if psup is None else psup['p']):
            print(f'playback: {path}')
    if args.predictions:
        with open(args.predictions, 'w', newline='') as f:
            wr = csv.writer(f, lineterminator='\n')
            wr.writerow(['take', 'frame', 't_mid_ns', 'stand_in'] + [f'{j}_{a}' for j in joints for a in 'xyz'])
            for (t, i, _), p in zip(ds.items, pred):
                stand_in = int(tds[t].filled[i]) if tds[t].filled is not None else 0
                wr.writerow([tds[t].take_id, i, int(tds[t].t_mid_ns[i]), stand_in] + [f'{v:.4f}' for v in p.reshape(-1)])
        print(f'wrote {args.predictions}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
