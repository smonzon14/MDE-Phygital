"""Samples: a window of consecutive mat frames -> the skeleton at one of them.

A window is M consecutive frames from one gap-free run (no frame the board skipped inside it). Its target is
the skeleton at the middle of the scan of the LAST frame (target='last': causal, what a live system can do),
of the middle frame (target='center': uses a little of the future; better for offline reconstruction), or of
the frame k frames before the end (target=k: k frames of future, window-1-k of past).

Splits are by take or by subject, never by frame: neighbouring frames are nearly identical, so a frame-level
split would put copies of the test set in the training set.
"""
from __future__ import annotations

import numpy as np

from . import augment, clean, contact

# min_joint_fraction: the share of joints the camera skeleton must have at a window's target for validation, test
# and the metrics (scored frames). train_min_joint_fraction: the same for training windows (None = the same
# gate); lower keeps partial skeletons in training, and the masked loss learns from the joints they do have.
DATA_DEFAULTS = {'window': 13, 'target': 4, 'stride': 1, 'min_joint_fraction': 0.8, 'train_min_joint_fraction': None}

# model.body: the subject's measurements given to the model, each as (value - centre) / spread. Fixed adult
# centres rather than training-set statistics: with a few people those would be a few points.
BODY_FEATURES = {'height': ('height_cm', 170.0, 10.0), 'weight': ('weight_kg', 70.0, 15.0)}


def data_settings(cfg):
    return dict(DATA_DEFAULTS, **(cfg.get('data') or {}))


def support_on(cfg):
    """train.support_weight > 0: the model also learns hand contact (posture.SUPPORT), so samples carry it."""
    return float((cfg.get('train') or {}).get('support_weight') or 0) > 0


def body_features(cfg):
    """The model.body list (e.g. ["height", "weight"]); [] = the model sees pressure only."""
    feats = list((cfg.get('model') or {}).get('body') or [])
    unknown = [f for f in feats if f not in BODY_FEATURES]
    if unknown:
        raise ValueError(f'model.body: unknown {", ".join(map(repr, unknown))} (known: {", ".join(BODY_FEATURES)})')
    return feats


def body_vector(body, feats, rng=None, jitter=None):
    """Normalised features for one subject; with rng + jitter settings, Gaussian noise first (training)."""
    out = []
    for f in feats:
        key, centre, spread = BODY_FEATURES[f]
        v = float(body[key])
        if rng is not None and jitter:
            v += rng.normal(0, float(jitter.get(key, 0.0)))
        out.append((v - centre) / spread)
    return np.asarray(out, dtype=np.float32)


def check_body(takes, feats):
    """Raise if a take's subject has no measurement the model needs."""
    if not feats:
        return
    keys = [BODY_FEATURES[f][0] for f in feats]
    missing = sorted({t.subject for t in takes if not t.body or any(t.body.get(k) is None for k in keys)})
    if missing:
        raise ValueError(f'model.body needs {", ".join(keys)} for every subject; missing for: {", ".join(missing)}. '
                         'Add them to subjects.json in the sessions folder ({"Name": {"height_cm": .., "weight_kg": ..}}).')


def window_shape(window, target):
    """(frames before the target, frames after it) in a window. target: 'last' (0 after), 'center', or an
    integer number of frames after the target (e.g. window 13, target 4: 8 before, 4 after)."""
    window = int(window)
    if window < 1:
        raise ValueError(f'data.window must be at least 1, not {window}')
    if target == 'last':
        ahead = 0
    elif target == 'center':
        ahead = window - 1 - window // 2
    elif isinstance(target, int) and not isinstance(target, bool) and 0 <= target < window:
        ahead = target
    else:
        raise ValueError(f"data.target: 'last', 'center' or a number of frames after the target (0 to "
                         f'{window - 1} for a {window}-frame window), not {target!r}')
    return window - 1 - ahead, ahead


def sample_index(td, window, target, stride, min_fraction, in_contact=None):
    """(frame of the target, first frame of the window) for every usable window of one take. in_contact (n,)
    bool, from contact.window_contact: only windows with someone on the mat (None = all)."""
    out = []
    back, ahead = window_shape(window, target)
    good = (td.target_w > 0).mean(axis=1) >= min_fraction
    for i in range(back, td.n - ahead, stride):
        start, end = i - back, i + ahead
        if td.run_start[end] <= start and good[i] and (in_contact is None or in_contact[i]):
            out.append((i, start))
    return out


def take_contact(td, cfg):
    """(n,) bool for one take: the window ending at (or centred on) each frame has a touch (contact.py: someone
    touching the mat, or on it); None = no gate."""
    s = contact.settings(cfg)
    if s is None:
        return None
    d = data_settings(cfg)
    return contact.window_contact(contact.frame_touch(td.frames, s), *window_shape(d['window'], d['target']))


class WindowDataset:
    """Indexable: item k -> dict(x (channels, R, C) float32, y (J, 3) float32, w (J,) float32, take, frame), plus
    b (F,) float32, the subject's body features, when model.body asks for them; s, sk (4,) float32, hand contact
    (posture.SUPPORT, from the target skeleton after augmentation) and whether it is known, when
    train.support_weight > 0 (takes without a mat registration: unknown).
    y is in metres in the take's frame; weights are 0 where the joint is missing (y then holds 0).
    Only windows with someone on the mat (data.contact, see contact.py); off_mat counts the labelled windows left
    out for that. The share of joints the camera skeleton must have at the target is data.min_joint_fraction, or
    data.train_min_joint_fraction for a training set (train=True) when set; min_joint_fraction overrides both:
    0 keeps every window on the mat, labelled or not (predictions for playback)."""

    def __init__(self, takes, cfg, train=False, seed=0, min_joint_fraction=None):
        self.takes = takes
        self.cfg = cfg
        self.d = data_settings(cfg)
        if min_joint_fraction is None and train and self.d.get('train_min_joint_fraction') is not None:
            min_joint_fraction = self.d['train_min_joint_fraction']
        if min_joint_fraction is not None:
            self.d['min_joint_fraction'] = float(min_joint_fraction)
        self.clean = clean.settings(cfg)
        self.train = train
        self.rng = np.random.default_rng(seed)
        self.items = []
        self.off_mat = 0
        for t, td in enumerate(takes):
            args = (td, self.d['window'], self.d['target'], self.d['stride'], self.d['min_joint_fraction'])
            on = take_contact(td, cfg)
            kept = sample_index(*args, in_contact=on)
            if on is not None:
                self.off_mat += len(sample_index(*args)) - len(kept)
            self.items += [(t, i, start) for i, start in kept]
        joints = takes[0].joints if takes else []
        self.aug = augment.Augmenter(cfg, joints, self.rng) if train else None
        aug = augment.settings(cfg)
        self.jitter = aug['time_jitter']
        self.body_jitter = aug['body_jitter']
        self.channels = clean.channels(self.d['window'], self.clean)
        self.body_feats = body_features(cfg)
        check_body(takes, self.body_feats)
        self.body = [body_vector(td.body, self.body_feats) if self.body_feats else None for td in takes]
        self.support_up = None
        if support_on(cfg):
            from . import posture
            self.support_up = [None if td.mat is None else
                               posture.up_sign(td.mat.to_mat(np.where((td.target_w > 0)[..., None], td.target_xyz,
                                                                      np.nan)), {n: i for i, n in enumerate(td.joints)})
                               for td in takes]

    def __len__(self):
        return len(self.items)

    def __getitem__(self, k):
        t, i, start = self.items[k]
        td = self.takes[t]
        x = td.frames[start:start + self.d['window']].astype(np.float32)
        y, w = td.target_xyz[i], td.target_w[i]
        if self.train and self.jitter['p'] > 0 and self.rng.random() < self.jitter['p']:
            dt = self.rng.uniform(-1, 1) * self.jitter['ms'] * 1e6
            yy, ww = td.targets_at(np.array([td.t_mid_ns[i] + dt]))
            if (ww[0] > 0).mean() >= self.d['min_joint_fraction']:
                y, w = yy[0], ww[0]
        if self.aug is not None:
            x, y, w = self.aug(x, y, w, geometry=td.mat, circuit=td.circuit, saturation_mv=td.saturation_mv)
        xin = clean.encode(x, self.clean, td.saturation_mv, td.circuit)
        item = {}
        if self.support_up is not None:
            if self.support_up[t] is None:
                item['s'] = item['sk'] = np.zeros(4, dtype=np.float32)
            else:
                from . import posture
                lab, kn = posture.support_targets(y, w, td.mat, td.joints, up=self.support_up[t])
                item['s'], item['sk'] = lab[0], kn[0]
        y = np.nan_to_num(np.asarray(y, dtype=np.float32))
        item.update({'x': xin, 'y': y, 'w': np.asarray(w, dtype=np.float32), 'take': t, 'frame': i})
        if self.body_feats:
            bj = self.body_jitter
            noisy = self.train and bj['p'] > 0 and self.rng.random() < bj['p']
            item['b'] = body_vector(td.body, self.body_feats, self.rng, bj) if noisy else self.body[t]
        return item

    def targets(self):
        """All (y, w) without augmentation, for normalisation statistics."""
        ys = np.stack([self.takes[t].target_xyz[i] for t, i, _ in self.items])
        ws = np.stack([self.takes[t].target_w[i] for t, i, _ in self.items])
        return ys, ws


def target_stats(ys, ws):
    """Per-joint mean position (the 'mean pose' baseline the model must beat) and overall spread."""
    valid = (ws > 0)[..., None]
    mean = np.where(valid, ys, 0).sum(0) / np.maximum(valid.sum(0), 1)
    dev = np.where(valid, ys - mean, 0)
    std = float(np.sqrt((dev ** 2).sum() / max(valid.sum() * 3, 1)))
    return mean.astype(np.float32), max(std, 1e-3)


def bone_ranges(ys, ws, bones, lo=3.0, hi=97.0):
    """Each bone's length range in the training targets (3rd-97th percentile, as Intelligent Carpet uses)."""
    out = []
    for a, b in bones:
        ok = (ws[:, a] > 0) & (ws[:, b] > 0)
        if ok.sum() < 10:
            out.append((0.0, 10.0))
            continue
        L = np.linalg.norm(ys[ok, a] - ys[ok, b], axis=1)
        out.append((float(np.percentile(L, lo)), float(np.percentile(L, hi))))
    return out


def split_takes(takes, mode='take', test=None, val_fraction=0.1):
    """(train, test) TakeData lists. mode 'take': `test` lists take ids; 'subject': `test` lists subjects.
    Without `test`, the last ~20% of takes (by name, i.e. time) are the test set."""
    if mode == 'subject':
        unknown = [t.take_id for t in takes if t.subject == 'unknown']
        if unknown:
            raise ValueError(f'subject split, but these takes have no subject: {", ".join(unknown)} '
                             '(set it on the dashboard: Recent takes, + subject)')
        test = set(test or [])
        return [t for t in takes if t.subject not in test], [t for t in takes if t.subject in test]
    if test:
        test = set(test)
        return [t for t in takes if t.take_id not in test], [t for t in takes if t.take_id in test]
    ordered = sorted(takes, key=lambda t: t.take_id)
    n_test = max(1, round(len(ordered) * 0.2)) if len(ordered) > 1 else 0
    return ordered[:len(ordered) - n_test], ordered[len(ordered) - n_test:]


def holdout_val(takes, fraction=0.1):
    """Validation set from the training takes without leakage: the last `fraction` of each take, as separate
    take objects (frames, targets and runs cut at the boundary)."""
    import copy
    train, val = [], []
    for td in takes:
        cut = int(td.n * (1 - fraction))
        if cut < 20 or td.n - cut < 20:
            train.append(td)
            continue
        a, b = copy.copy(td), copy.copy(td)
        for part, sl in ((a, slice(0, cut)), (b, slice(cut, td.n))):
            part.frames = td.frames[sl]
            part.t_mid_ns = td.t_mid_ns[sl]
            part.time_quality = td.time_quality[sl]
            if td.filled is not None:
                part.filled = td.filled[sl]
            part.target_xyz = td.target_xyz[sl]
            part.target_w = td.target_w[sl]
            rs = td.run_start[sl] - sl.start
            part.run_start = np.maximum(rs, 0)
        train.append(a)
        val.append(b)
    return train, val
