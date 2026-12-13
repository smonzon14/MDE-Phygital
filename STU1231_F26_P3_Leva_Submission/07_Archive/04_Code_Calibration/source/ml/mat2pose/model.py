"""Models: pressure window -> 3D joints.

PressureCNN (baseline): the window's frames (and their suspect-cell masks) as input channels, a small 2D CNN
over the 18 x 64 grid, then a fully connected head regressing every joint's x, y, z. It predicts the offset
from the training set's mean pose, scaled by the targets' spread, so a fresh model starts at the mean-pose
baseline. Intelligent Carpet instead decodes 3D heatmaps over a voxel grid (96 x 96 carpet -> 3D confidence
maps): model.name "voxel" (voxel.py) does that.

With model.body (e.g. the subject's height and weight, see dataset.BODY_FEATURES), those few numbers go through a
small layer and join the pressure features at the head: the model can then size the skeleton to the person
instead of averaging over everyone. Without it the network (and its saved weights) is exactly as before.

With n_support (train.support_weight, see train.py), a model also says per frame whether each hand pushes on the
mattress and each forearm is pressed into it (posture.SUPPORT), as logits in `support_logits` after every forward
pass. The CNN reads them off its hidden layer; trained against the same geometric gate posture.py applies to the
camera skeleton. Without it, again, nothing changes.
"""
from __future__ import annotations

import torch
from torch import nn


def block(cin, cout):
    return nn.Sequential(nn.Conv2d(cin, cout, 3, padding=1), nn.BatchNorm2d(cout), nn.LeakyReLU(0.1),
                         nn.Conv2d(cout, cout, 3, padding=1), nn.BatchNorm2d(cout), nn.LeakyReLU(0.1))


class PressureCNN(nn.Module):
    def __init__(self, in_channels, n_joints, rows=18, cols=64, width=32, hidden=512, dropout=0.2,
                 mean_pose=None, scale=1.0, n_body=0, body_hidden=32, n_support=0, **_unused):
        super().__init__()
        self.n_joints = n_joints
        self.n_body = n_body
        self.n_support = int(n_support)
        self.support_logits = None
        self.features = nn.Sequential(block(in_channels, width), nn.MaxPool2d(2),
                                      block(width, 2 * width), nn.MaxPool2d(2),
                                      block(2 * width, 4 * width), nn.MaxPool2d(2))
        with torch.no_grad():
            flat = self.features(torch.zeros(1, in_channels, rows, cols)).numel()
        extra = body_hidden if n_body else 0
        if n_body:
            self.body = nn.Sequential(nn.Linear(n_body, body_hidden), nn.LeakyReLU(0.1))
        self.head = nn.Sequential(nn.Flatten(), nn.Linear(flat + extra, hidden), nn.LeakyReLU(0.1), nn.Dropout(dropout),
                                  nn.Linear(hidden, n_joints * 3))
        nn.init.zeros_(self.head[-1].weight)
        nn.init.zeros_(self.head[-1].bias)
        if self.n_support:
            self.support = nn.Linear(hidden, self.n_support)
        mp = torch.zeros(n_joints, 3) if mean_pose is None else torch.as_tensor(mean_pose, dtype=torch.float32)
        self.register_buffer('mean_pose', mp)
        self.register_buffer('scale', torch.tensor(float(scale)))

    def forward(self, x, body=None):
        z = self.features(x).flatten(1)
        if self.n_body:
            if body is None:
                raise ValueError('this model needs the body features (model.body) with every input')
            z = torch.cat([z, self.body(body)], dim=1)
        h = self.head[:-1](z)
        out = self.head[-1](h).view(-1, self.n_joints, 3)
        if self.n_support:
            self.support_logits = self.support(h)
        return self.mean_pose + self.scale * out


MODELS = {'cnn': PressureCNN}


def build(name, **kw):
    if name == 'voxel':                           # voxel.py: Intelligent Carpet's voxel decoder
        from .voxel import VoxelPose
        return VoxelPose(**kw)
    if name not in MODELS:
        raise ValueError(f'model: unknown {name!r} (known: {", ".join(list(MODELS) + ["voxel"])})')
    return MODELS[name](**kw)


def extra_kwargs(mc, fit_takes, ys, ws):
    """Constructor options a model needs from the training data (saved with the model as model_kwargs)."""
    if mc.get('name') != 'voxel':
        return {}
    from . import voxel
    o = dict(voxel.DEFAULTS, **{k: mc[k] for k in voxel.DEFAULTS if k in mc})
    out = voxel.placement(fit_takes, ys, ws, voxel_m=o['voxel_m'], margin_m=o['margin_m'])
    out.update({k: o[k] for k in ('vol_channels', 'global_channels', 'prior_sigma_m', 'heatmap_weight',
                                 'target_sigma_m', 'decoder')})
    return out


def masked_loss(pred, y, w, beta=0.02):
    """Smooth L1 per coordinate (metres; quadratic under 2 cm), weighted per joint, missing joints ignored."""
    err = nn.functional.smooth_l1_loss(pred, y, beta=beta, reduction='none').sum(-1)
    return (err * w).sum() / w.sum().clamp_min(1e-6)


def support_loss(logits, s, known):
    """Binary cross-entropy of the hand-contact logits (B, K) against s (B, K) in 0/1, where known (B, K) > 0."""
    bce = nn.functional.binary_cross_entropy_with_logits(logits, s, reduction='none')
    return (bce * known).sum() / known.sum().clamp_min(1.0)


def bone_loss(pred, bones, ranges):
    """Intelligent Carpet's link loss: how far each predicted bone length falls outside its training range
    (applies to every prediction, labelled or not)."""
    if not bones:
        return pred.new_zeros(())
    a = torch.tensor([b[0] for b in bones], device=pred.device)
    b = torch.tensor([b[1] for b in bones], device=pred.device)
    lo = torch.tensor([r[0] for r in ranges], device=pred.device, dtype=pred.dtype)
    hi = torch.tensor([r[1] for r in ranges], device=pred.device, dtype=pred.dtype)
    L = (pred[:, a] - pred[:, b]).norm(dim=-1)
    return (torch.relu(lo - L) + torch.relu(L - hi)).mean()
