"""Posture and movement events from a 3D skeleton over the mat, without labelled data.

    .venv/bin/python -m mat2pose.posture                    # every take's camera skeleton -> <take>/posture.json
    .venv/bin/python -m mat2pose.posture --check            # are the thresholds still in the data's gaps?
    .venv/bin/python -m mat2pose.posture --run runs/<run>   # also a model's predicted skeletons, scored against the
                                                            # camera's labels; -> <run>/predictions/<take>.posture.json

Every label is a geometric definition, so nothing is trained and nobody labels frames. All of it is measured in
the take's fitted mat frame (mat.json), height = away from the mattress:

- Trunk elevation: the angle of hips-to-shoulders (mid-points) above the mattress plane. Lying is 0, upright 90.
- Torso roll about that axis, for lying: the chest direction (left-right shoulder and hip lines x the trunk) against
  up, in 45 degree sectors, the convention of chest-worn sensors in sleep studies: back (chest up), stomach (down),
  left / right side (that shoulder down). The pose detector sometimes swaps left and right, which would turn a back
  into a stomach. The nose is always in front of the chest (facing up or down), so when it is behind the chest the
  sides are taken as swapped and the roll is turned 180 degrees.
- Hip height above the mattress, and the lowest ankle (below the mattress: legs over the edge).

Thresholds sit in the gaps of the 2026-11/12 camera skeletons (23 takes, every 4th frame, --check re-measures):
trunk elevation has one cluster within 5 degrees of flat (lying, 33% of frames) and one at 80-90 (upright), with a
thin, even spread between 20 and 60; with the trunk upright, the hips are -6..+6 cm from the mattress (sitting,
always on the mat) or 30..56 cm above it (standing beside the bed, never on the mat) and almost never in between;
sitting, the lowest ankle is 30-40 cm below the mattress (feet on the floor) in 90% of frames.

Postures (per mat frame, then bouts shorter than min_bout_s are absorbed by their neighbours):
  back / left side / right side / stomach   trunk under lying_max_deg
  reclined                                  between lying and upright: propped up, or partway through a movement
  sitting in bed / sitting at edge          trunk at least upright_min_deg, hips under stand_hip_m; feet below
                                            feet_down_m = at the edge
  standing                                  hips at least stand_hip_m, trunk upright or part-way (bending over
                                            beside the bed)

Events (from the bouts and the raw signals):
  turn            lying on one side, then another (each held at least min_turn_bout_s)
  sit_up          lying, then sitting: from the trunk leaving the lying band to reaching upright; peak trunk speed,
                  whether it went through side-lying (rolled first), which hands pushed on the mattress and which
                  forearms were pressed into it (each both / left / right / none)
  sit_up_attempt  the trunk rose past lying_max + 15 degrees and went back down without reaching upright
  lie_down        sitting, then lying
  edge_sit        a bout of sitting at the edge: duration, trunk sway (sd of the shoulders' position in the bed
                  plane)
  stand_up        contact with the mat breaks for at least lift_min_s while the person was sitting (or reclined):
                  seat-off from the mat (its load under 20% of the sitting load), then from the skeleton the forward
                  lean (onset to seat-off) and the rise (seat-off to upright), peak forward lean, hands and
                  forearms on the mattress around seat-off

Arms: a hand pushes when its wrist is at the mattress surface (support_floor_m below to wrist_mattress_m above:
wrist heights while someone is on the bed tail off at 20 cm below, under 0.5% of frames lower) with the forearm
pointing into the bed at hand_forearm_deg or steeper (at seat-off 96% of planted hands are steeper than 45 deg, elbow
16-19 cm up); a forearm is pressed into the mattress when wrist and elbow are both at the surface and the forearm
is flatter (propping on it, or the arm along the mattress in a roll). No limit on how far from the body.
  sit_down        contact back after a stand-up: how long the person stood, the posture they settled into, how
                  quickly the mat took their weight, the forward lean, the hands and forearms on the mattress
                  around touchdown, and (with the skeleton before touchdown: the cameras') the descent from
                  standing height
  exit / return   contact gone for at least exit_min_s (with or without a stand-up: off the bed); back on the mat
                  other than by sitting down
  rise_attempt    while sitting at the edge, the hips lift 5 cm or more AND the mat's load falls by 30% or more,
                  after a forward lean, then both come back without standing (two sensors agreeing); or the body
                  leaves the mat briefly but the skeleton shows the hips never reached standing height.
                  rise_attempt_possible: only one sensor. The clinical counterpart is the Tinetti balance item
                  "attempts to arise"
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np

from . import contact as contact_mod, takes as takes_mod

VERSION = 1
NAMES = ['unknown', 'back', 'left side', 'right side', 'stomach', 'reclined', 'sitting in bed', 'sitting at edge',
         'standing']
UNKNOWN, BACK, LEFT, RIGHT, STOMACH, RECLINED, SIT_BED, SIT_EDGE, STANDING = range(9)
LYING = (BACK, LEFT, RIGHT, STOMACH)
SITTING = (SIT_BED, SIT_EDGE)
COLORS = {'unknown': '#00000000', 'back': '#3d7be0', 'left side': '#33b38a', 'right side': '#c79a2c',
          'stomach': '#9a5cd6', 'reclined': '#7d8a99', 'sitting in bed': '#d6714f', 'sitting at edge': '#e0457b',
          'standing': '#e9e4d8'}

DEFAULTS = {
    'lying_max_deg': 20.0, 'upright_min_deg': 60.0, 'stand_hip_m': 0.20, 'feet_down_m': -0.15,
    'roll_sector_deg': 45.0, 'swap_nose_m': 0.03,
    'min_bout_s': 1.0, 'min_turn_bout_s': 3.0, 'max_reclined_s': 20.0,
    'wrist_mattress_m': 0.07, 'support_floor_m': -0.20, 'hand_forearm_deg': 40.0, 'arms_share': 0.3,
    'seat_off_m': 0.05, 'seat_off_load': 0.2, 'attempt_lift_m': 0.05, 'attempt_unload': 0.3, 'attempt_max_s': 8.0,
    'attempt_min_s': 0.6, 'attempt_lean_deg': 10.0,
    'exit_min_s': 3.0, 'lift_min_s': 0.5, 'smooth_s': 0.35,
}


# ---------------------------------------------------------------------------------------------- signals
def _runmed(x, n):
    """Running median over n samples (odd), NaN-aware; NaN where the whole window is NaN."""
    x = np.asarray(x, dtype=np.float64)
    if n <= 1 or len(x) < n:
        return x.copy()
    h = n // 2
    pad = np.r_[np.full(h, np.nan), x, np.full(h, np.nan)]
    win = np.lib.stride_tricks.sliding_window_view(pad, n)
    out = np.full(len(x), np.nan)
    ok = np.isfinite(win).any(1)
    out[ok] = np.nanmedian(win[ok], axis=1)
    return out


def _rate(x, t):
    """d x / d t by central differences (NaN-aware)."""
    x = np.asarray(x, dtype=np.float64)
    if len(x) < 3:
        return np.zeros_like(x)
    d = np.full(len(x), np.nan)
    d[1:-1] = (x[2:] - x[:-2]) / np.maximum(t[2:] - t[:-2], 1e-6)
    return d


def mat_load(frames, s=None):
    """Summed pressure per frame (mV over cells above floor_mv, each capped at clip_mv): the contact gate's total."""
    s = s or contact_mod.DEFAULTS
    out = np.empty(len(frames))
    for k in range(0, len(frames), 4096):
        f = np.asarray(frames[k:k + 4096], dtype=np.float32)
        out[k:k + 4096] = np.where(f > s['floor_mv'], np.minimum(f, s['clip_mv']), 0).sum((1, 2))
    return out


SUPPORT = ('hand_left', 'hand_right', 'forearm_left', 'forearm_right')


def up_sign(q, J):
    """+1 when the mat's z axis points away from the mattress towards the person (the shoulders are above the
    mattress in every posture), else -1. q (n, J, 3) in mat axes, NaN = unknown."""
    if 'left_shoulder' not in J or 'right_shoulder' not in J:
        return 1.0
    sh = (q[:, J['left_shoulder']] + q[:, J['right_shoulder']]) / 2
    zs = sh[:, 2][np.isfinite(sh[:, 2])]
    return -1.0 if len(zs) and np.median(zs) < 0 else 1.0


def arm_support(q, J, up, th=None):
    """How each arm bears on the mattress, by the skeleton's own left / right joint labels. The wrist is at the
    mattress surface (between support_floor_m below it, where it is pressed in or grips the edge, and
    wrist_mattress_m above; lower is an arm hanging off the side), and then either the forearm points into the bed
    at hand_forearm_deg or steeper (a hand pushing), or the elbow is down there too with the forearm flatter (the
    forearm pressed into the mattress, propping). q (n, J, 3) in mat axes, NaN = unknown. Returns ({side: hand},
    {side: forearm}, {side: known}) of (n,) bool; known = that side's wrist and elbow are both there."""
    th = dict(DEFAULTS, **(th or {}))
    n = len(q)
    hand, fore, known = {}, {}, {}
    for side in ('left', 'right'):
        hand[side] = fore[side] = known[side] = np.zeros(n, dtype=bool)
        if f'{side}_wrist' in J and f'{side}_elbow' in J:
            wq, eq = q[:, J[f'{side}_wrist']], q[:, J[f'{side}_elbow']]
            wh, eh = wq[:, 2] * up, eq[:, 2] * up
            fa = wq - eq
            with np.errstate(invalid='ignore', divide='ignore'):
                ang = np.degrees(np.arcsin(np.clip(fa[:, 2] * up / np.linalg.norm(fa, axis=1), -1, 1)))
                down = (wh >= th['support_floor_m']) & (wh < th['wrist_mattress_m'])
                hand[side] = down & (ang <= -th['hand_forearm_deg'])
                fore[side] = (down & (ang > -th['hand_forearm_deg']) & (eh >= th['support_floor_m'])
                              & (eh < th['wrist_mattress_m']))
            known[side] = np.isfinite(wq).all(1) & np.isfinite(eq).all(1)
    return hand, fore, known


def support_targets(xyz, w, mat, joints, up=None, th=None):
    """Training targets for a model's hand-contact output: (labels (n, 4), known (n, 4)) float32 in SUPPORT order,
    from skeletons xyz (n, J, 3) in the same frame as `mat`, w (n, J) > 0 where a joint is known. The skeleton's own
    left / right labels (no swap check), like the joints the model learns. up: up_sign for the take (from its
    whole skeleton) when known; else from these frames."""
    J = {n: i for i, n in enumerate(joints)}
    xyz = np.asarray(xyz, dtype=np.float64).copy()
    if xyz.ndim == 2:
        xyz, w = xyz[None], np.asarray(w)[None]
    xyz[np.asarray(w) <= 0] = np.nan
    q = mat.to_mat(xyz)
    hand, fore, known = arm_support(q, J, up_sign(q, J) if up is None else up, th)
    lab = np.stack([hand['left'], hand['right'], fore['left'], fore['right']], 1).astype(np.float32)
    kn = np.stack([known['left'], known['right'], known['left'], known['right']], 1).astype(np.float32)
    return lab, kn


def features(t_s, xyz, w, mat, joints, th=None, support=None):
    """Per-frame signals from a skeleton (n, J, 3) in the same frame as `mat` (MatGeometry). w (n, J): > 0 where a
    joint is known (None: all known). support (n, 4): a model's hand-contact probabilities (SUPPORT) to use instead
    of the geometric arm gate. Returns a dict of (n,) arrays (NaN where unknown)."""
    th = dict(DEFAULTS, **(th or {}))
    J = {n: i for i, n in enumerate(joints)}
    xyz = np.asarray(xyz, dtype=np.float64).copy()
    if w is not None:
        xyz[np.asarray(w) <= 0] = np.nan
    q = mat.to_mat(xyz)                                    # mat axes: x along the bed, y across, z the mat normal
    t = np.asarray(t_s, dtype=np.float64)
    ls, rs, lh, rh = (q[:, J[k]] for k in ('left_shoulder', 'right_shoulder', 'left_hip', 'right_hip'))
    sh, hp = (ls + rs) / 2, (lh + rh) / 2
    # which way is up: the shoulders are above the mattress in every posture
    zs = sh[:, 2][np.isfinite(sh[:, 2])]
    up = -1.0 if len(zs) and np.median(zs) < 0 else 1.0
    s = sh - hp                                            # trunk, headward
    a = (ls - rs) + (lh - rh)                              # towards the person's left
    f = np.cross(a, s)                                     # chest direction (mat axes are right-handed)
    sn = s / np.linalg.norm(s, axis=1, keepdims=True)
    an = a / np.linalg.norm(a, axis=1, keepdims=True)
    fn = f / np.linalg.norm(f, axis=1, keepdims=True)
    elev = np.degrees(np.arcsin(np.clip(sn[:, 2] * up, -1, 1)))
    nose = q[:, J['nose']] if 'nose' in J else np.full_like(sh, np.nan)
    nose_f = ((nose - sh) * fn).sum(1)
    swapped = nose_f < -th['swap_nose_m']
    sign = np.where(swapped, -1.0, 1.0)
    roll = np.degrees(np.arctan2(-an[:, 2] * up * sign, fn[:, 2] * up * sign))
    hip_h = hp[:, 2] * up
    ank = [q[:, J[k], 2] * up for k in ('left_ankle', 'right_ankle') if k in J]
    feet_h = np.nanmin(np.stack(ank), 0) if ank else np.full(len(t), np.nan)
    # how each arm bears on the mattress (arm_support); where the skeleton's sides are swapped (the nose check
    # above), so are the arms. support (n, 4): a model's own hand-contact output (SUPPORT order, probabilities for
    # the skeleton's joint labels, like the gate before the swap) used instead of the gate.
    hand, fore, known = arm_support(q, J, up, th)
    if support is not None:
        p = np.asarray(support, dtype=np.float64) >= 0.5
        hand, fore = {'left': p[:, 0], 'right': p[:, 1]}, {'left': p[:, 2], 'right': p[:, 3]}
    sw = lambda d, s_: np.where(swapped, d['right' if s_ == 'left' else 'left'], d[s_])
    hand_l, hand_r, fore_l, fore_r = sw(hand, 'left'), sw(hand, 'right'), sw(fore, 'left'), sw(fore, 'right')
    speed = np.nanmean(np.linalg.norm(np.diff(q, axis=0), axis=2), axis=1) / np.maximum(np.diff(t), 1e-6)
    speed = np.r_[speed, speed[-1:]] if len(speed) else np.zeros(len(t))
    n = max(1, int(round(th['smooth_s'] / max(np.median(np.diff(t)) if len(t) > 1 else 0.065, 1e-3))) | 1)
    valid = np.isfinite(elev)
    return {'t': t, 'valid': valid, 'elev': elev, 'elev_s': _runmed(elev, n), 'roll': roll, 'swapped': swapped,
            'hip_h': hip_h, 'hip_s': _runmed(hip_h, n), 'feet_h': feet_h,
            'hand_l': hand_l, 'hand_r': hand_r, 'forearm_l': fore_l, 'forearm_r': fore_r,
            'arm_known_l': sw(known, 'left'), 'arm_known_r': sw(known, 'right'),
            'speed': _runmed(speed, n), 'sh_xy': sh[:, :2], 'up': up}


# ---------------------------------------------------------------------------------------------- postures
def classify(feat, th=None):
    """Posture code per frame (NAMES), before smoothing."""
    th = dict(DEFAULTS, **(th or {}))
    e, r, hh = feat['elev_s'], feat['roll'], feat['hip_s']
    feet = _ffill(feat['feet_h'], feat['t'], 2.0)
    out = np.full(len(e), UNKNOWN, dtype=np.int8)
    lying = feat['valid'] & (e < th['lying_max_deg'])
    sec = th['roll_sector_deg']
    out[lying & (np.abs(r) <= sec)] = BACK
    out[lying & (np.abs(r) >= 180 - sec)] = STOMACH
    out[lying & (r > sec) & (r < 180 - sec)] = LEFT
    out[lying & (r < -sec) & (r > -180 + sec)] = RIGHT
    out[feat['valid'] & (e >= th['lying_max_deg']) & (e < th['upright_min_deg'])] = RECLINED
    upright = feat['valid'] & (e >= th['upright_min_deg'])
    standing = upright & (hh >= th['stand_hip_m'])
    sitting = upright & ~standing
    out[sitting & (feet < th['feet_down_m'])] = SIT_EDGE
    out[sitting & (feet >= th['feet_down_m'])] = SIT_BED
    out[sitting & ~np.isfinite(feet)] = SIT_EDGE              # feet unseen: edge sitting is 90% of sitting
    out[standing] = STANDING
    # hips at standing height with the trunk part-way: bending over beside the bed, not reclining in it
    out[feat['valid'] & (e >= th['lying_max_deg']) & (e < th['upright_min_deg']) & (hh >= th['stand_hip_m'])] = STANDING
    return out


def _ffill(x, t, max_s):
    """Carry the last finite value forward over gaps up to max_s seconds."""
    x = np.asarray(x, dtype=np.float64).copy()
    last, last_t = np.nan, -np.inf
    for i in range(len(x)):
        if np.isfinite(x[i]):
            last, last_t = x[i], t[i]
        elif np.isfinite(last) and t[i] - last_t <= max_s:
            x[i] = last
    return x


def runs(codes):
    """[(start index, end index exclusive, code), ...]"""
    codes = np.asarray(codes)
    if not len(codes):
        return []
    cut = np.flatnonzero(np.diff(codes)) + 1
    starts, ends = np.r_[0, cut], np.r_[cut, len(codes)]
    return [(int(a), int(b), int(codes[a])) for a, b in zip(starts, ends)]


def smooth(codes, t, min_bout_s=DEFAULTS['min_bout_s']):
    """Bouts shorter than min_bout_s take the label of their longer known neighbour; short unknown gaps are filled
    the same way, long ones stay unknown."""
    codes = np.asarray(codes).copy()
    if len(codes) < 2:
        return codes
    t = np.asarray(t, dtype=np.float64)
    t_end = np.r_[t, t[-1] + float(np.median(np.diff(t)))]
    for _ in range(20):
        rs = runs(codes)
        dur = [t_end[b] - t_end[a] for a, b, _ in rs]
        changed = False
        for k, (a, b, c) in enumerate(rs):
            if dur[k] >= min_bout_s:
                continue
            nb = [(dur[j], rs[j][2]) for j in (k - 1, k + 1) if 0 <= j < len(rs) and rs[j][2] != UNKNOWN]
            if nb and max(nb)[1] != c:
                codes[a:b] = max(nb)[1]
                changed = True
        if not changed:
            break
    return codes


# ---------------------------------------------------------------------------------------------- events
ARMS = ('none', 'left', 'right', 'both')


def _which(left, right, sl, share):
    l = bool(left[sl].mean() >= share) if len(left[sl]) else False
    r = bool(right[sl].mean() >= share) if len(right[sl]) else False
    return 'both' if l and r else 'left' if l else 'right' if r else 'none'


def arms_in(feat, sl, share):
    """Over the frames sl, which hands pushed on the mattress and which forearms were pressed into it, each
    'both' / 'left' / 'right' / 'none' (that arm doing it in at least `share` of the frames; a hand push wins
    over a forearm for the same arm)."""
    hands = _which(feat['hand_l'], feat['hand_r'], sl, share)
    fl = feat['forearm_l'] & ~feat['hand_l']
    fr = feat['forearm_r'] & ~feat['hand_r']
    fore = _which(fl, fr, sl, share)
    # an arm counted as a hand is not also a forearm
    if fore in ('left', 'both') and hands in ('left', 'both'):
        fore = 'right' if fore == 'both' else 'none'
    if fore in ('right', 'both') and hands in ('right', 'both'):
        fore = 'left' if fore == 'both' else 'none'
    return {'hands': hands, 'forearms': fore}


def _bouts(codes, t):
    return [{'start': float(t[a]), 'end': float(t[b - 1]), 'i0': a, 'i1': b, 'code': c} for a, b, c in runs(codes)]


def detect_events(feat, codes, load=None, contact=None, th=None, t_end=None):
    """Events (see the module doc) from smoothed posture codes and the per-frame signals. load / contact: the mat's
    summed pressure and contact gate per frame (None: not used). t_end: when the recording ended, if after the last
    frame (a model's frames stop soon after the person leaves the mat)."""
    th = dict(DEFAULTS, **(th or {}))
    t, e, hh = feat['t'], feat['elev_s'], feat['hip_s']
    de = _rate(e, t)
    dh = _rate(hh, t)
    bouts = [b for b in _bouts(codes, t) if b['code'] != UNKNOWN]
    ev = []

    def r1(x):
        return None if x is None or not np.isfinite(x) else round(float(x), 2)

    # turns: lying bouts (each long enough) on different sides, with only short non-lying stretches between
    lying = [b for b in bouts if b['code'] in LYING and b['end'] - b['start'] >= th['min_turn_bout_s']]
    for p, n in zip(lying, lying[1:]):
        if n['code'] != p['code'] and n['start'] - p['end'] <= th['max_reclined_s']:
            ev.append({'type': 'turn', 't': r1(n['start']), 'from': NAMES[p['code']], 'to': NAMES[n['code']]})
    # sit-ups, attempts and lie-downs: lying -> (reclined) -> sitting, and back
    for k, b in enumerate(bouts):
        if b['code'] not in LYING:
            continue
        j = k + 1
        while j < len(bouts) and bouts[j]['code'] == RECLINED and bouts[j]['end'] - bouts[j]['start'] <= th['max_reclined_s']:
            j += 1
        if j >= len(bouts):
            continue
        nxt = bouts[j]
        if nxt['code'] in SITTING or nxt['code'] == STANDING:
            i0 = b['i1'] - 1
            while i0 > b['i0'] and not (e[i0] < th['lying_max_deg']):
                i0 -= 1
            i1 = nxt['i0']
            while i1 < nxt['i1'] - 1 and not (e[i1] >= th['upright_min_deg']):
                i1 += 1
            seg = slice(i0, i1 + 1)
            pre = slice(max(b['i0'], i0 - int(3 / max(np.median(np.diff(t)), 1e-3))), i0 + 1)
            # on to sitting at the edge (legs over), if that follows within max_reclined_s
            k_edge = next((x['i0'] for x in bouts[j:j + 4] if x['code'] == SIT_EDGE
                           and t[x['i0']] - t[i0] <= th['max_reclined_s']), None)
            ev.append({'type': 'sit_up', 't': r1(t[i0]), 'end': r1(t[i1]), 'duration_s': r1(t[i1] - t[i0]),
                       'to_edge_s': r1(t[k_edge] - t[i0]) if k_edge is not None else None,
                       'peak_trunk_deg_s': r1(np.nanmax(de[seg]) if np.isfinite(de[seg]).any() else np.nan),
                       'from': NAMES[b['code']], 'to': NAMES[nxt['code']],
                       'rolled_first': bool(b['code'] in (LEFT, RIGHT) or (np.abs(feat['roll'][pre]) > th['roll_sector_deg']).mean() > 0.5),
                       **arms_in(feat, seg, th['arms_share'])})
        elif nxt['code'] in LYING and j > k + 1:
            mid = slice(b['i1'], nxt['i0'])
            peak = np.nanmax(e[mid]) if np.isfinite(e[mid]).any() else np.nan
            if peak >= th['lying_max_deg'] + 15:
                ev.append({'type': 'sit_up_attempt', 't': r1(t[b['i1']]), 'end': r1(t[nxt['i0']]),
                           'peak_trunk_deg': r1(peak)})
    for k, b in enumerate(bouts):
        if b['code'] not in SITTING:
            continue
        j = k + 1
        while j < len(bouts) and bouts[j]['code'] == RECLINED and bouts[j]['end'] - bouts[j]['start'] <= th['max_reclined_s']:
            j += 1
        if j < len(bouts) and bouts[j]['code'] in LYING:
            ev.append({'type': 'lie_down', 't': r1(b['end']), 'end': r1(bouts[j]['start']),
                       'duration_s': r1(bouts[j]['start'] - b['end']), 'to': NAMES[bouts[j]['code']]})
    # stand-ups and exits, anchored on the mat: an exit is a stretch of at least exit_min_s without contact (or
    # without frames: a model predicts only near contact); the stand-up is what led to it
    dtm = max(float(np.median(np.diff(t))), 1e-3) if len(t) > 1 else 0.065
    on = np.ones(len(t), dtype=bool) if contact is None else np.asarray(contact, dtype=bool)
    nf = lambda sec: max(1, int(round(sec / dtm)))
    seat_offs = []
    if contact is not None:
        # every break in contact of at least lift_min_s: a stand-up when the person was sitting (or reclined, or
        # standing at the edge) just before; an exit when it lasts exit_min_s, else a sit-down when contact
        # returns; and when the skeleton shows the hips never reached standing height, a failed rise instead
        idx_on = np.flatnonzero(on)
        last = max(float(t[-1]), t_end if t_end is not None else -np.inf)
        gaps = [(int(x), int(y)) for x, y in zip(idx_on[:-1], idx_on[1:]) if t[y] - t[x] >= th['lift_min_s']]
        if len(idx_on) and last - t[idx_on[-1]] >= th['lift_min_s']:
            gaps.append((int(idx_on[-1]), None))
        for k_last, k_back in gaps:
            away = (t[k_back] if k_back is not None else last) - t[k_last]
            su = _stand_up(feat, codes, load, on, k_last, th, nf)
            if su is not None:
                seat_offs.append(su.pop('_k_off'))
                partial, lift = su.pop('_partial'), su.pop('_lift_cm', None)
                if partial and away < th['exit_min_s']:
                    ev.append({'type': 'rise_attempt', 't': r1(su['t']),
                               'end': r1(t[k_back]) if k_back is not None else None, 'duration_s': r1(away),
                               'hip_lift_cm': r1(lift), 'lean_deg': r1(su.get('peak_lean_deg')), 'unload': 1.0,
                               'reached_standing_height': False, 'by': 'skeleton+mat'})
                    continue
                ev.append({k: (r1(v) if isinstance(v, float) else v) for k, v in su.items()})
            if away >= th['exit_min_s']:
                ev.append({'type': 'exit', 't': r1(t[k_last]), 'away_s': r1(away)})
            if k_back is None or (su is None and away < th['exit_min_s']):
                continue
            # contact back: after a stand-up that is sitting back down (people touch the bed while still standing,
            # so 'to' is the first posture other than standing within 3 s); otherwise back on the mat some other way
            win = codes[k_back:k_back + nf(3)]
            after = next((int(c) for c in win if c not in (UNKNOWN, STANDING)),
                         next((int(c) for c in win if c != UNKNOWN), UNKNOWN))
            back = {'type': 'sit_down' if su is not None else 'return', 't': r1(t[k_back]),
                    'stood_s' if su is not None else 'away_s': r1(away), 'to': NAMES[after]}
            if su is not None:
                back.update({k: (r1(v) if isinstance(v, float) else v)
                             for k, v in _sit_down(feat, load, on, k_back, th).items()})
            ev.append(back)
    # edge sitting, and rise attempts inside it (up to 1 s before a stand-up's seat-off)
    for b in [b for b in bouts if b['code'] == SIT_EDGE]:
        seg = slice(b['i0'], b['i1'])
        xy = feat['sh_xy'][seg]
        sway = float(np.nanmean(np.nanstd(xy, axis=0))) * 100 if np.isfinite(xy).any() else np.nan
        ev.append({'type': 'edge_sit', 't': r1(b['start']), 'end': r1(b['end']),
                   'duration_s': r1(b['end'] - b['start']), 'sway_cm': r1(sway)})
        base_h = np.nanmedian(hh[seg]) if np.isfinite(hh[seg]).any() else np.nan
        base_l = np.nanmedian(load[seg][on[seg]]) if load is not None and on[seg].any() else np.nan
        if not np.isfinite(base_h):
            continue
        later = [k for k in seat_offs if b['i0'] < k <= b['i1'] + nf(5)]
        stop = max(b['i0'], min(later) - nf(1)) if later else b['i1']
        lift = hh[b['i0']:stop] - base_h
        unl = (1 - load[b['i0']:stop] / base_l) if load is not None and np.isfinite(base_l) and base_l > 0 else None
        cand = (lift >= th['attempt_lift_m'])
        if unl is not None:
            cand = cand | (unl >= th['attempt_unload'])
        base_e = np.nanmedian(e[seg]) if np.isfinite(e[seg]).any() else 85.0
        for a0, z, c in runs(cand.astype(np.int8)):
            if not c:
                continue
            dur = t[b['i0'] + z - 1] - t[b['i0'] + a0]
            if t[b['i0'] + a0] - t[b['i0']] < 1.5:        # still settling after the sit-up
                continue
            # a real attempt takes time (a 30 cm hip jump and back in 0.3 s is the skeleton, not a person) and
            # starts with the trunk leaning forward
            if dur > th['attempt_max_s'] or dur < th['attempt_min_s']:
                continue
            ew = e[max(b['i0'], b['i0'] + a0 - nf(1.0)):b['i0'] + z]
            lean = base_e - np.nanmin(ew) if np.isfinite(ew).any() else np.nan
            if not (lean >= th['attempt_lean_deg']):
                continue
            got_lift = np.nanmax(lift[a0:z]) >= th['attempt_lift_m'] if np.isfinite(lift[a0:z]).any() else False
            got_unl = unl is not None and np.nanmax(unl[a0:z]) >= th['attempt_unload']
            peak = np.nanmax(lift[a0:z]) if np.isfinite(lift[a0:z]).any() else np.nan
            ev.append({'type': 'rise_attempt' if (got_lift and got_unl) else 'rise_attempt_possible',
                       't': r1(t[b['i0'] + a0]), 'end': r1(t[b['i0'] + z - 1]), 'duration_s': r1(dur),
                       'hip_lift_cm': r1(peak * 100), 'lean_deg': r1(lean),
                       'unload': r1(np.nanmax(unl[a0:z]) if unl is not None else np.nan),
                       'reached_standing_height': bool(peak >= 0.27),
                       'by': 'skeleton+mat' if (got_lift and got_unl) else ('skeleton' if got_lift else 'mat')})
    ev.sort(key=lambda x: x['t'] if x['t'] is not None else 0)
    return ev


def _stand_up(feat, codes, load, on, k_last, th, nf):
    """The sit-to-stand that ended contact at frame k_last (the last frame with contact), as clinical timing splits
    it: the forward lean (movement onset to seat-off), then the rise (seat-off to upright). Seat-off comes from the
    mat (its load falling under seat_off_load of the sitting load), so the camera's and a model's stand-ups share
    it; the skeleton gives the lean, the rise and the posture before. None if the person wasn't sitting or
    reclined just before (a roll off the bed, say)."""
    t, e, hh = feat['t'], feat['elev_s'], feat['hip_s']
    n = len(t)
    # the posture just before: the last known bout ending within 0.7 s of the exit
    k_pre = k_last
    while k_pre > 0 and t[k_last] - t[k_pre - 1] <= 0.7:
        k_pre -= 1
    k_lo = k_pre
    while k_lo > 0 and t[k_last] - t[k_lo - 1] <= 3:
        k_lo -= 1
    before = next((int(c) for c in codes[k_lo:max(1, k_pre)][::-1] if c != UNKNOWN), UNKNOWN)
    if before not in SITTING + (RECLINED, STANDING):
        return None
    # the sitting baseline: that bout's frames up to 0.7 s before the exit (at most the 3 s before that)
    k0 = k_pre
    while k0 > 0 and t[k_pre] - t[k0 - 1] <= 3 and codes[k0 - 1] == before:
        k0 -= 1
    base = slice(k0, max(k0 + 1, k_pre))
    base_e = np.nanmedian(e[base]) if np.isfinite(e[base]).any() else np.nan
    base_h = np.nanmedian(hh[base]) if np.isfinite(hh[base]).any() else np.nan
    base_l = np.nanmedian(load[base][on[base]]) if load is not None and on[base].any() else np.nan
    # seat-off from the mat; without its load, contact's end
    k_off = k_last
    if load is not None and np.isfinite(base_l) and base_l > 0:
        lo = np.flatnonzero(load[k0:k_last + 1] < th['seat_off_load'] * base_l)
        if len(lo):
            k_off = k0 + int(lo[0])
    # the skeleton's own seat-off: the last frame within seat_off_m of the sitting hips before they rise 27 cm
    # (searches are bounded in seconds, not frames: a model's predictions stop while nobody is on the mat, so the
    # frame after its last one can be minutes later)
    k_up = next((x for x in range(k_off, n) if t[x] - t[k_off] <= 3 and hh[x] >= base_h + 0.27), None) \
        if np.isfinite(base_h) else None
    k_off_s = None
    if k_up is not None:
        k_off_s = k_up
        while k_off_s > k0 and np.isfinite(hh[k_off_s - 1]) and hh[k_off_s - 1] >= base_h + th['seat_off_m']:
            k_off_s -= 1
    # onset: walking back from seat-off (up to 3 s), the last frame the trunk was within 5 deg of how it sat
    k_on = k_off
    if np.isfinite(base_e):
        while k_on > 0 and t[k_off] - t[k_on - 1] <= 3 and np.isfinite(e[k_on - 1]) and e[k_on - 1] < base_e - 5:
            k_on -= 1
    # upright: after the hips are up, the trunk back within 5 deg of how it sat (needs the skeleton after contact)
    k_done = next((x for x in range(k_up, n) if t[x] - t[k_up] <= 3 and np.isfinite(e[x]) and e[x] >= base_e - 5),
                  None) if k_up is not None else None
    # could the skeleton tell whether the hips got to standing height? (a model has no frames once contact is
    # gone; the cameras do)
    seen = [x for x in range(k_off, n) if t[x] - t[k_off] <= 3 and np.isfinite(hh[x])]
    lift = (np.nanmax(hh[seen]) - base_h) if seen and np.isfinite(base_h) else np.nan
    partial = bool(k_up is None and len(seen) >= nf(1.0) and np.isfinite(lift))
    win = slice(k_on, (k_done if k_done is not None else min(n - 1, k_off + nf(0.5))) + 1)
    arms = slice(max(0, k_off - nf(0.5)), min(n, k_off + nf(0.5) + 1))
    dh = _rate(hh, t)
    return {'type': 'stand_up', 't': float(t[k_off]), 'onset': float(t[k_on]),
            'end': float(t[k_done]) if k_done is not None else None, 'before': NAMES[before],
            'lean_phase_s': float(t[k_off] - t[k_on]),
            'rise_phase_s': float(t[k_done] - t[k_off]) if k_done is not None else None,
            'duration_s': float(t[k_done] - t[k_on]) if k_done is not None else None,
            'seat_off_skeleton_minus_mat_s': float(t[k_off_s] - t[k_off]) if k_off_s is not None else None,
            'peak_lean_deg': float(base_e - np.nanmin(e[win])) if np.isfinite(base_e) and np.isfinite(e[win]).any() else None,
            'peak_hip_speed_m_s': float(np.nanmax(dh[win])) if np.isfinite(dh[win]).any() else None,
            **arms_in(feat, arms, th['arms_share']), '_k_off': int(k_off),
            '_partial': partial, '_lift_cm': float(lift * 100) if np.isfinite(lift) else None}


def _sit_down(feat, load, on, k_back, th):
    """How a sit-down went, from touchdown (contact back, frame k_back) and how the person sat 1.5 to 3 s later:
    load_rise_s, touchdown to the mat carrying 80% of that sitting load (dropping onto the bed is quick);
    lean_deg, the most the trunk leaned forward of how it then sat, from the descent to 1.5 s after touchdown;
    hands / forearms on the mattress from 0.5 s before touchdown to 1 s after (lowering with the arms); and
    descent_s, the hips leaving standing height (27 cm above how they then sat) to touchdown, which needs the
    skeleton before touchdown: the cameras', not a model's (it predicts only with someone on the mat)."""
    t, e, hh = feat['t'], feat['elev_s'], feat['hip_s']
    n, t0 = len(t), float(t[k_back])
    # this stretch of contact, up to 3 s on
    k1 = k_back
    while k1 + 1 < n and t[k1 + 1] - t0 <= 3.0 and on[k1 + 1] and t[k1 + 1] - t[k1] < th['lift_min_s']:
        k1 += 1
    out = {'load_rise_s': None, 'lean_deg': None, 'descent_s': None}
    # the frames just before touchdown that belong to it (not the sitting before the stand-up, for a model)
    k_pre = k_back
    while k_pre > 0 and t0 - t[k_pre - 1] <= 0.5 and t[k_pre] - t[k_pre - 1] < th['lift_min_s']:
        k_pre -= 1
    out.update(arms_in(feat, slice(k_pre, int(np.searchsorted(t, t0 + 1.0, 'right'))), th['arms_share']))
    if t[k1] - t0 < 1.0:                                   # not sitting long enough to know how they sat
        return out
    settle = slice(max(k_back, int(np.searchsorted(t, t0 + 1.5))), k1 + 1)
    if load is not None:
        base_l = np.nanmedian(load[settle])
        if np.isfinite(base_l) and base_l > 0:
            up = np.flatnonzero(load[k_back:k1 + 1] >= 0.8 * base_l)
            if len(up):
                out['load_rise_s'] = float(t[k_back + up[0]] - t0)
    # the descent: back from touchdown through unbroken frames (at most 3 s) to the last at standing height
    k_top = None
    base_h = np.nanmedian(hh[settle]) if np.isfinite(hh[settle]).any() else np.nan
    if np.isfinite(base_h):
        x = k_back - 1
        while x >= 0 and t0 - t[x] <= 3.0 and t[x + 1] - t[x] < th['lift_min_s']:
            if np.isfinite(hh[x]) and hh[x] >= base_h + 0.27:
                k_top = x
                break
            x -= 1
    if k_top is not None:
        out['descent_s'] = float(t0 - t[k_top])
    base_e = np.nanmedian(e[settle]) if np.isfinite(e[settle]).any() else np.nan
    win = e[k_top if k_top is not None else k_back:int(np.searchsorted(t, t0 + 1.5, 'right'))]
    if np.isfinite(base_e) and np.isfinite(win).any():
        out['lean_deg'] = float(max(0.0, base_e - np.nanmin(win)))
    return out


# ---------------------------------------------------------------------------------------------- summary
def summarize(feat, codes, events):
    t = feat['t']
    dt = np.minimum(np.diff(t, append=t[-1] + float(np.median(np.diff(t)))), 0.5) if len(t) > 1 else np.zeros(len(t))
    known = codes != UNKNOWN
    time_s = {NAMES[c]: round(float(dt[codes == c].sum()), 1) for c in range(1, len(NAMES)) if (codes == c).any()}
    total = float(dt[known].sum())
    by = {}
    for e in events:
        by.setdefault(e['type'], []).append(e)

    def med(lst, k):
        v = [x[k] for x in lst if x.get(k) is not None]
        return round(float(np.median(v)), 2) if v else None

    s = {'observed_min': round(total / 60, 2), 'time_s': time_s,
         'share': {k: round(v / total, 3) for k, v in time_s.items()} if total else {},
         'turns': len(by.get('turn', [])),
         'sit_ups': len(by.get('sit_up', [])), 'sit_up_median_s': med(by.get('sit_up', []), 'duration_s'),
         'sit_up_peak_deg_s': med(by.get('sit_up', []), 'peak_trunk_deg_s'),
         'sit_up_to_edge_median_s': med(by.get('sit_up', []), 'to_edge_s'),
         'sit_ups_rolled_first': sum(e['rolled_first'] for e in by.get('sit_up', [])),
         'sit_ups_hands': {a: sum(e['hands'] == a for e in by.get('sit_up', [])) for a in ARMS},
         'sit_ups_forearms': {a: sum(e['forearms'] == a for e in by.get('sit_up', [])) for a in ARMS},
         'sit_up_attempts': len(by.get('sit_up_attempt', [])),
         'lie_downs': len(by.get('lie_down', [])), 'lie_down_median_s': med(by.get('lie_down', []), 'duration_s'),
         'edge_sits': len(by.get('edge_sit', [])), 'edge_sit_median_s': med(by.get('edge_sit', []), 'duration_s'),
         'edge_sway_median_cm': med(by.get('edge_sit', []), 'sway_cm'),
         'stand_ups': len(by.get('stand_up', [])), 'stand_up_median_s': med(by.get('stand_up', []), 'duration_s'),
         'stand_ups_from': {n: sum(e['before'] == n for e in by.get('stand_up', [])) for n in
                            sorted({e['before'] for e in by.get('stand_up', [])})},
         'stand_up_lean_phase_median_s': med(by.get('stand_up', []), 'lean_phase_s'),
         'stand_up_rise_phase_median_s': med(by.get('stand_up', []), 'rise_phase_s'),
         'stand_up_lean_median_deg': med(by.get('stand_up', []), 'peak_lean_deg'),
         'stand_ups_hands': {a: sum(e['hands'] == a for e in by.get('stand_up', [])) for a in ARMS},
         'stand_ups_forearms': {a: sum(e['forearms'] == a for e in by.get('stand_up', [])) for a in ARMS},
         'rise_attempts': len(by.get('rise_attempt', [])), 'rise_attempts_possible': len(by.get('rise_attempt_possible', [])),
         'sit_downs': len(by.get('sit_down', [])),
         'sit_down_load_rise_median_s': med(by.get('sit_down', []), 'load_rise_s'),
         'sit_down_lean_median_deg': med(by.get('sit_down', []), 'lean_deg'),
         'sit_down_descent_median_s': med(by.get('sit_down', []), 'descent_s'),
         'sit_downs_hands': {a: sum(e.get('hands') == a for e in by.get('sit_down', [])) for a in ARMS},
         'exits': len(by.get('exit', [])),
         'lr_swapped_share': round(float(feat['swapped'][known].mean()), 3) if known.any() else None}
    off = [e['seat_off_skeleton_minus_mat_s'] for e in by.get('stand_up', []) if e.get('seat_off_skeleton_minus_mat_s') is not None]
    s['seat_off_skeleton_minus_mat_median_s'] = round(float(np.median(off)), 2) if off else None
    return s


def analyse(t_s, xyz, w, mat, joints, frames=None, contact=None, th=None, t_end=None, support=None):
    """Everything for one skeleton sequence: (codes per frame, events, summary, feat). t_end: see detect_events.
    support: a model's hand-contact output, see features."""
    th = dict(DEFAULTS, **(th or {}))
    feat = features(t_s, xyz, w, mat, joints, th, support)
    codes = smooth(classify(feat, th), feat['t'], th['min_bout_s'])
    load = mat_load(frames) if frames is not None else None
    events = detect_events(feat, codes, load, contact, th, t_end)
    return codes, events, summarize(feat, codes, events), feat


def segments_json(codes, t):
    """[[start_s, end_s, name], ...] without unknown stretches: what playback draws."""
    out = []
    for a, b, c in runs(codes):
        if c != UNKNOWN:
            end = t[b] if b < len(t) else t[-1]
            out.append([round(float(t[a]), 3), round(float(end), 3), NAMES[c]])
    return out


def write_for_prediction(path, td, frames, pred, run, cfg=None, support=None):
    """Posture labels from a model's predicted skeleton for one take, beside its predictions (predictions.write
    calls this). pred (n, J, 3) in the training frame at td's frame indices `frames`; support (n, 4): the model's
    hand-contact output, if it has one (used for the arms instead of the gate on its skeleton). None without a mat
    registration."""
    if td.geometry is None:
        return None
    frames = np.asarray(frames)
    order = np.argsort(frames, kind='stable')
    frames, pred = frames[order], np.asarray(pred)[order]
    support = None if support is None else np.asarray(support)[order]
    t = td.t_mid_ns[frames] / 1e9
    # over the whole take: contact runs along the frames (contact.py), so not over the predicted ones alone
    con = contact_mod.frame_contact(td.frames, contact_mod.settings(cfg or {}) or contact_mod.DEFAULTS)[frames]
    codes, ev, summ, _ = analyse(t, td.to_world(pred), None, td.geometry, td.joints, td.frames[frames], con,
                                 t_end=float(td.t_mid_ns[-1] / 1e9), support=support)
    return write_json(path, f'model {run}', codes, ev, summ, t, DEFAULTS)


def camera_skeleton(td, min_joint_fraction=0.0):
    """The take's camera skeleton at its mat frame times, in its world frame, with the joint weights."""
    return td.t_mid_ns / 1e9, td.to_world(td.target_xyz), td.target_w


def write_json(path, source, codes, events, summary, t, th):
    doc = {'format': 'mde-posture', 'version': VERSION, 'source': source, 'names': NAMES, 'colors': COLORS,
           'thresholds': th, 'segments': segments_json(codes, t), 'events': events, 'summary': summary}
    Path(path).write_text(json.dumps(doc, indent=1) + '\n')
    return path


# ---------------------------------------------------------------------------------------------- checks
def valley(x, lo, hi, step):
    """The least-populated bin between lo and hi (its centre): where the data says a threshold belongs."""
    x = np.asarray(x)[np.isfinite(x)]
    edges = np.arange(lo, hi + step, step)
    h, e = np.histogram(x, bins=edges)
    k = int(np.argmin(h))
    return float((e[k] + e[k + 1]) / 2), float(h[k] / max(1, len(x)))


def footprint(frames, mat, cell_mv=100.0):
    """Per frame: cells over cell_mv, and the pressure-weighted spread (sd, cm) along and across the mat."""
    f = np.asarray(frames, dtype=np.float64)
    m = np.where(f > cell_mv, f, 0)
    tot = m.sum((1, 2))
    rows, cols = f.shape[1:]
    yy, xx = np.meshgrid((np.arange(rows) + 0.5) * mat.pitch_y, (np.arange(cols) + 0.5) * mat.pitch_x, indexing='ij')
    with np.errstate(invalid='ignore', divide='ignore'):
        mx = (m * xx).sum((1, 2)) / tot
        my = (m * yy).sum((1, 2)) / tot
        sx = np.sqrt((m * (xx - mx[:, None, None]) ** 2).sum((1, 2)) / tot) * 100
        sy = np.sqrt((m * (yy - my[:, None, None]) ** 2).sum((1, 2)) / tot) * 100
    return (f > cell_mv).sum((1, 2)), sx, sy


# ---------------------------------------------------------------------------------------------- predictions
def read_predictions(path):
    """t_s (n,), xyz (n, J, 3) in the take's world frame, from a playback .bin (predictions.py)."""
    import struct
    b = Path(path).read_bytes()
    _, n, j = struct.unpack_from('<8sII', b)
    t = np.frombuffer(b, '<f8', n, 16)
    xyz = np.frombuffer(b, '<f4', n * j * 3, 16 + 8 * n).reshape(n, j, 3).astype(np.float64)
    return t, xyz


def agreement(cam_codes, cam_t, pred_codes, pred_t):
    """Frame agreement where both have a posture, and a confusion count {camera: {model: frames}}."""
    idx = {round(float(x), 3): i for i, x in enumerate(cam_t)}
    pairs = [(cam_codes[idx[round(float(x), 3)]], c) for x, c in zip(pred_t, pred_codes) if round(float(x), 3) in idx]
    pairs = [(a, b) for a, b in pairs if a != UNKNOWN and b != UNKNOWN]
    conf = {}
    for a, b in pairs:
        conf.setdefault(NAMES[a], {}).setdefault(NAMES[b], 0)
        conf[NAMES[a]][NAMES[b]] += 1
    agree = float(np.mean([a == b for a, b in pairs])) if pairs else float('nan')
    return agree, len(pairs), conf


COMPARE = {'sit_up': ('duration_s', 'peak_trunk_deg_s', 'hands', 'forearms'), 'lie_down': ('duration_s',),
           'stand_up': ('lean_phase_s', 'peak_lean_deg', 'before', 'hands'), 'edge_sit': ('duration_s', 'sway_cm'),
           'turn': ('to',), 'rise_attempt': ('hip_lift_cm',), 'sit_up_attempt': (), 'sit_down': ('stood_s', 'to')}


def match_events(cam_ev, pred_ev, kind, tol_s=1.5):
    """Camera events of one kind found by the model within tol_s: (found, total, model extras, {field: [model -
    camera] or [same?]})."""
    c = [e for e in cam_ev if e['type'] == kind]
    p = [e for e in pred_ev if e['type'] == kind]
    used, found, diffs = set(), 0, {}
    for e in c:
        best = min(((abs(q['t'] - e['t']), k) for k, q in enumerate(p) if k not in used), default=None)
        if best is None or best[0] > tol_s:
            continue
        used.add(best[1])
        found += 1
        q = p[best[1]]
        for f in COMPARE.get(kind, ()):
            a, b = e.get(f), q.get(f)
            if a is None or b is None:
                continue
            diffs.setdefault(f, []).append(b - a if isinstance(a, (int, float)) and not isinstance(a, bool) else a == b)
    return found, len(c), len(p) - len(used), diffs


# ---------------------------------------------------------------------------------------------- CLI
def main(argv=None):
    from .train import DEFAULT_CONFIG, load_config, load_takes
    ap = argparse.ArgumentParser(description='Postures and movement events from the 3D skeletons, no labels.')
    ap.add_argument('--sessions', type=Path, nargs='*')
    ap.add_argument('--takes', nargs='*')
    ap.add_argument('--run', type=Path, nargs='*', default=[],
                    help='run folders (or fold folders) with predictions/: score the model\'s skeletons too')
    ap.add_argument('--check', action='store_true', help='re-measure where the data puts the thresholds, and '
                    'the pressure footprint of each posture')
    ap.add_argument('--no-write', action='store_true', help='print only')
    args = ap.parse_args(argv)
    cfg = load_config(DEFAULT_CONFIG)
    cfg['data']['bridge_frames'] = 0                     # the recorded frames only
    cfg['data']['frame'] = 'tag:1'
    roots = args.sessions or [Path(takes_mod.DEFAULT_SESSIONS)]
    tds = [t for t in load_takes(roots, cfg, args.takes, None, log=lambda *a: None) if t.geometry is not None]
    if not tds:
        raise SystemExit('No takes with a mat registration (mat.json)')
    cs = contact_mod.settings(cfg) or contact_mod.DEFAULTS
    cam = {}
    print(f"{'take':6s} {'subject':8s} {'min':>5s}  back  left right stmch reclin sitbed sitedg stand | turns situp "
          f"raise edge(s) edges stand  lean  rise  deg hands B/L/R/- attempts exits swapLR")
    for td in tds:
        t, xyz, w = camera_skeleton(td)
        con = contact_mod.frame_contact(td.frames, cs)
        codes, ev, summ, feat = analyse(t, xyz, w, td.geometry, td.joints, td.frames, con)
        cam[td.take_id] = (td, t, codes, ev, summ, feat, con)
        if not args.no_write:
            write_json(td.folder / 'posture.json', 'camera skeleton', codes, ev, summ, t, DEFAULTS)
        sh = summ['share']
        print(f"{td.take_id[:5]:6s} {td.subject[:8]:8s} {summ['observed_min']:5.1f} "
              + ' '.join(f"{sh.get(n, 0):5.0%}" for n in NAMES[1:])
              + f" | {summ['turns']:5d} {summ['sit_ups']:5d} {summ['sit_up_median_s'] or 0:5.1f} {summ['sit_up_to_edge_median_s'] or 0:7.1f} "
              f"{summ['edge_sits']:5d} {summ['stand_ups']:5d} {summ['stand_up_lean_phase_median_s'] or 0:5.1f} "
              f"{summ['stand_up_rise_phase_median_s'] or 0:5.1f} {summ['stand_up_lean_median_deg'] or 0:4.0f} "
              f"{'/'.join(str(summ['stand_ups_hands'][a]) for a in ('both', 'left', 'right', 'none')):>13s} "
              f"{summ['rise_attempts']:4d}+{summ['rise_attempts_possible']:<3d} "
              f"{summ['exits']:5d} {summ['lr_swapped_share']:5.1%}")
    if args.check:
        _check(cam)
    for run in args.run:
        _score_run(run, cam, args.no_write)
    return 0


def _check(cam):
    e = np.concatenate([c[5]['elev'][c[5]['valid']] for c in cam.values()])
    up = [c[5] for c in cam.values()]
    hh = np.concatenate([f['hip_h'][f['valid'] & (f['elev'] >= DEFAULTS['upright_min_deg'])] for f in up])
    print('\nwhere the data puts the thresholds (least-populated bin):')
    v, d = valley(e, 10, 70, 5)
    print(f"  trunk elevation, lying vs upright: {v:.0f} deg ({d:.1%} of frames per 5 deg); used "
          f"{DEFAULTS['lying_max_deg']:.0f} and {DEFAULTS['upright_min_deg']:.0f} (between them: reclined)")
    v, d = valley(hh, 0.06, 0.34, 0.04)
    print(f"  hip height when upright, sitting vs standing: {v:.2f} m ({d:.1%}); used {DEFAULTS['stand_hip_m']:.2f}")
    print('\npressure footprint by posture (camera labels; contact frames): cells > 100 mV, spread along / across '
          'the mat (cm), median')
    rows = {}
    for td, t, codes, ev, summ, feat, con in cam.values():
        cells, sx, sy = footprint(td.frames, td.geometry)
        for c in range(1, len(NAMES)):
            k = (codes == c) & con
            if k.any():
                r = rows.setdefault(NAMES[c], [[], [], []])
                r[0].append(cells[k]); r[1].append(sx[k]); r[2].append(sy[k])
    for name in NAMES[1:]:
        if name in rows:
            a, b, c = (np.concatenate(x) for x in rows[name])
            print(f"  {name:16s} frames {len(a):6d}  cells {np.median(a):5.0f}  along {np.nanmedian(b):5.1f}  "
                  f"across {np.nanmedian(c):5.1f}")


def _score_run(run, cam, no_write):
    folds = [p for p in Path(run).glob('fold_*') if p.is_dir()] or [Path(run)]
    print(f'\nmodel skeletons: {run}')
    tot_pairs, tot_agree, confs = 0, 0.0, {}
    ev_stats = {k: [0, 0, 0, {}] for k in COMPARE}
    arm_pairs, gate_pairs = [], []
    ARM_KEYS = ('hand_l', 'hand_r', 'forearm_l', 'forearm_r')
    frame_arms = {m: {k: [[], []] for k in ARM_KEYS} for m in ('output', 'gate')}   # [guess, truth] per frame
    for fold in folds:
        for meta_path in sorted((fold / 'predictions').glob('*.json')):
            if meta_path.name.endswith('.posture.json'):
                continue
            take_id = meta_path.stem
            meta = json.loads(meta_path.read_text())
            if meta.get('in_training') or take_id not in cam:
                continue
            td, ct, ccodes, cev, csum, cfeat, con = cam[take_id]
            pt, pxyz = read_predictions(meta_path.with_suffix('.bin'))
            # the model's frames are a subset of the take's mat frames (with contact); give them the same pressure
            idx = np.clip(np.searchsorted(ct, pt), 0, len(ct) - 1)
            sup_path = meta_path.with_name(f'{take_id}.support.npy')
            sup = np.load(sup_path) if sup_path.exists() else None
            codes, ev, summ, feat = analyse(pt, pxyz, None, td.geometry, meta['joints'], td.frames[idx], con[idx],
                                            t_end=float(ct[-1]), support=sup)
            gfeat, gev = feat, ev
            if sup is not None:                          # the same gate on the model's skeleton, for comparison
                _, gev, _, gfeat = analyse(pt, pxyz, None, td.geometry, meta['joints'], td.frames[idx], con[idx],
                                           t_end=float(ct[-1]))
            same = np.abs(ct[idx] - pt) < 1e-3
            for m, f in (('output', feat), ('gate', gfeat)) if sup is not None else (('gate', gfeat),):
                for k in ARM_KEYS:
                    kn = same & cfeat[f'arm_known_{k[-1]}'][idx] & con[idx]
                    frame_arms[m][k][0].append(f[k][kn])
                    frame_arms[m][k][1].append(cfeat[k][idx][kn])
            if not no_write:
                write_json(meta_path.with_name(f'{take_id}.posture.json'), f"model {meta.get('run', run)}",
                           codes, ev, summ, pt, DEFAULTS)
            agree, n, conf = agreement(ccodes, ct, codes, pt)
            tot_pairs += n
            tot_agree += agree * n if n else 0
            for a, row in conf.items():
                for b, v in row.items():
                    confs.setdefault(a, {}).setdefault(b, 0)
                    confs[a][b] += v
            # camera events the model could have seen: while someone was on the mat (stand-ups: at seat-off)
            # (stand-ups by definition sit at the end of contact, so they all count)
            seen = [e for e in cev if e['t'] is not None and (e['type'] == 'stand_up'
                    or con[np.clip(np.searchsorted(ct, e['t']), 0, len(ct) - 1)])]
            for k in ev_stats:
                f, c, x, d = match_events(seen, ev, k)
                ev_stats[k][0] += f; ev_stats[k][1] += c; ev_stats[k][2] += x
                for fld, v in d.items():
                    ev_stats[k][3].setdefault(fld, []).extend(v)
            for e in (x for x in seen if x['type'] == 'stand_up'):
                for evs, pairs in ((ev, arm_pairs), (gev, gate_pairs)) if sup is not None else ((ev, arm_pairs),):
                    near = [q for q in evs if q['type'] == 'stand_up' and abs(q['t'] - e['t']) <= 1.5]
                    if near:
                        pairs.append((e['hands'], min(near, key=lambda q: abs(q['t'] - e['t']))['hands']))
            print(f"  {take_id[:5]} {td.subject[:8]:8s} posture agreement {agree:6.1%} over {n} frames")
    if tot_pairs:
        print(f'  ALL posture agreement {tot_agree / tot_pairs:.1%} over {tot_pairs} frames')
        names = [n for n in NAMES[1:] if n in confs or any(n in r for r in confs.values())]
        print('  confusion (rows camera, columns model, share of the camera row):')
        print('    ' + ' ' * 16 + ''.join(f'{n[:7]:>8s}' for n in names))
        for a in names:
            row = confs.get(a, {})
            tot = sum(row.values())
            if tot:
                print(f'    {a:16s}' + ''.join(f'{row.get(b, 0) / tot:8.0%}' for b in names) + f'  ({tot})')
        print('  events (camera events while on the mat found by the model within 1.5 s; extra = model only; '
              'for the found ones, model - camera: median and median |difference|, or share the same):')
        for k, (f, c, x, d) in ev_stats.items():
            if not (c or x):
                continue
            parts = []
            for fld, v in d.items():
                if v and isinstance(v[0], bool):
                    parts.append(f'{fld} same {np.mean(v):.0%}')
                elif v:
                    parts.append(f'{fld} {np.median(v):+.2f} (|{np.median(np.abs(v)):.2f}|)')
            print(f'    {k:14s} found {f}/{c}, extra {x}' + ('; ' + ', '.join(parts) if parts else ''))
        from .metrics import binary
        print('  arms per frame on the mat, against the camera gate (balanced accuracy, F1):')
        for m, rows in frame_arms.items():
            if not rows['hand_l'][0]:
                continue
            label = "model's hand-contact output" if m == 'output' else "gate on the model's skeleton"
            parts = []
            for k, (g, t) in rows.items():
                b = binary(np.concatenate(g), np.concatenate(t))
                parts.append(f"{k} {b['balanced_accuracy']} / {b['f1']}")
            print(f'    {label:30s} ' + ', '.join(parts))
        for pairs, label in ((arm_pairs, 'hands at stand-ups (rows camera, columns model'
                              + (", its hand-contact output):" if gate_pairs else '):')),
                             (gate_pairs, "hands at stand-ups (rows camera, columns the gate on the model's "
                              'skeleton):')):
            if not pairs:
                continue
            print(f'  {label}  same {np.mean([x == y for x, y in pairs]):.0%}')
            print('    ' + ' ' * 7 + ''.join(f'{a:>7s}' for a in ARMS))
            for a in ARMS:
                row = [sum(1 for x, y in pairs if x == a and y == b) for b in ARMS]
                if sum(row):
                    print(f'    {a:7s}' + ''.join(f'{v:7d}' for v in row))


if __name__ == '__main__':
    sys.exit(main())
