"""VoxelPose: Intelligent Carpet's voxel decoder (Luo et al., CVPR 2021), adapted to the bed mat.

The CNN baseline (model.py) flattens its pressure features into one vector before a fully connected head, so it must
learn, separately for every spot on the mat, that pressure there means a body above there. This model keeps the
layout all the way to the output instead:

1. A 2D encoder turns the window's frames (and suspect-cell masks) into a feature map over the mat (5 cm cells).
2. The features are lifted into a 3D volume of voxels over AND around the mat (people's feet hang off the edge and
   reach the floor; heads rise a metre when sitting): every voxel gets the features of the mat point under it
   (zero off the mat), plus where it is (x, y, height, on/off the mat) and a global summary of the whole window.
3. Convolutions turn the volume into one heatmap per joint (a score per voxel). decoder "3d" (the paper's): 3D
   convolutions over the lifted volume. decoder "2d" (the default; ~50x cheaper, what a laptop can train): 2D
   convolutions over the bed plane, with the heights as output channels, so a joint's scores over the plane still
   follow the pressure under it while each column carries its own height distribution.
4. Soft-argmax: each joint is the heatmap-weighted average of the voxel centres ("integral regression"), so the
   answer is not rounded to the 10 cm voxels and the loss stays the coordinate loss every model here uses.

Training: the coordinate loss every model here uses, plus (heatmap_weight) Intelligent Carpet's heatmap supervision
as a KL divergence between each joint's heatmap and a Gaussian blob at the true joint (target_sigma_m, default one
voxel). The coordinate loss alone only nudges voxels that already hold some of the heatmap, so it learns slowly;
the heatmap term gives every voxel near the answer a direct signal. Also: a learnable per-joint prior volume, started as a Gaussian around the training mean pose, so a
fresh model starts at the mean-pose baseline like the CNN; dilated 3D convolutions so information under the mat
reaches feet ~50 cm beyond its edge.

Hand contact (n_support, train.support_weight): for each side, the decoder's features are averaged under where
the model's own wrist and elbow heatmaps put that arm (the heatmaps detached, so this never moves the joints), and
with the global summary go through a small layer shared by both sides -> (hand pushing, forearm pressed in). So the
answer can come from the pressure under the hand, not only from the predicted wrist height.

The volume is laid out in MAT axes (x along the columns, y along the rows, z the mat normal), placed by the average
mat registration of the training takes in the training frame; outputs are brought back to the training frame. In
the 'mat' training frame that placement is the identity.
"""
from __future__ import annotations

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from .model import block

DEFAULTS = {'decoder': '2d', 'voxel_m': 0.10, 'vol_channels': 32, 'global_channels': 32, 'margin_m': 0.10, 'prior_sigma_m': 0.15,
            'heatmap_weight': 1.0, 'target_sigma_m': None}


def placement(fit_takes, ys, ws, voxel_m=0.10, margin_m=0.10, lo_pct=0.1, hi_pct=99.9):
    """Where the volume goes: the training takes' average mat (corners in the training frame) and the box, in mat
    axes, holding the training joints (0.1-99.9 percentile, plus a margin). Plain lists, saved with the model."""
    from .takes import geometry_from_corners
    mats = [t.mat for t in fit_takes if t.mat is not None]
    if not mats:
        raise ValueError('model "voxel" needs a mat registration for the training takes (mat.json: python -m '
                         'mat2pose.matfit --write)')
    g = geometry_from_corners(np.mean([m.corners for m in mats], 0), mats[0].rows, mats[0].cols)
    q = (np.asarray(ys, dtype=np.float64) - g.origin) @ g.R.T
    v = np.asarray(ws) > 0
    lo = [float(np.percentile(q[..., a][v], lo_pct)) - margin_m for a in range(3)]
    hi = [float(np.percentile(q[..., a][v], hi_pct)) + margin_m for a in range(3)]
    shape = [max(2, int(np.ceil((h - l) / voxel_m))) for l, h in zip(lo, hi)]
    return {'mat_R': g.R.tolist(), 'mat_origin': g.origin.tolist(), 'mat_size': [g.width_m, g.height_m],
            'vol_lo': lo, 'vol_shape': shape, 'voxel_m': float(voxel_m)}


class VoxelPose(nn.Module):
    def __init__(self, in_channels, n_joints, rows=18, cols=64, width=32, mean_pose=None, scale=1.0, n_body=0,
                 body_hidden=32, mat_R=None, mat_origin=None, mat_size=(1.6, 0.45), vol_lo=(-0.15, -0.65, -1.05),
                 vol_shape=(22, 16, 17), voxel_m=0.10, vol_channels=32, global_channels=32, prior_sigma_m=0.15,
                 heatmap_weight=1.0, target_sigma_m=None, decoder='2d', n_support=0, support_joints=None,
                 support_hidden=64, **_unused):
        super().__init__()
        self.n_joints, self.n_body = n_joints, n_body
        self.n_support = int(n_support)
        self.support_logits = None
        if self.n_support and (self.n_support != 4 or not support_joints or len(support_joints) != 4):
            raise ValueError('voxel hand contact: n_support 4 with support_joints [left wrist, right wrist, left '
                             'elbow, right elbow] (joint indices)')
        self.enc1 = block(in_channels, width)                         # 18 x 64, 2.5 cm cells
        self.enc2 = nn.Sequential(nn.MaxPool2d(2), block(width, 2 * width))   # 9 x 32, 5 cm cells: lifted
        self.enc3 = nn.Sequential(nn.MaxPool2d(2), block(2 * width, 4 * width))  # 4 x 16: global summary
        self.glob = nn.Sequential(nn.Linear(8 * width + (body_hidden if n_body else 0), global_channels),
                                  nn.LeakyReLU(0.1))
        if n_body:
            self.body = nn.Sequential(nn.Linear(n_body, body_hidden), nn.LeakyReLU(0.1))
        nx, ny, nz = (int(s) for s in vol_shape)
        self.vol_shape = (nx, ny, nz)
        R = torch.eye(3) if mat_R is None else torch.as_tensor(mat_R, dtype=torch.float32)
        o = torch.zeros(3) if mat_origin is None else torch.as_tensor(mat_origin, dtype=torch.float32)
        self.register_buffer('mat_R', R)
        self.register_buffer('mat_origin', o)
        # voxel centres in mat axes, (N, 3) with N = nz * ny * nx (z slowest, x fastest: the conv3d layout D, H, W)
        lo = torch.as_tensor(vol_lo, dtype=torch.float32)
        axes = [lo[a] + voxel_m * (torch.arange(n, dtype=torch.float32) + 0.5) for a, n in enumerate((nx, ny, nz))]
        zz, yy, xx = torch.meshgrid(axes[2], axes[1], axes[0], indexing='ij')
        centres = torch.stack([xx, yy, zz], -1)                       # (nz, ny, nx, 3)
        self.register_buffer('centres', centres.reshape(-1, 3))
        W, H = float(mat_size[0]), float(mat_size[1])
        # where each voxel column samples the 5 cm feature map (grid_sample's -1..1 = the mat's edges)
        grid = torch.stack([2 * centres[0, ..., 0] / W - 1, 2 * centres[0, ..., 1] / H - 1], -1)   # (ny, nx, 2)
        self.register_buffer('grid', grid[None])
        on_mat = ((grid.abs() <= 1).all(-1)).float()                  # (ny, nx)
        span = torch.stack([(centres[..., a] - centres[..., a].mean()) / max(float(centres[..., a].std()), 1e-6)
                            for a in range(3)])                        # (3, nz, ny, nx) normalised position
        self.register_buffer('where', torch.cat([span, on_mat.expand(nz, ny, nx)[None]], 0)[None])
        vc = int(vol_channels)
        if decoder not in ('2d', '3d'):
            raise ValueError(f'model.decoder: "2d" or "3d", not {decoder!r}')
        self.decoder = decoder
        if decoder == '3d':
            cin = 2 * width + global_channels + 4

            def conv3(dil):
                return nn.Sequential(nn.Conv3d(vc, vc, 3, padding=dil, dilation=dil), nn.BatchNorm3d(vc),
                                     nn.LeakyReLU(0.1))
            self.dec = nn.Sequential(nn.Conv3d(cin, vc, 1), nn.BatchNorm3d(vc), nn.LeakyReLU(0.1),
                                     conv3(1), conv3(2), conv3(4), conv3(1))
            self.head = nn.Conv3d(vc, n_joints, 1)
        else:
            cin = 2 * width + global_channels + 3                    # x, y, on-mat (height: the output channels)
            vc2 = 4 * vc

            def conv2(dil):
                return nn.Sequential(nn.Conv2d(vc2, vc2, 3, padding=dil, dilation=dil), nn.BatchNorm2d(vc2),
                                     nn.LeakyReLU(0.1))
            self.dec = nn.Sequential(nn.Conv2d(cin, vc2, 1), nn.BatchNorm2d(vc2), nn.LeakyReLU(0.1),
                                     conv2(1), conv2(2), conv2(4), conv2(1))
            self.head = nn.Conv2d(vc2, n_joints * nz, 1)
        nn.init.zeros_(self.head.weight)
        nn.init.zeros_(self.head.bias)
        if self.n_support:
            fc = vc if decoder == '3d' else 4 * vc
            self.register_buffer('support_joints', torch.as_tensor(support_joints, dtype=torch.long))
            self.support = nn.Sequential(nn.Linear(2 * fc + global_channels, support_hidden), nn.LeakyReLU(0.1),
                                         nn.Linear(support_hidden, 2))
        self._feats = None
        # per-joint prior: a Gaussian around the training mean pose (log-density), learnable
        mp = torch.zeros(n_joints, 3) if mean_pose is None else torch.as_tensor(mean_pose, dtype=torch.float32)
        mq = (mp - o) @ R.T                                           # mean pose in mat axes
        d2 = ((self.centres[None] - mq[:, None]) ** 2).sum(-1)        # (J, N)
        self.prior = nn.Parameter(-d2 / (2 * prior_sigma_m ** 2) if prior_sigma_m else torch.zeros_like(d2))
        self.register_buffer('mean_pose', mp)                         # kept for the checkpoint / baseline
        self.heatmap_weight = float(heatmap_weight or 0)
        self.target_sigma = float(target_sigma_m or voxel_m)
        self._last = None

    def heatmaps(self, x, body=None):
        """(B, J, N) log-scores per voxel (before the softmax)."""
        f1 = self.enc1(x)
        f2 = self.enc2(f1)                                            # (B, 2w, 9, 32)
        f3 = self.enc3(f2)
        g = torch.cat([f3.mean((2, 3)), f3.amax((2, 3))], 1)
        if self.n_body:
            if body is None:
                raise ValueError('this model needs the body features (model.body) with every input')
            g = torch.cat([g, self.body(body)], 1)
        g = self.glob(g)
        B = x.shape[0]
        nx, ny, nz = self.vol_shape
        under = F.grid_sample(f2, self.grid.expand(B, -1, -1, -1), mode='bilinear', padding_mode='zeros',
                              align_corners=False)                    # (B, 2w, ny, nx): the mat under each column
        if self.decoder == '3d':
            vol = torch.cat([under[:, :, None].expand(-1, -1, nz, -1, -1),
                             g[:, :, None, None, None].expand(-1, -1, nz, ny, nx),
                             self.where.expand(B, -1, -1, -1, -1)], 1)
            d = self.dec(vol)
            self._feats = (d.flatten(2), g) if self.n_support else None     # (B, vc, N)
            return self.head(d).flatten(2) + self.prior[None]
        plane = torch.cat([under, g[:, :, None, None].expand(-1, -1, ny, nx),
                           self.where[:, [0, 1, 3], 0].expand(B, -1, -1, -1)], 1)
        d = self.dec(plane)
        self._feats = (d.flatten(2), g) if self.n_support else None         # (B, 4 vc, ny * nx)
        out = self.head(d)                                            # (B, J * nz, ny, nx)
        return out.view(B, self.n_joints, nz * ny * nx) + self.prior[None]

    def forward(self, x, body=None):
        logits = self.heatmaps(x, body)
        self._last = logits if self.training else None
        p = torch.softmax(logits, dim=-1)                             # (B, J, N)
        if self.n_support:
            self.support_logits = self._support(p)
        q = p @ self.centres                                          # (B, J, 3) in mat axes
        return q @ self.mat_R + self.mat_origin                       # back to the training frame

    def _support(self, p):
        """(B, 4) hand-contact logits in posture.SUPPORT order (hand left, hand right, forearm left, right)."""
        feats, g = self._feats
        self._feats = None
        B = p.shape[0]
        a = p.detach()[:, self.support_joints]                       # (B, 4, N): l wrist, r wrist, l elbow, r elbow
        if self.decoder == '2d':
            nx, ny, nz = self.vol_shape
            a = a.view(B, 4, nz, ny * nx).sum(2)                      # where in the bed plane, any height
        att = torch.einsum('bcn,bkn->bkc', feats, a)                  # (B, 4, C): features under each joint
        sides = torch.stack([torch.cat([att[:, 0], att[:, 2], g], 1), torch.cat([att[:, 1], att[:, 3], g], 1)], 1)
        out = self.support(sides)                                     # (B, 2 sides, 2: hand, forearm)
        return torch.cat([out[:, :, 0], out[:, :, 1]], 1)

    def aux_loss(self, y, w):
        """Heatmap supervision for the last training forward pass: KL(Gaussian blob at the true joint || heatmap),
        weighted per joint like the coordinate loss (missing joints count 0), times heatmap_weight."""
        if not self.heatmap_weight or self._last is None:
            return y.new_zeros(())
        q = (y - self.mat_origin) @ self.mat_R.T                     # (B, J, 3) in mat axes
        d2 = ((self.centres[None, None] - q[:, :, None]) ** 2).sum(-1)   # (B, J, N)
        logt = torch.log_softmax(-d2 / (2 * self.target_sigma ** 2), -1)
        kl = (logt.exp() * (logt - torch.log_softmax(self._last, -1))).sum(-1)   # (B, J)
        self._last = None
        return self.heatmap_weight * (kl * w).sum() / w.sum().clamp_min(1e-6)
