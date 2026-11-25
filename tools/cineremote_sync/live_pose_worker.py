#!/usr/bin/env python3
"""Live 2D pose for the dashboard's Live 3D view, plus an occasional AprilTag check. Runs in .venv-pose, niced,
fed by live.py over stdin, one frame at a time per camera; it writes no files.

stdin: a JSON header line, then (for frame / tags) exactly `len` bytes of JPEG.
  {"op": "config", "model": "full"|"heavy", "detection_conf", "presence_conf", "tracking_conf",
   "contrast_boost": bool, "contrast_strength": CLAHE clip limit}     (any subset; applies to the next frame)
  {"op": "frame", "cam": "camA", "id": 12, "t_ms": 123456, "len": N}
  {"op": "tags", "cam": "camA", "id": 13, "len": N, "K_ref": 3x3, "ref_size": [w, h] (K_ref is for a picture of
   that size; it is scaled to this image's), "dist": [5], "world": {"<tag id>": 4x3 corners in the world frame},
   "R0": 3x3, "t0": [3]}      (R0/t0: the current camera pose, world->camera)
  {"op": "quit"}
stdout: JSON lines. {"op": "ready", "model"} once, then one reply per request (same cam and id):
  {"op": "config", "model", "reload": the landmarkers are recreated (model or a confidence changed), "contrast"}
  {"op": "pose", "cam", "id", "t_ms", "w", "h", "points": [[x, y, vis, pres] x33] | null,
   "world": [[x, y, z] x33] m, hip-centred, camera-aligned (MediaPipe world landmarks) | null,
   "contrast": CLAHE clip limit used | null, "ms", "cpu_s"}
  {"op": "tags", "cam", "id", "w", "h", "tags": {"<id>": 4x2}, "err0_px": mean corner error of R0/t0 | null,
   "pnp": {"R", "t", "err_px", "n_tags"} | null, "ms", "cpu_s"}
  {"op": "error", "cam", "id", "error"}
cpu_s is this process's CPU time so far (live.py turns it into a CPU %). Pixels are of the image as sent.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent


def send(obj):
    sys.stdout.write(json.dumps(obj, separators=(',', ':')) + '\n')
    sys.stdout.flush()


def read_exact(stream, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return bytes(buf)


class Poser:
    """One MediaPipe PoseLandmarker per camera, VIDEO mode (needs strictly increasing timestamps)."""

    def __init__(self, model_path, detection_conf=0.5, presence_conf=0.5, tracking_conf=0.5):
        import mediapipe as mp
        self.mp = mp
        self.model_path = str(model_path)
        self.conf = (float(detection_conf), float(presence_conf), float(tracking_conf))
        self.lm = {}
        self.last_ms = {}
        self.created = 0

    def configure(self, model_path=None, detection_conf=None, presence_conf=None, tracking_conf=None):
        """New model or confidences: the landmarkers are recreated on their next frame. Returns whether they are."""
        path = str(model_path) if model_path else self.model_path
        new = tuple(float(v) if v is not None else old for v, old in
                    zip((detection_conf, presence_conf, tracking_conf), self.conf))
        if path == self.model_path and new == self.conf:
            return False
        self.model_path, self.conf = path, new
        for lm, _size in self.lm.values():
            lm.close()
        self.lm.clear()
        self.last_ms.clear()
        return True

    def _landmarker(self, cam, size):
        cur = self.lm.get(cam)
        if cur is not None and cur[1] == size:
            return cur[0]
        if cur is not None:
            cur[0].close()
        vision = self.mp.tasks.vision
        opts = vision.PoseLandmarkerOptions(
            base_options=self.mp.tasks.BaseOptions(model_asset_path=self.model_path),
            running_mode=vision.RunningMode.VIDEO, num_poses=1, min_pose_detection_confidence=self.conf[0],
            min_pose_presence_confidence=self.conf[1], min_tracking_confidence=self.conf[2])
        lm = vision.PoseLandmarker.create_from_options(opts)
        self.created += 1
        self.lm[cam] = (lm, size)
        self.last_ms.pop(cam, None)
        return lm

    def __call__(self, cam, bgr, t_ms):
        import cv2
        h, w = bgr.shape[:2]
        lm = self._landmarker(cam, (w, h))
        ms = max(int(t_ms), self.last_ms.get(cam, -1) + 1)
        self.last_ms[cam] = ms
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        res = lm.detect_for_video(self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb), ms)
        if not res.pose_landmarks:
            return None, None
        pts = [[round(p.x * w, 2), round(p.y * h, 2), round(float(p.visibility or 0), 3),
                round(float(p.presence or 0), 3)] for p in res.pose_landmarks[0]]
        world = None
        if res.pose_world_landmarks:
            world = [[round(p.x, 4), round(p.y, 4), round(p.z, 4)] for p in res.pose_world_landmarks[0]]
        return pts, world


_CLAHE = {}


def enhance(bgr, strength):
    """Contrast boost: CLAHE on the luminance (LAB L) only, colours kept."""
    import cv2
    clahe = _CLAHE.get(strength)
    if clahe is None:
        clahe = _CLAHE[strength] = cv2.createCLAHE(clipLimit=float(strength), tileGridSize=(8, 8))
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    lab[:, :, 0] = clahe.apply(lab[:, :, 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def scale_k(K, ref_size, size):
    """The same field of view at another picture size (as live.scale_intrinsics)."""
    K = np.asarray(K, float)
    sx, sy = size[0] / ref_size[0], size[1] / ref_size[1]
    return np.array([[K[0, 0] * sx, K[0, 1] * sx, (K[0, 2] + 0.5) * sx - 0.5],
                     [0.0, K[1, 1] * sy, (K[1, 2] + 0.5) * sy - 0.5], [0.0, 0.0, 1.0]])


def tag_check(tags, K, dist, world, R0, t0):
    """Mean corner error of the current pose, and a PnP pose from every known tag seen (needs >= 2)."""
    import cv2
    K = np.asarray(K, float)
    dist = np.asarray(dist or [0, 0, 0, 0, 0], float)
    obj, img = [], []
    for tid, c in tags.items():
        w = world.get(str(tid))
        if w is not None:
            obj.append(np.asarray(w, float))
            img.append(np.asarray(c, float))
    if not obj:
        return None, None
    obj, img = np.concatenate(obj), np.concatenate(img)
    err0 = None
    if R0 is not None and t0 is not None:
        rv0, _ = cv2.Rodrigues(np.asarray(R0, float))
        proj, _ = cv2.projectPoints(obj, rv0, np.asarray(t0, float), K, dist)
        err0 = float(np.mean(np.linalg.norm(proj.reshape(-1, 2) - img, axis=1)))
    pnp = None
    if len(obj) >= 8:
        if R0 is not None and t0 is not None:
            ok, rv, tv = cv2.solvePnP(obj, img, K, dist, rv0.copy(), np.asarray(t0, float).reshape(3, 1).copy(),
                                      useExtrinsicGuess=True, flags=cv2.SOLVEPNP_ITERATIVE)
        else:
            ok, rv, tv = cv2.solvePnP(obj, img, K, dist, flags=cv2.SOLVEPNP_SQPNP)
        if ok:
            proj, _ = cv2.projectPoints(obj, rv, tv, K, dist)
            err = float(np.mean(np.linalg.norm(proj.reshape(-1, 2) - img, axis=1)))
            R, _ = cv2.Rodrigues(rv)
            pnp = {'R': np.round(R, 6).tolist(), 't': np.round(tv.ravel(), 5).tolist(), 'err_px': round(err, 2),
                   'n_tags': len(obj) // 4}
    return err0, pnp


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--models', default=str(HERE / 'models'))
    ap.add_argument('--model', choices=('full', 'heavy'), default='full')
    args = ap.parse_args(argv)
    try:
        os.nice(10)
    except OSError:
        pass
    import cv2
    cv2.setNumThreads(1)          # small pictures: OpenCV's thread pool costs more CPU than it saves
    model = Path(args.models) / f'pose_landmarker_{args.model}.task'
    if not model.exists():
        send({'op': 'fatal', 'error': f'{model.name} is missing: run setup.sh'})
        os._exit(2)
    poser = Poser(model)
    contrast = None
    tags = None
    send({'op': 'ready', 'model': model.stem})
    stdin = sys.stdin.buffer
    while True:
        line = stdin.readline()
        if not line:
            break
        try:
            req = json.loads(line)
        except ValueError:
            continue
        op = req.get('op')
        if op == 'quit':
            break
        if op == 'config':
            try:
                path = None
                if req.get('model'):
                    path = Path(args.models) / f"pose_landmarker_{req['model']}.task"
                    if req['model'] not in ('full', 'heavy') or not path.exists():
                        raise ValueError(f'{path.name} is missing: run setup.sh')
                reload = poser.configure(path, req.get('detection_conf'), req.get('presence_conf'),
                                         req.get('tracking_conf'))
                if 'contrast_boost' in req or 'contrast_strength' in req:
                    on = req.get('contrast_boost', contrast is not None)
                    contrast = float(req.get('contrast_strength') or contrast or 2.0) if on else None
                send({'op': 'config', 'model': Path(poser.model_path).stem, 'reload': reload,
                      'conf': list(poser.conf), 'contrast': contrast})
            except (ValueError, TypeError) as e:
                send({'op': 'error', 'cam': None, 'id': req.get('id'), 'error': f'config: {e}'[:300]})
            continue
        try:
            data = read_exact(stdin, int(req.get('len') or 0)) if op in ('frame', 'tags') else b''
        except EOFError:
            break
        t0 = time.perf_counter()
        try:
            bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
            if bgr is None:
                raise ValueError('not a decodable image')
            h, w = bgr.shape[:2]
            if op == 'frame':
                if contrast is not None:
                    bgr = enhance(bgr, contrast)
                pts, world = poser(req['cam'], bgr, req.get('t_ms', 0))
                send({'op': 'pose', 'cam': req['cam'], 'id': req.get('id'), 't_ms': req.get('t_ms'), 'w': w, 'h': h,
                      'points': pts, 'world': world, 'contrast': contrast,
                      'ms': round((time.perf_counter() - t0) * 1000, 2), 'cpu_s': round(time.process_time(), 3)})
            elif op == 'tags':
                if tags is None:
                    from pose_worker import tag_finder      # one detector per process, never freed
                    tags = tag_finder()
                found = tags(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY))
                K = None
                if req.get('K_ref') and req.get('ref_size'):
                    K = scale_k(req['K_ref'], req['ref_size'], (w, h))
                err0, pnp = tag_check(found, K, req.get('dist'), req.get('world') or {},
                                      req.get('R0'), req.get('t0')) if K is not None else (None, None)
                send({'op': 'tags', 'cam': req['cam'], 'id': req.get('id'), 'w': w, 'h': h,
                      'tags': {str(k): np.round(v, 2).tolist() for k, v in found.items()},
                      'err0_px': None if err0 is None else round(err0, 2), 'pnp': pnp,
                      'ms': round((time.perf_counter() - t0) * 1000, 2), 'cpu_s': round(time.process_time(), 3)})
        except Exception as e:   # one bad frame never stops the worker
            send({'op': 'error', 'cam': req.get('cam'), 'id': req.get('id'), 'error': f'{type(e).__name__}: {e}'[:300]})
    sys.stdout.flush()
    os._exit(0)       # skip native destructors (pupil_apriltags, MediaPipe): nothing to save


if __name__ == '__main__':
    main()
