"""Pose metrics, numpy only. Inputs: pred, y (n, J, 3) metres; w (n, J), > 0 where the label exists.

  mpjpe_mm       mean per-joint position error (Intelligent Carpet reports this, in cm)
  pa_mpjpe_mm    the same after the best rotation + translation + scale per frame (Procrustes): pose shape only
  pck            share of joints within 50 / 100 / 150 mm
  per_axis_mm    mean absolute error along x, y, z (Intelligent Carpet's Figure 5 layout)
  per_joint_mm   mpjpe of each joint
"""
from __future__ import annotations

import numpy as np


def _valid(w):
    return np.asarray(w) > 0


def mpjpe(pred, y, w):
    v = _valid(w)
    e = np.linalg.norm(pred - y, axis=-1)
    return float(e[v].mean() * 1000) if v.any() else float('nan')


def per_joint(pred, y, w, names):
    v = _valid(w)
    e = np.linalg.norm(pred - y, axis=-1)
    return {n: (round(float(e[v[:, j], j].mean() * 1000), 1) if v[:, j].any() else None) for j, n in enumerate(names)}


def per_axis(pred, y, w):
    v = _valid(w)
    return [round(float(np.abs(pred[..., k] - y[..., k])[v].mean() * 1000), 1) if v.any() else None for k in range(3)]


def pck(pred, y, w, thresholds_mm=(50, 100, 150)):
    v = _valid(w)
    e = np.linalg.norm(pred - y, axis=-1)[v] * 1000
    return {f'pck@{t}mm': round(float((e <= t).mean()), 4) if e.size else None for t in thresholds_mm}


def procrustes(p, q):
    """p aligned to q by the best similarity transform (both (J, 3))."""
    mp, mq = p.mean(0), q.mean(0)
    a, b = p - mp, q - mq
    na = np.sqrt((a ** 2).sum())
    if na < 1e-9:
        return p
    u, s, vt = np.linalg.svd(a.T @ b)
    d = np.sign(np.linalg.det(u @ vt))
    s[-1] *= d
    u[:, -1] *= d
    R = u @ vt
    scale = s.sum() / na ** 2
    return scale * a @ R + mq


def pa_mpjpe(pred, y, w):
    v = _valid(w)
    errs = []
    for i in range(len(pred)):
        if v[i].sum() >= 3:
            al = procrustes(pred[i, v[i]], y[i, v[i]])
            errs.append(np.linalg.norm(al - y[i, v[i]], axis=-1))
    return float(np.concatenate(errs).mean() * 1000) if errs else float('nan')


def binary(guess, truth):
    """Yes/no calls against the truth (bool arrays): hit rates on each class, their mean (balanced accuracy, 0.5 =
    chance), precision and F1 of the yes calls."""
    g, t = np.asarray(guess, dtype=bool), np.asarray(truth, dtype=bool)
    tp, fp, fn, tn = (int((g & t).sum()), int((g & ~t).sum()), int((~g & t).sum()), int((~g & ~t).sum()))
    r = lambda a, b: round(a / b, 3) if b else None
    tpr, tnr, prec = r(tp, tp + fn), r(tn, tn + fp), r(tp, tp + fp)
    return {'tp': tp, 'fp': fp, 'fn': fn, 'tn': tn, 'recall': tpr, 'specificity': tnr, 'precision': prec,
            'balanced_accuracy': round((tpr + tnr) / 2, 3) if tpr is not None and tnr is not None else None,
            'f1': r(2 * tp, 2 * tp + fp + fn)}


def report(pred, y, w, names):
    return {'frames': int(len(pred)), 'mpjpe_mm': round(mpjpe(pred, y, w), 1),
            'pa_mpjpe_mm': round(pa_mpjpe(pred, y, w), 1), **pck(pred, y, w),
            'per_axis_mm': per_axis(pred, y, w), 'per_joint_mm': per_joint(pred, y, w, names)}
