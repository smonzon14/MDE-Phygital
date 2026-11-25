"""Synthetic two-camera scenes for the pose pipeline tests: cameras looking at tag25h9 tags (rendered with
cv2.aruco.generateImageMarker and warped into each view) and at random 3D "body" points. Needs cv2 for
rendering; the geometry helpers are numpy only."""
import numpy as np

import posekit as pk

W, H = 1214, 2160                       # the phones' upright frame


def look_at(centre, target, up=(0, 0, 1)):
    """World->camera (R, t) for a camera at centre looking at target (OpenCV: x right, y down, z forward)."""
    centre, target, up = (np.asarray(v, float) for v in (centre, target, up))
    z = target - centre
    z /= np.linalg.norm(z)
    x = np.cross(z, up)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.stack([x, y, z])
    return R, -R @ centre


def scene(f=1500.0):
    """K, camera poses (world = tag 0 frame), tag poses (tag->world) for tags 0, 1, 2."""
    K = np.array([[f, 0, (W - 1) / 2], [0, f, (H - 1) / 2], [0, 0, 1]])
    cams = {'camA': look_at((2.6, -1.6, 1.4), (0.4, 0.3, 0.0)), 'camB': look_at((-1.2, -2.9, 1.6), (0.4, 0.3, 0.0))}
    tilt = pk.rodrigues([0.35, 0.0, 0.0])
    tags = {0: (np.eye(3), np.zeros(3)), 1: (pk.rodrigues([0, 0, 0.6]), np.array([0.9, 0.5, 0.0])),
            2: (tilt, np.array([0.1, 1.1, 0.05]))}
    return K, cams, tags


def render(K, R, t, tags, size=pk.TAG_SIZE_M, background=170):
    import cv2
    img = np.full((H, W), background, np.uint8)
    d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_25h9)
    cell = 20
    for tid, (Rt, tt) in tags.items():
        marker = cv2.aruco.generateImageMarker(d, tid, 7 * cell)
        pad = 2 * cell
        canvas = np.full((7 * cell + 2 * pad,) * 2, 255, np.uint8)
        canvas[pad:pad + 7 * cell, pad:pad + 7 * cell] = marker
        c = canvas.shape[0] / 2
        # canvas pixel (u, v) -> tag plane (x right, y up), metres
        S = np.array([[size / (7 * cell), 0, -c * size / (7 * cell)], [0, -size / (7 * cell), c * size / (7 * cell)],
                      [0, 0, 1]])
        M = R @ Rt
        Hm = K @ np.column_stack([M[:, 0], M[:, 1], R @ tt + t]) @ S
        cv2.warpPerspective(canvas, Hm, (W, H), dst=img, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_TRANSPARENT)
    return img


def tag_corners_px(K, R, t, tags, size=pk.TAG_SIZE_M):
    """Ground-truth corners (TL, TR, BR, BL) of each tag in the image."""
    obj = pk.tag_object_points(size)
    return {tid: pk.project(K, R, t, obj @ Rt.T + tt)[0] for tid, (Rt, tt) in tags.items()}


def body_points(n=600, seed=0):
    rng = np.random.default_rng(seed)
    return rng.uniform([-0.3, -0.2, 0.0], [1.2, 1.4, 1.6], size=(n, 3))
