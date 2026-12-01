"""Train (and test) a pressure -> 3D skeleton model.

    .venv/bin/python -m mat2pose.train                                  # configs/baseline.json, all takes
    .venv/bin/python -m mat2pose.train --split subject --test Sam       # hold out a person
    .venv/bin/python -m mat2pose.train --cv subject                     # leave-one-subject-out, all folds
    .venv/bin/python -m mat2pose.train --all                            # the model to use: every take, no test set
    .venv/bin/python -m mat2pose.train --set train.epochs=5 --set augment.fold_short.p=0.3

Every run writes runs/<time>_<name>/: config.json (as used), model.pt, metrics.json (test metrics next to the
mean-pose baseline: a model that can't beat predicting the average pose has learned nothing), log.txt.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime
import json
from pathlib import Path
import sys
import time

import numpy as np

from . import dataset as ds_mod, metrics, predictions, skeleton, takes as takes_mod

ML = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ML / 'configs' / 'baseline.json'
TRAIN_DEFAULTS = {'epochs': 40, 'batch_size': 64, 'lr': 1e-3, 'weight_decay': 1e-4, 'patience': 8,
                  'val_fraction': 0.1, 'bone_weight': 1.0, 'seed': 0, 'device': 'auto'}
MODEL_DEFAULTS = {'name': 'cnn', 'width': 32, 'hidden': 512, 'dropout': 0.2}


def load_config(path, overrides=()):
    cfg = json.loads(Path(path).read_text())
    for item in overrides:
        key, _, raw = item.partition('=')
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        node = cfg
        parts = key.split('.')
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = value
    return cfg


def device_for(name):
    import torch
    if name == 'auto':
        return 'mps' if torch.backends.mps.is_available() else 'cpu'
    return name


def load_takes(roots, cfg, include=None, exclude=None, log=print):
    out = []
    for folder in takes_mod.find_takes(roots, include, exclude):
        try:
            out.append(takes_mod.load(folder, cfg))
        except (ValueError, OSError) as e:
            log(f'skipped {folder.name}: {e}')
    groups = takes_mod.frame_groups(out)
    if len(set(groups) - {0}) > 1:
        log('WARNING: these takes are in different coordinate frames (the AprilTags moved between sessions, or '
            'a take was anchored on another tag): ' + ', '.join(f'{t.take_id}: layout {g}' for t, g in zip(out, groups))
            + '. Absolute positions will not carry over between layouts. Register the mat (calibration/mat.json) '
            'or train on one layout (--takes).')
    frames = {t.frame for t in out}
    if len(frames) > 1:
        raise SystemExit('Some takes are in the mat frame and some in the world frame (calibration/mat.json and '
                         'the tags each take saw); train on one kind at a time.')
    return out


def predict(model, ds, device, batch=256):
    import torch
    model.eval()
    preds, ys, ws = [], [], []
    with torch.no_grad():
        for k in range(0, len(ds), batch):
            items = [ds[j] for j in range(k, min(len(ds), k + batch))]
            x = torch.from_numpy(np.stack([it['x'] for it in items])).to(device)
            b = torch.from_numpy(np.stack([it['b'] for it in items])).to(device) if 'b' in items[0] else None
            preds.append(model(x, b).cpu().numpy())
            ys.append(np.stack([it['y'] for it in items]))
            ws.append(np.stack([it['w'] for it in items]))
    if not preds:
        return np.zeros((0, 0, 3)), np.zeros((0, 0, 3)), np.zeros((0, 0))
    return np.concatenate(preds), np.concatenate(ys), np.concatenate(ws)


def train_one(train_takes, test_takes, cfg, out_dir, log=print, run_name=None):
    """Train on train_takes (minus a tail of each for validation), test on test_takes. Returns metrics."""
    import torch
    from torch.utils.data import DataLoader
    from . import model as model_mod

    tc = dict(TRAIN_DEFAULTS, **(cfg.get('train') or {}))
    mc = dict(MODEL_DEFAULTS, **(cfg.get('model') or {}))
    torch.manual_seed(tc['seed'])
    device = device_for(tc['device'])
    align = takes_mod.mat_align_settings(cfg)
    if align is not None:                            # one reference mat from the training takes, saved below
        align['reference'] = takes_mod.mat_reference(train_takes)
        train_takes, test_takes = ([takes_mod.align_to_mat(t, align['reference'], align['along'], align['across'])
                                    for t in tt] for tt in (train_takes, test_takes))
        log(f"mat alignment: {align['along']:g} of each fitted offset along the bed, {align['across']:g} across, "
            f"reference from {len(train_takes)} take(s)")
    fit_takes, val_takes = ds_mod.holdout_val(train_takes, tc['val_fraction'])
    ds_train = ds_mod.WindowDataset(fit_takes, cfg, train=True, seed=tc['seed'])
    ds_val = ds_mod.WindowDataset(val_takes, cfg, train=False)
    ds_test = ds_mod.WindowDataset(test_takes, cfg, train=False)
    if not len(ds_train):
        raise SystemExit('No training windows (no takes with a 3D skeleton?)')
    joints = fit_takes[0].joints
    ys, ws = ds_mod.WindowDataset(fit_takes, cfg, train=False,
                                  min_joint_fraction=ds_train.d['min_joint_fraction']).targets()
    mean_pose, scale = ds_mod.target_stats(ys, ws)
    bones = skeleton.bone_index(joints)
    ranges = ds_mod.bone_ranges(ys, ws, bones)
    R, C = fit_takes[0].frames.shape[1:]
    feats = ds_train.body_feats
    extra = model_mod.extra_kwargs(mc, fit_takes, ys, ws)
    net = model_mod.build(mc['name'], in_channels=ds_train.channels, n_joints=len(joints), rows=R, cols=C,
                          width=mc['width'], hidden=mc['hidden'], dropout=mc['dropout'],
                          mean_pose=mean_pose, scale=scale, n_body=len(feats), **extra).to(device)
    if extra.get('vol_shape'):
        log(f"voxel volume {' x '.join(map(str, extra['vol_shape']))} at {extra['voxel_m'] * 100:.0f} cm")
    opt = torch.optim.AdamW(net.parameters(), lr=tc['lr'], weight_decay=tc['weight_decay'])
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(1, tc['epochs']))
    loader = DataLoader(ds_train, batch_size=tc['batch_size'], shuffle=True, drop_last=False,
                        collate_fn=lambda items: {k: torch.from_numpy(np.stack([it[k] for it in items]))
                                                  for k in ('x', 'y', 'w', 'b') if k in items[0]})
    if ds_mod.contact.settings(cfg) is not None:
        log(f'off the mat (no contact in the window), left out: train {ds_train.off_mat}, val {ds_val.off_mat}, '
            f'test {ds_test.off_mat} windows')
    log(f'train {len(ds_train)} windows from {len(fit_takes)} take(s), val {len(ds_val)}, test {len(ds_test)}; '
        f'{len(joints)} joints, frame {fit_takes[0].frame}, device {device}'
        + (f"; body: {', '.join(feats)}" if feats else ''))
    best, best_state, stale = float('inf'), None, 0
    history = []
    for epoch in range(tc['epochs']):
        net.train()
        t0, total, n = time.monotonic(), 0.0, 0
        for b in loader:
            x, y, w = b['x'].to(device), b['y'].to(device), b['w'].to(device)
            pred = net(x, b['b'].to(device) if 'b' in b else None)
            loss = model_mod.masked_loss(pred, y, w) + tc['bone_weight'] * model_mod.bone_loss(pred, bones, ranges)
            if hasattr(net, 'aux_loss'):                 # voxel: heatmap supervision
                loss = loss + net.aux_loss(y, w)
            opt.zero_grad()
            loss.backward()
            opt.step()
            total += float(loss.detach()) * len(x)
            n += len(x)
        sched.step()
        vp, vy, vw = predict(net, ds_val if len(ds_val) else ds_train, device)
        val = metrics.mpjpe(vp, vy, vw)
        history.append({'epoch': epoch + 1, 'loss': round(total / max(n, 1), 5), 'val_mpjpe_mm': round(val, 1)})
        log(f'epoch {epoch + 1:3d}  loss {total / max(n, 1):.4f}  val MPJPE {val:6.1f} mm  '
            f'({time.monotonic() - t0:.1f} s)')
        if val < best - 0.1:
            best, best_state, stale = val, copy.deepcopy(net.state_dict()), 0
        else:
            stale += 1
            if stale >= tc['patience']:
                log(f'stopping: no better validation for {stale} epochs')
                break
    if best_state is not None:
        net.load_state_dict(best_state)
    result = {'train_takes': [t.take_id for t in train_takes], 'test_takes': [t.take_id for t in test_takes],
              'subjects': {'train': sorted({t.subject for t in train_takes}),
                           'test': sorted({t.subject for t in test_takes})},
              'best_val_mpjpe_mm': round(best, 1), 'history': history,
              'contact': ds_mod.contact.settings(cfg),
              'off_mat_windows': {'train': ds_train.off_mat, 'val': ds_val.off_mat, 'test': ds_test.off_mat}}
    if len(ds_test):
        tp, ty, tw = predict(net, ds_test, device)
        result['test'] = metrics.report(tp, ty, tw, joints)
        base = np.broadcast_to(mean_pose, ty.shape)
        result['mean_pose_baseline'] = metrics.report(base, ty, tw, joints)
        log(f"test MPJPE {result['test']['mpjpe_mm']} mm (mean-pose baseline "
            f"{result['mean_pose_baseline']['mpjpe_mm']} mm), PA-MPJPE {result['test']['pa_mpjpe_mm']} mm")
        ds_play = ds_mod.WindowDataset(test_takes, cfg, train=False, min_joint_fraction=0.0)   # partial skeletons too
        pp, _, _ = predict(net, ds_play, device)
        predictions.write_dataset(out_dir / 'predictions', ds_play, pp, run_name or out_dir.name,
                                  result['train_takes'], joints, cfg)
        log(f"predictions for playback: {out_dir / 'predictions'}")
    out_dir.mkdir(parents=True, exist_ok=True)
    torch.save({'state_dict': net.state_dict(), 'config': cfg, 'joints': joints, 'channels': ds_train.channels,
                'rows': R, 'cols': C, 'frame': fit_takes[0].frame, 'mean_pose': mean_pose, 'scale': scale,
                'bones': bones, 'bone_ranges': ranges, 'train_takes': result['train_takes'],
                'body_features': feats, 'model_kwargs': extra, 'mat_align': align},
               out_dir / 'model.pt')
    (out_dir / 'metrics.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description='Train a pressure -> 3D skeleton model on recorded takes.')
    ap.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    ap.add_argument('--sessions', type=Path, nargs='*', help='folders of takes (default: the recorder\'s sessions/)')
    ap.add_argument('--takes', nargs='*', help='only these take ids')
    ap.add_argument('--exclude', nargs='*', help='leave these take ids out')
    ap.add_argument('--split', choices=['take', 'subject'], default='take')
    ap.add_argument('--test', nargs='*', help='test take ids (--split take) or subjects (--split subject)')
    ap.add_argument('--cv', choices=['take', 'subject'], help='leave-one-out cross-validation over takes/subjects')
    ap.add_argument('--all', action='store_true', help='train on every take, no test set (the last bit of each '
                    'take still validates); for the model to use, once --cv has measured the recipe')
    ap.add_argument('--set', action='append', default=[], metavar='KEY=VALUE', help='override a config value')
    ap.add_argument('--name', default=None, help='run name (default: the config file name)')
    ap.add_argument('--runs', type=Path, default=ML / 'runs')
    args = ap.parse_args(argv)

    cfg = load_config(args.config, args.set)
    name = args.name or args.config.stem
    out = args.runs / f'{datetime.now():%Y%m%d-%H%M%S}_{name}'
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / 'log.txt', 'w')

    def log(msg):
        print(msg)
        logf.write(msg + '\n')
        logf.flush()

    (out / 'config.json').write_text(json.dumps(cfg, indent=2) + '\n')
    roots = args.sessions or [Path(cfg.get('data', {}).get('sessions') or takes_mod.DEFAULT_SESSIONS)]
    all_takes = load_takes(roots, cfg, args.takes, args.exclude, log)
    if not all_takes:
        raise SystemExit('No usable takes')
    log(f'{len(all_takes)} take(s): ' + ', '.join(f'{t.take_id} ({t.subject})' for t in all_takes))
    if args.cv:
        key = (lambda t: t.take_id) if args.cv == 'take' else (lambda t: t.subject)
        if args.cv == 'subject':
            ds_mod.split_takes(all_takes, 'subject', [])           # raises if a take has no subject
        groups = sorted({key(t) for t in all_takes})
        folds = []
        for g in groups:
            log(f'--- fold: test {args.cv} {g}')
            tr = [t for t in all_takes if key(t) != g]
            te = [t for t in all_takes if key(t) == g]
            folds.append({'held_out': g, **train_one(tr, te, cfg, out / f'fold_{g}', log,
                                                     run_name=f'{out.name}/fold_{g}')})
        tested = [f for f in folds if 'test' in f]
        summary = {'cv': args.cv, 'folds': len(folds),
                   'mean_test_mpjpe_mm': round(float(np.mean([f['test']['mpjpe_mm'] for f in tested])), 1),
                   'mean_baseline_mpjpe_mm': round(float(np.mean([f['mean_pose_baseline']['mpjpe_mm']
                                                                   for f in tested])), 1),
                   'per_fold': [{'held_out': f['held_out'], 'test_mpjpe_mm': f['test']['mpjpe_mm'],
                                 'baseline_mpjpe_mm': f['mean_pose_baseline']['mpjpe_mm']} for f in tested]}
        (out / 'metrics.json').write_text(json.dumps(summary, indent=2) + '\n')
        log(f"cross-validation ({args.cv}): test MPJPE {summary['mean_test_mpjpe_mm']} mm vs mean-pose "
            f"{summary['mean_baseline_mpjpe_mm']} mm over {len(tested)} folds")
    elif args.all:
        log('test takes: none (--all: every take trains; validation is the last part of each)')
        train_one(all_takes, [], cfg, out, log)
    else:
        tr, te = ds_mod.split_takes(all_takes, args.split, args.test)
        log(f"test takes: {', '.join(t.take_id for t in te) or 'none'}")
        train_one(tr, te, cfg, out, log)
    log(f'run folder: {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
