"""Live inference: mat frames in, the model's skeleton and the posture out, as they arrive.

    .venv/bin/python -m mat2pose.stream --model runs/<run>/model.pt

The recorder's Live page (tools/cineremote_sync/live_infer.py) starts this in ml/.venv and feeds it every mat
frame. A prediction comes out for each frame once the frames after it in the model's window have arrived (window
13, target 4: about 0.27 s at 15 fps), exactly as evaluate.py would predict it from the recorded take: the same
input encoding (clean.encode), the same touch gate (no prediction for a window with nobody touching the mat) and the
same bridging of skipped frames (data.bridge_frames copies of the frame before; a longer skip starts the window
over). Posture and movement events come from posture.py over the recent predictions, with the take's own
thresholds; the camera skeleton (live 3D), when sent, gets a posture of its own for comparison.

Everything is in one frame: the mat registration's (matreg: the AprilTag the mat.json is measured from). A model
trained in data.frame "tag:<id>" predicts in it already (the registration must use that tag); a "mat" model's
output is moved there with the registration.

stdin: a JSON header line, then exactly `len` bytes (tools/cineremote_sync/live.py WorkerClient framing):
  {"op": "mat", "corners": [r1c1, r1cN, rRcN, rRc1], "rows", "cols", "tag_id", "up": [x, y, z] | null}
  {"op": "frame", "key": k, "t": seconds, "seq": board frame counter | null, "sat": mV, "rows", "cols"}
      + rows * cols uint16 little-endian mV, row-major
  {"op": "camera", "t": seconds, "xyz": [[x, y, z] | null, ...] (the model's joints, in the mat's tag frame)}
  {"op": "trace", "id", "t0", "t1"}         the posture signals over t0..t1 (Engine.trace), for an event's replay
  {"op": "reset"}
stdout, JSON lines:
  {"op": "ready", "model": {...}}            once the model is loaded
  {"op": "mat", "ok": bool, "up": [x, y, z], "message"}
  {"op": "pred", "key", "t", "filled", "touch" (someone touching the mat), "contact" (someone on it: contact.py),
   "xyz" (J x [x, y, z], or null with nobody touching the mat), "posture",
   "signals": {"trunk_deg", "hip_m", "feet_m"}, "posture_cam", "ms"}
  {"op": "event", "event": {...}}            a posture.py event, once
  {"op": "event", "event": {...}, "update": true}   one sent before (the same type, t within 2 s), measured again
  {"op": "trace", "id", "t": [...], "trunk_deg", "hip_cm", "load", "hands", "forearms"}   the reply to a trace
  {"op": "error", "message"}
"""
from __future__ import annotations

import argparse
from collections import deque
import json
from pathlib import Path
import sys
import time

import numpy as np

from . import clean, contact as contact_mod, dataset, posture, takes as takes_mod

STATE_S = 20.0          # posture of the latest frame: from this much recent history (smoothing, the up direction)
EVENTS_S = 120.0        # movement events: over this much history
EVENTS_EVERY_S = 1.0
GAP_S = 0.5             # skeletons this far apart: nobody on the mat in between (posture.DEFAULTS lift_min_s)
PRE_GAP_S = 5.0         # kept before such a gap even when older than the history: the events need to see the gap
EDGE_S = 1.0            # an event this close to the history's start began before it: already sent, or never seen whole
UPDATE_S = 30.0         # an event found within this of the latest frame is sent again when its measurements change
                        # with the frames after it (a sit-down's settling, a sit-up's way on to the edge)
CAMERA_STALE_S = 1.5
SEQ_WRAP = 2 ** 32
OFF_MAT = 'off the mat'


def emit(obj):
    sys.stdout.write(json.dumps(obj, separators=(',', ':')) + '\n')
    sys.stdout.flush()


def _r(v, nd=4):
    return None if v is None or not np.isfinite(v) else round(float(v), nd)


class Window:
    """The model's input window over a live frame stream. push() one frame (mV, (rows, cols)) and get back the
    predictions it completes: [(target entry, xyz (J, 3) in the model's frame, or None with nobody on the mat)].
    An entry is {key, t, sat, frame, touch, contact, load, filled} (contact.py: touch = the model's gate, contact =
    someone on the bed)."""

    def __init__(self, cfg, predict, bridge=None):
        d = dataset.data_settings(cfg)
        self.window = int(d['window'])
        self.back, self.ahead = dataset.window_shape(d['window'], d['target'])
        self.clean = clean.settings(cfg)
        self.contact = contact_mod.settings(cfg)
        self.bridge = int(d.get('bridge_frames') or 0) if bridge is None else int(bridge)
        self.predict = predict                      # (window (W, R, C) mV, saturation mV) -> (J, 3)
        self.buf = deque(maxlen=self.window)
        self.last_seq = None
        self.gate = contact_mod.Gate(self.contact) if self.contact else None   # contact.py: runs along the frames
        self.circuit = dict(takes_mod.DEFAULT_CIRCUIT)

    def reset(self):
        self.buf.clear()
        self.last_seq = None
        self.gate = contact_mod.Gate(self.contact) if self.contact else None

    def _gates(self, frame):
        """{'touch': someone touching the mat (the model's gate), 'contact': someone on it (the events')}."""
        if self.gate is None:
            return {'touch': True, 'contact': True}
        on = self.gate.step(frame)
        return {'touch': self.gate.touch, 'contact': on}

    def _entry(self, key, t, sat, frame, filled=False):
        f = np.asarray(frame, dtype=np.float32)
        return {'key': key, 't': float(t), 'sat': float(sat), 'frame': f, **self._gates(f),
                'load': float(posture.mat_load(f[None])[0]), 'filled': filled}

    def push(self, key, t, seq, frame, sat):
        out = []
        if seq is not None and self.last_seq is not None:
            gap = (int(seq) - int(self.last_seq)) % SEQ_WRAP
            if gap == 0:                                   # the same frame again
                return out
            if gap - 1 > self.bridge:                      # too many skipped to bridge, or the counter went back (the
                self.buf.clear()                           # board restarted): the window starts over
            elif gap > 1 and self.buf:                      # stand-ins: copies of the frame before (takes.bridge_gaps)
                prev = self.buf[-1]
                for k in range(1, gap):
                    tt = prev['t'] + (float(t) - prev['t']) * k / gap
                    out += self._add(dict(prev, key=None, t=tt, filled=True, **self._gates(prev['frame'])))
        if seq is not None:
            self.last_seq = int(seq)
        out += self._add(self._entry(key, t, sat, frame))
        return out

    def _add(self, entry):
        self.buf.append(entry)
        if len(self.buf) < self.window:
            return []
        target = self.buf[self.back]
        if not any(e['touch'] for e in self.buf):         # contact.window_contact: nobody touching the mat
            return [(target, None)]
        x = np.stack([e['frame'] for e in self.buf])
        return [(target, self.predict(x, target['sat']))]

    def encode(self, x, sat):
        return clean.encode(x, self.clean, sat, self.circuit)


class PostureTrack:
    """Recent skeletons of one source -> its posture now, and (events=True) movement events, each once."""

    def __init__(self, joints, mat, events=False):
        self.joints, self.mat, self.with_events = joints, mat, events
        self.t, self.xyz, self.con, self.load = deque(), deque(), deque(), deque()
        self.seen = []                  # [type, t, the event as last sent]
        self.updated = []
        self.next_events = 0.0

    def add(self, t, xyz, con=True, load=0.0):
        if self.t and t <= self.t[-1]:
            return
        self.t.append(float(t))
        self.xyz.append(np.asarray(xyz, dtype=np.float64))
        self.con.append(bool(con))
        self.load.append(float(load))
        self._trim(t - (EVENTS_S if self.with_events else STATE_S))

    def _trim(self, since):
        """Drop the skeletons older than since, except the PRE_GAP_S before a gap that ends after it: someone off the
        mat for longer than the history and now back (the stand-up, exit and sit-down are found from that gap)."""
        if not self.t or self.t[0] >= since:
            return
        T = np.fromiter(self.t, dtype=np.float64, count=len(self.t))
        k = int(np.searchsorted(T, since))
        if 0 < k < len(T) and T[k] - T[k - 1] >= GAP_S:
            k = int(np.searchsorted(T, T[k - 1] - PRE_GAP_S))
        for _ in range(k):
            for d in (self.t, self.xyz, self.con, self.load):
                d.popleft()

    def _arrays(self, since):
        t = np.asarray(self.t)
        k = int(np.searchsorted(t, since))
        return t[k:], np.stack(list(self.xyz)[k:]), np.asarray(list(self.con)[k:]), np.asarray(list(self.load)[k:])

    def current(self):
        """(posture name, signals) at the latest skeleton; ('unknown', {}) with too little to go on."""
        if len(self.t) < 3 or self.mat is None:
            return 'unknown', {}
        t, xyz, _, _ = self._arrays(self.t[-1] - STATE_S)
        if len(t) < 3:
            return 'unknown', {}
        feat = posture.features(t, xyz, None, self.mat, self.joints)
        codes = posture.smooth(posture.classify(feat), feat['t'], posture.DEFAULTS['min_bout_s'])
        return posture.NAMES[int(codes[-1])], {'trunk_deg': _r(feat['elev_s'][-1], 1), 'hip_m': _r(feat['hip_s'][-1], 3),
                                               'feet_m': _r(feat['feet_h'][-1], 3)}

    def events(self, now, t_end):
        """New events since the last call (at most once a second)."""
        if not self.with_events or now < self.next_events or len(self.t) < 10 or self.mat is None:
            return []
        self.next_events = now + EVENTS_EVERY_S
        t, xyz, con, load = self._arrays(-np.inf)
        feat = posture.features(t, xyz, None, self.mat, self.joints)
        codes = posture.smooth(posture.classify(feat), feat['t'], posture.DEFAULTS['min_bout_s'])
        new = []
        for e in posture.detect_events(feat, codes, load, con, None, t_end):
            et = e.get('t')
            if et is None or et < t[0] + EDGE_S:
                continue
            old = next((s for s in self.seen if s[0] == e['type'] and abs(s[1] - et) < 2.0), None)
            if old is None:
                self.seen.append([e['type'], et, e])
                new.append(e)
            elif et > t_end - UPDATE_S and e != old[2]:
                old[1], old[2] = et, e
                self.updated.append(e)
        # forget an event only once its frames have left the history (not by the clock: with nobody on the mat no
        # skeletons come and the history stays as it was, events and all)
        self.seen = [s for s in self.seen if s[1] >= t[0] - 10.0]
        return new

    def pop_updates(self):
        """Events sent before whose measurements have changed since (found again by events())."""
        out, self.updated = self.updated, []
        return out


def scene_up(geometry, mean_pose_mat, up_hint=None):
    """The bed's normal pointing away from the floor, in the registration's frame: mat.json's up_m when given, else
    the mat's z axis turned towards where the training skeletons' shoulders were."""
    ez = geometry.R[2]
    if up_hint is not None and np.linalg.norm(up_hint) > 0:
        u = np.asarray(up_hint, dtype=float)
        return (u / np.linalg.norm(u)).tolist()
    s = 1.0
    if mean_pose_mat is not None:
        s = -1.0 if np.nanmedian(mean_pose_mat[..., 2]) < 0 else 1.0
    return (ez * s).tolist()


class Engine:
    """The model plus the window, the mat registration and the two posture tracks."""

    def __init__(self, model_path, device='cpu'):
        import torch
        from .evaluate import load_model
        torch.set_num_threads(1)
        self.torch = torch
        self.net, self.ck = load_model(model_path, device)
        self.device = device
        self.cfg = self.ck['config']
        self.joints = list(self.ck['joints'])
        self.frame = str(self.ck.get('frame') or 'world')
        self.n_body = len(self.ck.get('body_features') or [])
        self.window = Window(self.cfg, self._predict)
        self.geometry = None                     # the mat in the registration's (= output) frame
        self.to_out = None                       # model frame -> output frame
        self.mat_error = 'no mat registration yet'
        self.model_track = self.cam_track = None
        self.cam_t = -1e9
        self.ms = deque(maxlen=50)
        run = Path(model_path).resolve().parent
        self.info = {'run': run.name if run.parent.name == 'runs' else f'{run.parent.name}/{run.name}',
                     'path': str(model_path), 'frame': self.frame, 'joints': self.joints,
                     'window': self.window.window, 'ahead': self.window.ahead,
                     'model': (self.cfg.get('model') or {}).get('name', 'cnn'),
                     'train_takes': len(self.ck.get('train_takes') or []),
                     'body_features': self.ck.get('body_features') or []}

    def _predict(self, x, sat):
        xin = self.window.encode(x, sat)[None]
        t0 = time.perf_counter()
        with self.torch.no_grad():
            xt = self.torch.from_numpy(np.ascontiguousarray(xin)).to(self.device)
            b = self.torch.zeros(1, self.n_body) if self.n_body else None    # body measurements unknown: centre
            p = self.net(xt, b).cpu().numpy()[0]
        self.ms.append((time.perf_counter() - t0) * 1000)
        return self.to_out(p) if self.to_out is not None else p

    def set_mat(self, msg):
        """The registration (corners in its tag's frame). Returns the reply."""
        corners = np.asarray(msg['corners'], dtype=float)
        geometry = takes_mod.geometry_from_corners(corners, msg.get('rows', 18), msg.get('cols', 64))
        tag = msg.get('tag_id')
        if self.frame.startswith('tag:') and '+' not in self.frame:
            if str(tag) != self.frame[4:]:
                self.geometry, self.mat_error = None, (f'the model works in the frame of tag {self.frame[4:]}, '
                                                       f'the mat registration in tag {tag}')
                return {'op': 'mat', 'ok': False, 'message': self.mat_error}
            self.to_out = None
            mean_mat = geometry.to_mat(self.ck['mean_pose'])
        elif self.frame == 'mat':
            self.to_out = geometry.from_mat
            mean_mat = np.asarray(self.ck['mean_pose'])
        else:
            self.geometry, self.mat_error = None, f'models trained in the {self.frame!r} frame are not supported live'
            return {'op': 'mat', 'ok': False, 'message': self.mat_error}
        self.geometry, self.mat_error = geometry, None
        self.model_track = PostureTrack(self.joints, geometry, events=True)
        self.cam_track = PostureTrack(self.joints, geometry)
        self.window.reset()
        return {'op': 'mat', 'ok': True, 'up': [round(v, 5) for v in scene_up(geometry, mean_mat, msg.get('up'))]}

    def frame_in(self, hdr, data):
        """One mat frame -> the messages to send."""
        rows, cols = int(hdr.get('rows', 18)), int(hdr.get('cols', 64))
        if (rows, cols) != (int(self.ck['rows']), int(self.ck['cols'])):
            return [{'op': 'error', 'message': f'the mat sends {rows} x {cols}, the model wants '
                                               f"{self.ck['rows']} x {self.ck['cols']}"}]
        if self.geometry is None:
            return []
        frame = np.frombuffer(data, dtype='<u2', count=rows * cols).reshape(rows, cols)
        out = []
        now = time.monotonic()
        for target, xyz in self.window.push(hdr.get('key'), float(hdr['t']), hdr.get('seq'), frame,
                                            float(hdr.get('sat') or 3165)):
            msg = {'op': 'pred', 'key': target['key'], 't': round(target['t'], 4), 'filled': target['filled'],
                   'touch': target['touch'], 'contact': target['contact'], 'load': round(target['load'])}
            if xyz is None:
                msg.update(xyz=None, posture=OFF_MAT, signals={})
            else:
                self.model_track.add(target['t'], xyz, target['contact'], target['load'])
                name, sig = self.model_track.current()
                msg.update(xyz=np.round(xyz, 4).tolist(), posture=name, signals=sig)
            cam = None
            if self.cam_track is not None and self.cam_track.t and now - self.cam_t < CAMERA_STALE_S:
                cam = self.cam_track.current()[0]
            msg['posture_cam'] = cam
            msg['ms'] = round(float(np.mean(self.ms)), 2) if self.ms else None
            out.append(msg)
            if self.model_track is not None:
                out += [{'op': 'event', 'event': e} for e in self.model_track.events(now, target['t'])]
                out += [{'op': 'event', 'event': e, 'update': True} for e in self.model_track.pop_updates()]
        return out

    def camera_in(self, hdr):
        if self.cam_track is None or not isinstance(hdr.get('xyz'), list) or len(hdr['xyz']) != len(self.joints):
            return
        xyz = np.array([p if isinstance(p, list) and len(p) == 3 else [np.nan] * 3 for p in hdr['xyz']], dtype=float)
        if np.isfinite(xyz).all(1).sum() < 6:
            return
        self.cam_track.add(float(hdr['t']), xyz)
        self.cam_t = time.monotonic()

    def trace(self, hdr):
        """The posture signals over [t0, t1] from the model's recent skeletons, smoothed over all of them as for its
        events (posture.features), for the Live page's replay of an event: per skeleton t, trunk_deg (0 flat, 90
        upright), hip_cm above the mattress, load (the mat's summed mV), and hands / forearms on the mattress (0
        none, 1 left, 2 right, 3 both)."""
        out = {'op': 'trace', 'id': hdr.get('id'), 't': []}
        tr = self.model_track
        if tr is None or len(tr.t) < 3:
            return out
        t, xyz, _, load = tr._arrays(-np.inf)
        f = posture.features(t, xyz, None, tr.mat, tr.joints)
        s = slice(int(np.searchsorted(t, float(hdr['t0']))), int(np.searchsorted(t, float(hdr['t1']), 'right')))
        sides = lambda l, r: (l[s].astype(int) + 2 * r[s].astype(int)).tolist()
        out.update(t=[round(float(x), 3) for x in t[s]], trunk_deg=[_r(v, 1) for v in f['elev_s'][s]],
                   hip_cm=[_r(v * 100, 1) for v in f['hip_s'][s]], load=[round(float(v)) for v in load[s]],
                   hands=sides(f['hand_l'], f['hand_r']),
                   forearms=sides(f['forearm_l'] & ~f['hand_l'], f['forearm_r'] & ~f['hand_r']))
        return out

    def reset(self):
        self.window.reset()
        if self.geometry is not None:
            self.model_track = PostureTrack(self.joints, self.geometry, events=True)
            self.cam_track = PostureTrack(self.joints, self.geometry)


def read_exact(stream, n):
    buf = b''
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return buf


def main(argv=None):
    ap = argparse.ArgumentParser(description='Live pressure -> skeleton + posture (for the recorder\'s Live page).')
    ap.add_argument('--model', type=Path, required=True)
    ap.add_argument('--device', default='cpu')
    args = ap.parse_args(argv)
    try:
        eng = Engine(args.model, args.device)
    except Exception as e:                                       # noqa: BLE001
        emit({'op': 'error', 'message': f'cannot load {args.model}: {e}'})
        return 1
    emit({'op': 'ready', 'model': eng.info})
    stdin = sys.stdin.buffer
    while True:
        line = stdin.readline()
        if not line:
            return 0
        try:
            hdr = json.loads(line)
            data = read_exact(stdin, int(hdr.get('len') or 0))
        except EOFError:
            return 0
        except ValueError:
            continue
        op = hdr.get('op')
        try:
            if op == 'frame':
                for m in eng.frame_in(hdr, data):
                    emit(m)
            elif op == 'camera':
                eng.camera_in(hdr)
            elif op == 'mat':
                emit(eng.set_mat(hdr))
            elif op == 'trace':
                emit(eng.trace(hdr))
            elif op == 'reset':
                eng.reset()
        except Exception as e:                                   # noqa: BLE001
            emit({'op': 'error', 'message': f'{op}: {type(e).__name__}: {e}'})


if __name__ == '__main__':
    sys.exit(main())
