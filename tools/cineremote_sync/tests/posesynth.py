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


# A standing person, in body axes (x: the person's left, y: up, z: forward; metres, origin mid-hip), in
# MediaPipe landmark order.
_BODY = {
    'nose': (0, 0.72, 0.08), 'left_eye_inner': (0.015, 0.75, 0.07), 'left_eye': (0.03, 0.75, 0.065),
    'left_eye_outer': (0.045, 0.75, 0.06), 'left_ear': (0.07, 0.73, 0.0), 'mouth_left': (0.025, 0.69, 0.07),
    'left_shoulder': (0.18, 0.5, 0.0), 'left_elbow': (0.2, 0.22, 0.05), 'left_wrist': (0.22, -0.02, 0.12),
    'left_pinky': (0.24, -0.1, 0.13), 'left_index': (0.22, -0.1, 0.16), 'left_thumb': (0.2, -0.06, 0.15),
    'left_hip': (0.13, 0.0, 0.0), 'left_knee': (0.12, -0.42, 0.02), 'left_ankle': (0.12, -0.83, -0.02),
    'left_heel': (0.12, -0.88, -0.07), 'left_foot_index': (0.12, -0.88, 0.12),
}


def skeleton(centre=(0.4, 0.3, 0.9), yaw=0.0, elbow=0.0):
    """(33, 3) world landmarks (z up) of a standing person whose mid-hip is at `centre`, turned by `yaw` (rad)
    and with the left forearm raised by `elbow` (rad) about the elbow."""
    pts = np.zeros((pk.N_LM, 3))
    for i, name in enumerate(pk.LANDMARKS):
        key = name.replace('right', 'left')
        x, y, z = _BODY[key]
        pts[i] = (-x if name.startswith('right') or name == 'mouth_right' else x), y, z
    if elbow:
        e = pts[pk.IDX['left_elbow']].copy()
        Rx = pk.rodrigues([-elbow, 0, 0])
        for name in ('left_wrist', 'left_pinky', 'left_index', 'left_thumb'):
            pts[pk.IDX[name]] = e + Rx @ (pts[pk.IDX[name]] - e)
    to_world = np.array([[1.0, 0, 0], [0, 0, -1.0], [0, 1.0, 0]])     # body y -> world z, body z -> world -y
    return (pk.rodrigues([0, 0, yaw]) @ to_world @ pts.T).T + np.asarray(centre, float)


def body_scene(f=1500.0):
    """K and two camera poses looking at a person standing at (0.4, 0.3, 0.9)."""
    K = np.array([[f, 0, (W - 1) / 2], [0, f, (H - 1) / 2], [0, 0, 1]])
    target = (0.4, 0.3, 0.9)
    return K, {'camA': look_at((2.9, -1.9, 1.3), target), 'camB': look_at((-1.6, -3.0, 1.5), target)}


def world_landmarks(X, R):
    """MediaPipe-style world landmarks: metres, camera axes, origin at the hips' midpoint."""
    hip = (X[pk.IDX['left_hip']] + X[pk.IDX['right_hip']]) / 2
    return (np.asarray(R) @ (X - hip).T).T
