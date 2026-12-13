"""VoxelPose: shapes, starts at the mean pose, maps the volume back to the training frame, and can learn."""
import unittest

import numpy as np
import torch

from mat2pose import voxel


def rot_z(deg):
    a = np.radians(deg)
    return np.array([[np.cos(a), np.sin(a), 0], [-np.sin(a), np.cos(a), 0], [0, 0, 1.0]])


class TestVoxel(unittest.TestCase):
    def make(self, R=None, origin=None, mean_pose=None, J=5, decoder='2d'):
        torch.manual_seed(0)
        R = np.eye(3) if R is None else R
        origin = np.zeros(3) if origin is None else origin
        mp = np.array([[0.4 + 0.2 * j, 0.2, -0.1] for j in range(J)]) @ R + origin if mean_pose is None else mean_pose
        net = voxel.VoxelPose(in_channels=4, n_joints=J, width=8, mean_pose=mp, mat_R=R.tolist(),
                              mat_origin=list(origin), mat_size=(1.6, 0.45), vol_lo=(-0.2, -0.4, -0.6),
                              vol_shape=(22, 12, 10), voxel_m=0.1, vol_channels=8, global_channels=8,
                              decoder=decoder)
        return net, mp

    def test_starts_at_the_mean_pose_in_the_training_frame(self):
        R, o = rot_z(20), np.array([0.3, -0.2, 0.5])
        for decoder in ('2d', '3d'):
            net, mp = self.make(R, o, decoder=decoder)
            net.eval()
            with torch.no_grad():
                out = net(torch.rand(3, 4, 18, 64)).numpy()
            self.assertEqual(out.shape, (3, 5, 3))
            # a Gaussian prior around each mean joint, inside the volume: the expected position is that joint
            np.testing.assert_allclose(out, np.broadcast_to(mp, out.shape), atol=0.01)

    def test_placement_from_takes(self):
        class Mat:
            def __init__(self, shift):
                self.corners = np.array([[0, 0, 0], [1.6, 0, 0], [1.6, 0.45, 0], [0, 0.45, 0]]) + shift
                self.rows, self.cols = 18, 64

        class Take:
            def __init__(self, shift):
                self.mat = Mat(shift)
        ys = np.random.default_rng(0).uniform([0, -0.5, -0.8], [1.9, 0.8, 0.4], (500, 4, 3))
        p = voxel.placement([Take([0.02, 0, 0]), Take([-0.02, 0, 0])], ys, np.ones((500, 4)))
        np.testing.assert_allclose(p['mat_origin'], [0, 0, 0], atol=1e-9)
        np.testing.assert_allclose(p['mat_size'], [1.6, 0.45], atol=1e-9)
        self.assertLess(p['vol_lo'][0], -0.09)
        self.assertEqual(len(p['vol_shape']), 3)
        self.assertGreaterEqual(p['vol_lo'][0] + 0.1 * p['vol_shape'][0], 1.9)

    def test_learns_to_follow_the_pressure(self):
        """One blob moving along the mat; the joints sit above it. A short fit must beat the mean pose."""
        net, _ = self.make(mean_pose=np.tile([0.8, 0.22, -0.1], (5, 1)))
        rng = np.random.default_rng(1)

        def batch(n):
            cx = rng.uniform(8, 56, n)
            cols = np.arange(64)
            img = np.exp(-((cols[None] - cx[:, None]) ** 2) / 8.0)        # (n, 64)
            x = np.repeat(img[:, None, None, :], 18, axis=2).repeat(4, axis=1).astype(np.float32)
            y = np.zeros((n, 5, 3), np.float32)
            y[..., 0] = ((cx + 0.5) * 0.025)[:, None]
            y[..., 1] = 0.22
            y[..., 2] = -0.1
            return torch.from_numpy(x), torch.from_numpy(y)
        opt = torch.optim.Adam(net.parameters(), lr=3e-3)
        xt, yt = batch(64)
        net.eval()
        with torch.no_grad():
            before = (net(xt) - yt).norm(dim=-1).mean().item()
        net.train()
        for _ in range(60):
            x, y = batch(32)
            loss = (net(x) - y).norm(dim=-1).mean()
            opt.zero_grad()
            loss.backward()
            opt.step()
        net.eval()
        with torch.no_grad():
            after = (net(xt) - yt).norm(dim=-1).mean().item()
        self.assertLess(after, 0.5 * before, (before, after))


if __name__ == '__main__':
    unittest.main()
