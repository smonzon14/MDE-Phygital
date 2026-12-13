"""The Live page: what the mat model sees right now. Its skeleton and posture (and movement events) from the live
mat frames, with the camera skeleton (live 3D) and its posture beside it for comparison.

The model runs in ml/ (ml/mat2pose/stream.py, in ml/.venv: torch) as a worker process. Every mat frame goes to it
while a Live page has looked in the last POLL_ACTIVE_S (it keeps the posture history meanwhile, so events are not
missed between visits); it predicts each frame once the rest of the model's window has arrived, the same
predictions evaluate.py makes from a recorded take.

Coordinates: the frame of the AprilTag the mat registration is measured from (mat.json: the newest take's fitted
one, else calibration/mat.json), which is the frame the model was trained in (data.frame "tag:1"). The camera
skeleton comes from live.py in the world frame of its calibration take and is moved into the tag's frame.

GET  /live                        the page (live.html, read from disk on every request)
GET  /api/live_infer[?cam=1]      see LiveInference.view; cam=1 also keeps live 3D's camera pose model running
GET  /api/live_infer/event?id=N   one movement event's replay (LiveInference.replay): the mat frames, the model's
                                  skeleton and posture signals from a little before it to a little after
POST /api/live_infer/settings     {"model": "<run folder name under ml/runs>"}: switch models (remembered in
                                  live_model.local.json)
"""
from __future__ import annotations

import base64
from collections import deque
import json
import logging
from pathlib import Path
import threading
import time

import numpy as np

import matreg

log = logging.getLogger('mde.live_infer')

POLL_ACTIVE_S = 600.0        # keep inferring this long after the last Live page poll
CAMERA_POLL_S = 3.0          # the page asked for the camera skeleton this recently
CAMERA_EVERY_S = 0.06
PRED_STALE_S = 2.0
TIMELINE_S = 60 * 60.0
SEGMENT_JOIN_S = 2.0         # the same posture again within this: one segment
EVENTS_MAX = 40
FRAME_RING = 64
REG_REFRESH_S = 30.0
RESTART_BACKOFF_S = (2, 5, 10, 30, 60)
HISTORY_S = 150.0            # mat frames and the model's output kept this long, to cut events' replays from (the
                             # worker finds events over its last 120 s)
REPLAY_MAX_S = 40.0
# seconds of replay before an event starts and after it ends; a turn's 't' is when the new side is reached, an exit's
# the last contact, a sit-down's touchdown (the weight settles after it)
REPLAY_PAD_S = {'turn': (6, 3), 'exit': (5, 3), 'sit_down': (3, 5), 'return': (3, 4), 'stand_up': (3, 4),
                'edge_sit': (4, 5)}
CAMERA_MATCH_S = 0.15


def replay_window(e):
    """(start, end) unix seconds of an event's replay: from a little before it starts (a stand-up: the forward lean's
    onset) to a little after it ends, at most REPLAY_MAX_S."""
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    t = float(e['t'])
    start = min(t, e['onset']) if num(e.get('onset')) else t
    end = max(t, e['end']) if num(e.get('end')) and e.get('type') != 'edge_sit' else t   # edge_sit: its start
    before, after = REPLAY_PAD_S.get(e.get('type'), (3, 3))
    a = start - before
    return a, min(end + after, a + REPLAY_MAX_S)


def add_arguments(p):
    g = p.add_argument_group('Live page (mat model inference)')
    g.add_argument('--no-live-infer', action='store_true', help='no Live page / live mat model')
    g.add_argument('--live-model', type=Path, default=None,
                   help='model.pt for the Live page (default: the one picked on the page, else the newest '
                        'ml/runs/*all_takes*/model.pt)')
    g.add_argument('--ml-python', type=Path, default=None, help='Python of the ml environment (default ml/.venv)')


def create(args, capture, cameras, orch, here):
    if getattr(args, 'no_live_infer', False):
        return None
    here = Path(here)
    ml_dir = here.parent.parent / 'ml'
    return LiveInference(capture, orch=orch, here=here, ml_dir=ml_dir,
                         python=getattr(args, 'ml_python', None) or ml_dir / '.venv' / 'bin' / 'python',
                         model=getattr(args, 'live_model', None))


def view_from(take, reg):
    """Between the take's two cameras, in the registration tag's frame (where the 3D view looks from), or None."""
    try:
        cj = json.loads((Path(take) / 'cameras.json').read_text(encoding='utf-8'))
        tag = cj['tags_world'][str(reg['tag_id'])]
        R, c = np.asarray(tag['R'], float), np.asarray(tag['centre_m'], float)
        pos = []
        for cam in (cj.get('cameras') or {}).values():
            e = cam['extrinsics']
            Rc, tc = np.asarray(e['R_world_to_cam'], float), np.asarray(e['t_world_to_cam_m'], float)
            pos.append(R.T @ (-Rc.T @ tc - c))
        return np.round(np.mean(pos, axis=0), 3).tolist() if pos else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def find_registration(sessions_dir, calibration_dir):
    """(registration dict, take folder or None): the newest take's own mat.json, else calibration/mat.json."""
    def when(p):
        name = p.parent.name
        return (name.split('_', 1)[1] if '_' in name else '', name)
    for path in sorted(Path(sessions_dir).glob('*/mat.json'), key=when, reverse=True):
        try:
            reg = matreg.load(None, path.parent)
        except (OSError, ValueError, KeyError):
            continue
        if reg:
            return reg, path.parent
    try:
        reg = matreg.load(calibration_dir)
    except (OSError, ValueError, KeyError):
        reg = None
    return (reg, None) if reg else (None, None)


class LiveInference:
    name = 'live_infer'
    prefixes = ('/live', '/api/live_infer')

    def __init__(self, capture, *, here, ml_dir, python, model=None, orch=None, sessions_dir=None,
                 calibration_dir=None, worker_factory=None, tick_s=0.05):
        import posekit
        self.capture, self.orch = capture, orch
        self.here, self.ml_dir, self.python = Path(here), Path(ml_dir), Path(python)
        self.sessions_dir = Path(sessions_dir) if sessions_dir else Path(capture.output)
        self.calibration_dir = Path(calibration_dir) if calibration_dir else self.here / 'calibration'
        self.choice_file = self.here / 'live_model.local.json'
        self.model_arg = Path(model) if model else None
        self.model_id = None if self.model_arg else self._saved_choice()
        self.worker_factory, self.tick_s = worker_factory, tick_s
        self.landmarks = list(posekit.LANDMARKS)
        self.lock = threading.RLock()
        self.last_poll = -1e9
        self.cam_poll = -1e9
        self.state, self.detail = 'idle', 'waiting for the Live page'
        self.worker = None
        self.worker_error = None
        self._restarts, self._next_start = 0, 0.0
        self.model_info = None
        self.reg, self.reg_take, self.reg_key, self.scene = None, None, None, None
        self._next_reg = 0.0
        self._mat_sent = None
        self.mat_ok, self.mat_note = None, None
        self._queue = deque(maxlen=256)
        self._ring = deque(maxlen=FRAME_RING)
        self._key = 0
        self._active = False
        self.units_note = None
        self.pred, self.pred_wall = None, -1e9
        self._pred_times = deque(maxlen=30)
        self.timeline = deque()
        self.events = deque(maxlen=EVENTS_MAX)
        self._event_id = 0
        self._hist = deque()                 # [key, t, mat values (uint16), the model's prediction or None]
        self._hist_key = {}
        self._cam_hist = deque()             # (t, camera skeleton points in the tag frame)
        self._clips = {}                     # event id -> {a, b, frames (None until cut), trace, take}
        self.cam, self.cam_note = None, None
        self._cam_sent, self._next_cam = None, 0.0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        capture.frame_listeners.append(self._on_frame)

    # -- lifecycle
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name='live-infer', daemon=True)
            self._thread.start()

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._stop_worker()

    def _stop_worker(self):
        w, self.worker = self.worker, None
        self._mat_sent = None
        if w is not None:
            w.close()

    def status(self):
        p = self.pred if time.time() - self.pred_wall < PRED_STALE_S else None
        return {'state': self.state, 'posture': p['posture'] if p else None, 'model': self.current_model_id()}

    # -- models (ml/runs/<run>/model.pt)
    def models(self):
        out = []
        for p in (self.ml_dir / 'runs').glob('*/model.pt'):
            try:
                out.append((p.stat().st_mtime, p.parent.name))
            except OSError:
                continue
        return [name for _, name in sorted(out, reverse=True)]

    def _saved_choice(self):
        try:
            return str(json.loads(self.choice_file.read_text(encoding='utf-8')).get('model') or '') or None
        except (OSError, ValueError, AttributeError):
            return None

    def current_model_id(self):
        if self.model_arg is not None:
            return self.model_arg.parent.name
        names = self.models()
        if self.model_id in names:
            return self.model_id
        return next((n for n in names if 'all_takes' in n), names[0] if names else None)

    def model_path(self):
        if self.model_arg is not None:
            return self.model_arg
        mid = self.current_model_id()
        return self.ml_dir / 'runs' / mid / 'model.pt' if mid else None

    def choose_model(self, mid):
        if self.model_arg is not None:
            return 409, {'ok': False, 'message': 'The model is fixed by --live-model'}
        if mid not in self.models():
            return 404, {'ok': False, 'message': f'no model.pt in ml/runs/{mid}'}
        with self.lock:
            self.model_id = mid
            try:
                self.choice_file.write_text(json.dumps({'model': mid}) + '\n', encoding='utf-8')
            except OSError:
                pass
            self._stop_worker()
            self._restarts, self._next_start, self.worker_error = 0, 0.0, None
            self.model_info = None
        return 200, {'ok': True, 'model': mid, 'message': f'Live model: {mid}'}

    # -- HTTP
    def handle(self, h, method, path, query, body):
        if method == 'GET' and path == '/live':
            f = self.here / 'live.html'
            if not f.is_file():
                return False
            h._reply(200, f.read_text(encoding='utf-8'), 'text/html')
            return True
        if method == 'GET' and path == '/api/live_infer':
            h._reply(200, self.view(cam=(query.get('cam') or ['0'])[0] == '1'))
            return True
        if method == 'GET' and path == '/api/live_infer/event':
            try:
                eid = int((query.get('id') or [''])[0])
            except ValueError:
                h._reply(400, {'ok': False, 'message': 'id: an event number'})
                return True
            code, reply = self.replay(eid)
            h._reply(code, reply)
            return True
        if method == 'POST' and path == '/api/live_infer/settings':
            code, reply = self.choose_model(str((body or {}).get('model') or ''))
            h._reply(code, reply)
            return True
        return False

    def view(self, cam=False):
        """Everything the page draws. Times are unix seconds; points are in the mat tag's frame, as 33 MediaPipe
        landmarks (the model's joints filled in, the rest null) for static/view3d.js."""
        mono, now = time.monotonic(), time.time()
        self.last_poll = mono
        if cam:
            self.cam_poll = mono
        self._wake.set()
        with self.lock:
            p = self.pred if now - self.pred_wall < PRED_STALE_S else None
            cur = None
            if p is not None:
                since = self.timeline[-1][0] if self.timeline and self.timeline[-1][2] == p['posture'] else p['t']
                cur = {'t': p['t'], 'age_ms': round((now - p['t']) * 1000), 'posture': p['posture'],
                       'since': round(since, 2), 'contact': p['contact'], 'touch': p.get('touch', p['contact']),
                       'load_mv': p.get('load'),
                       'signals': p.get('signals') or {}, 'posture_cam': p.get('posture_cam'),
                       'points': self._as_landmarks(p.get('xyz'))}
            frame = self._frame_for(p)
            camera = None
            if cam:
                camera = dict(self.cam, note=self.cam_note) if self.cam else {'note': self.cam_note}
            lat = self.capture.latest_mono
            mat_age = None if lat is None else round((time.monotonic_ns() - lat) / 1e6)
            info = self.model_info
            return {
                'state': self.state, 'detail': self.detail, 'now_t': round(now, 3),
                'model': dict(info or {}, id=self.current_model_id()), 'models': self.models(),
                'model_fixed': self.model_arg is not None,
                'scene': self.scene, 'mat_registration': self._reg_view(),
                'current': cur, 'frame': frame, 'camera': camera,
                'timeline': [[round(a, 2), round(b, 2), n] for a, b, n in self.timeline],
                'events': [self._event_view(e) for e in self.events],
                'stats': {'pred_fps': self._rate(self._pred_times), 'infer_ms': p.get('ms') if p else None,
                          'mat_age_ms': mat_age, 'mat_fps': self._mat_fps()},
                'units_note': self.units_note,
            }

    def _reg_view(self):
        if not self.reg:
            return None
        return {'take': self.reg_take.name if self.reg_take else None, 'source': self.reg.get('source'),
                'tag_id': self.reg['tag_id'], 'ok': self.mat_ok, 'note': self.mat_note}

    def _as_landmarks(self, xyz):
        if not xyz or not self.model_info:
            return None
        pts = [None] * len(self.landmarks)
        for name, q in zip(self.model_info.get('joints') or [], xyz):
            if name in self.landmarks and q is not None:
                pts[self.landmarks.index(name)] = q
        return pts

    def _frame_for(self, p):
        """The mat frame the prediction is for (its window's target), else the latest one."""
        ring = list(self._ring)
        if not ring:
            return None
        pick = ring[-1]
        if p is not None:
            pick = next((e for e in reversed(ring) if e[0] == p.get('key')), None) or \
                next((e for e in reversed(ring) if e[1] <= p['t'] + 1e-6), ring[-1])
        key, t, f = pick
        return {'t': round(t, 3), 'rows': f['rows'], 'cols': f['cols'], 'values': f['values'],
                'saturation_mv': f.get('saturation_mv')}

    def _mat_fps(self):
        try:
            with self.capture.lock:
                return self.capture._rx_fps_locked(time.monotonic_ns())
        except Exception:                                   # noqa: BLE001
            return None

    @staticmethod
    def _rate(times):
        if len(times) < 2 or time.monotonic() - times[-1] > 1.5:
            return 0.0
        return round((len(times) - 1) / max(times[-1] - times[0], 1e-3), 1)

    # -- mat frames (the mat reader's thread: quick)
    def _on_frame(self, frame, mono_ns):
        if not self._active:
            return
        if frame.get('units') != 'mV':
            self.units_note = 'the mat sends raw ADC counts (F lines); the model needs millivolts (M lines)'
            return
        t = time.time() - (time.monotonic_ns() - mono_ns) / 1e9
        board = frame.get('board')
        vals = np.asarray(frame['values'], dtype='<u2')
        with self.lock:
            self._key += 1
            self._queue.append((self._key, t, board[0] if board else None, frame))
            self._ring.append((self._key, t, frame))
            h = [self._key, t, vals, None, frame['rows'], frame['cols'], frame.get('saturation_mv')]
            self._hist.append(h)
            self._hist_key[self._key] = h
            while self._hist and self._hist[0][1] < t - HISTORY_S:
                self._hist_key.pop(self._hist.popleft()[0], None)
        self._wake.set()

    # -- the loop
    def _loop(self):
        while not self._stop.is_set():
            self._wake.wait(self.tick_s)
            self._wake.clear()
            try:
                self._tick()
            except Exception:                               # noqa: BLE001
                log.exception('live inference tick failed')
                time.sleep(0.5)

    def _tick(self):
        now = time.monotonic()
        self._active = now - self.last_poll < POLL_ACTIVE_S
        if not self._active:
            if self.worker is not None:
                self._stop_worker()
            self.state, self.detail = 'idle', 'waiting for the Live page'
            self._queue.clear()
            return
        if now >= self._next_reg:
            self._next_reg = now + REG_REFRESH_S
            self._refresh_registration()
        if self.reg is None:
            self.state, self.detail = 'unavailable', ('no mat registration: no take has a mat.json yet '
                                                      '(ml: python -m mat2pose.matfit --write) and there is no '
                                                      'calibration/mat.json')
            self._queue.clear()
            return
        if not self._ensure_worker(now):
            self._queue.clear()
            return
        w = self.worker
        try:
            if self._mat_sent != self.reg_key:
                r = self.reg
                w.send({'op': 'mat', 'corners': r['corners_tag_m'], 'rows': r['rows'], 'cols': r['cols'],
                        'tag_id': r['tag_id'], 'up': r.get('up_tag')})
                self._mat_sent = self.reg_key
            while self._queue:
                key, t, seq, f = self._queue.popleft()
                data = np.asarray(f['values'], dtype='<u2').tobytes()
                w.send({'op': 'frame', 'key': key, 't': round(t, 4), 'seq': seq,
                        'sat': f.get('saturation_mv') or 3165, 'rows': f['rows'], 'cols': f['cols']}, data)
            if now - self.cam_poll < CAMERA_POLL_S and now >= self._next_cam:
                self._next_cam = now + CAMERA_EVERY_S
                self._feed_camera(w)
            elif now - self.cam_poll >= CAMERA_POLL_S:
                self.cam = None
            self._cut_clips(w)
        except (OSError, ValueError) as e:                   # the worker went away: _ensure_worker restarts it
            self.worker_error = f'worker pipe: {e}'
            return
        if self.mat_ok is False:
            self.state, self.detail = 'unavailable', self.mat_note or 'the mat registration does not fit the model'
        elif self.capture.latest_mono is None or time.monotonic_ns() - self.capture.latest_mono > 3e9:
            self.state, self.detail = 'waiting', 'no mat frames: is the mat connected?'
        elif self.model_info and time.time() - self.pred_wall > 3.0 and self._frames_since(3.0):
            self.state, self.detail = 'stalled', f"mat frames arrive but the model gives nothing back"\
                + (f': {self.worker_error}' if self.worker_error else '')
        else:
            self.state, self.detail = 'running', ''

    def _frames_since(self, seconds):
        ring = self._ring
        return bool(ring) and ring[-1][1] > time.time() - 1.0 and len(ring) >= 2 and ring[0][1] < time.time() - seconds

    def _refresh_registration(self):
        reg, take = find_registration(self.sessions_dir, self.calibration_dir)
        key = None if reg is None else (reg['path'], json.dumps(reg['corners_tag_m']))
        if key == self.reg_key:
            return
        with self.lock:
            self.reg, self.reg_take, self.reg_key = reg, take, key
            self.mat_ok, self.mat_note, self._mat_sent = None, None, None
            self.scene = None if reg is None else {
                'cameras': [], 'tags': [], 'viewFrom': view_from(take, reg) if take is not None else None,
                'mat': {'corners': reg['corners_tag_m'], 'rows': reg['rows'], 'cols': reg['cols'],
                        'source': reg.get('source'), 'up': reg.get('up_tag')}}
        if reg is not None:
            log.info('live page: mat registration from %s', take.name if take else 'calibration/mat.json')

    def _ensure_worker(self, now):
        w = self.worker
        if w is not None and w.alive:
            if not w.ready:
                self.state, self.detail = 'starting', 'loading the model'
                return False
            return True
        if w is not None:                                   # it died
            self.worker_error = self.worker_error or (w.tail[-1] if w.tail else f'exit {w.proc.returncode}')
            log.warning('live inference worker stopped: %s', self.worker_error)
            self._stop_worker()
            self._next_start = now + RESTART_BACKOFF_S[min(self._restarts, len(RESTART_BACKOFF_S) - 1)]
            self._restarts += 1
        if now < self._next_start:
            self.state, self.detail = 'unavailable', f'model worker stopped: {self.worker_error}; retrying'
            return False
        path = self.model_path()
        if self.worker_factory is None:
            if not self.python.exists():
                self.state, self.detail = 'unavailable', f'{self.python} is missing: run ml/setup.sh'
                return False
            if path is None or not Path(path).is_file():
                self.state, self.detail = 'unavailable', 'no trained model: ml/runs/<run>/model.pt (python -m mat2pose.train)'
                return False
            import live
            w = live.WorkerClient([self.python, '-B', '-m', 'mat2pose.stream', '--model', Path(path).resolve()],
                                  self.ml_dir, self._on_message)
        else:
            w = self.worker_factory(self._on_message)
        self.worker, self.worker_error, self.model_info = w, None, None
        with self.lock:
            self.pred = None
        try:
            w.start()
        except OSError as e:
            self.state, self.detail = 'unavailable', f'cannot start the model worker: {e}'
            self.worker = None
            self._next_start = now + 30
            return False
        self.state, self.detail = 'starting', 'loading the model'
        return False

    def _feed_camera(self, w):
        lm = next((x for x in getattr(self.orch, 'extensions', []) if getattr(x, 'name', None) == 'live'), None)
        if lm is None:
            self.cam, self.cam_note = None, 'live 3D is not running (no cameras, or --no-live)'
            return
        if not lm.enabled:
            self.cam, self.cam_note = None, 'live 3D is switched off on the Capture page'
            return
        lm.last_poll = time.monotonic()                     # keeps its pose model going while this page wants it
        v = lm.view()
        pose, scene = v.get('pose3d'), v.get('scene')
        tag = next((t for t in (scene or {}).get('tags') or [] if str(t.get('id')) == str(self.reg['tag_id'])), None)
        if pose is None or pose.get('age_ms', 1e9) > 1500:
            self.cam, self.cam_note = None, (v.get('detail') or 'nobody seen by the cameras')
            return
        if tag is None:
            self.cam, self.cam_note = None, (f"the cameras' calibration has no tag {self.reg['tag_id']}"
                                             if scene else 'the cameras have no calibration yet')
            return
        R, c = np.asarray(tag['R'], float), np.asarray(tag['centre'], float)
        pts = [None if p is None else np.round(R.T @ (np.asarray(p, float) - c), 4).tolist() for p in pose['points']]
        with self.lock:
            self.cam = {'points': pts, 'conf': pose.get('conf'), 'src': pose.get('src'), 'age_ms': pose.get('age_ms')}
            self.cam_note = None
            ct = time.time() - pose.get('age_ms', 0) / 1000
            if not self._cam_hist or ct > self._cam_hist[-1][0]:
                self._cam_hist.append((ct, pts))
            while self._cam_hist and self._cam_hist[0][0] < ct - HISTORY_S:
                self._cam_hist.popleft()
        if pose.get('t_ms') != self._cam_sent and self.model_info:
            self._cam_sent = pose.get('t_ms')
            idx = {n: i for i, n in enumerate(self.landmarks)}
            body = [pts[idx[j]] if j in idx else None for j in self.model_info.get('joints') or []]
            w.send({'op': 'camera', 't': round(time.time() - pose.get('age_ms', 0) / 1000, 4), 'xyz': body})

    # -- worker replies (its reader thread)
    def _on_message(self, msg):
        op = msg.get('op')
        if op == 'ready':
            self.model_info = msg.get('model') or {}
            self._restarts = 0
            log.info('live page model: %s', self.model_info.get('run'))
        elif op == 'mat':
            self.mat_ok, self.mat_note = bool(msg.get('ok')), msg.get('message')
            if msg.get('ok') and self.scene is not None:
                with self.lock:
                    self.scene = dict(self.scene, up=msg.get('up'), mat=dict(self.scene['mat'], up=msg.get('up')))
        elif op == 'pred':
            self._on_pred(msg)
        elif op == 'event':
            (self._on_event_update if msg.get('update') else self._on_event)(dict(msg.get('event') or {}))
        elif op == 'trace':
            with self.lock:
                clip = self._clips.get(msg.get('id'))
                if clip is not None:
                    clip['trace'] = {k: msg.get(k) for k in ('t', 'trunk_deg', 'hip_cm', 'load', 'hands', 'forearms')}
        elif op == 'error':
            self.worker_error = msg.get('message')
            log.warning('live inference: %s', self.worker_error)

    def _on_pred(self, msg):
        now = time.time()
        with self.lock:
            self.pred, self.pred_wall = msg, now
            h = self._hist_key.get(msg.get('key'))
            if h is not None:
                h[3] = {k: msg.get(k) for k in ('xyz', 'posture', 'contact', 'load', 'signals')}
            self._pred_times.append(time.monotonic())
            t, name = float(msg['t']), msg.get('posture') or 'unknown'
            seg = self.timeline[-1] if self.timeline else None
            if seg is not None and seg[2] == name and t - seg[1] <= SEGMENT_JOIN_S:
                seg[1] = t
            else:
                if seg is not None and 0 <= t - seg[1] <= SEGMENT_JOIN_S:
                    seg[1] = t                              # no gap between consecutive postures
                self.timeline.append([t, t, name])
            while self.timeline and self.timeline[0][1] < now - TIMELINE_S:
                self.timeline.popleft()

    # -- movement events and their replays
    def _on_event(self, e):
        """A new event from the worker: numbered, and its replay window set to be cut from the history once the
        frames after it have arrived (_cut_clips)."""
        if not isinstance(e.get('t'), (int, float)):
            return
        if self._same_event(e) is not None:                 # sent again (a worker restarted, say): not a new one
            self._on_event_update(e)
            return
        a, b = replay_window(e)
        take = self._take_at(float(e['t']))
        with self.lock:
            self._event_id += 1
            e['id'] = self._event_id
            if take:
                e['take'] = take
            if len(self.events) == self.events.maxlen:
                self._clips.pop(self.events[0].get('id'), None)
            self.events.append(e)
            self._clips[e['id']] = {'a': a, 'b': b, 'frames': None, 'trace': None}

    def _on_event_update(self, e):
        """An event sent before, measured again with the frames after it: its fields replaced (its number and take
        kept), and its replay window widened if it now needs more."""
        if not isinstance(e.get('t'), (int, float)):
            return
        with self.lock:
            old = self._same_event(e)
            if old is None:
                return
            keep = {k: old[k] for k in ('id', 'take') if k in old}
            old.clear()
            old.update(e, **keep)
            c = self._clips.get(old.get('id'))
            if c is not None:
                a, b = replay_window(old)
                if a < c['a'] or b > c['b']:
                    c.update(a=min(a, c['a']), b=max(b, c['b']), frames=None, trace=None)

    def _same_event(self, e):
        """The kept event e is another report of (the same type, within 2 s), else None."""
        with self.lock:
            near = [x for x in self.events if x.get('type') == e.get('type') and isinstance(x.get('t'), (int, float))
                    and abs(x['t'] - e['t']) < 2.0]
            return min(near, key=lambda x: abs(x['t'] - e['t'])) if near else None

    def _take_at(self, t):
        """{id, t_s (seconds into it)} of the take recording at unix time t, else None."""
        cap = self.capture
        try:
            with cap.lock:
                man = getattr(cap, '_manifest', None) if getattr(cap, '_take', None) is not None else None
                if not man:
                    return None
                t0 = man['clock']['anchor_unix_ns'] / 1e9
                return {'id': man['take_id'], 't_s': round(t - t0, 2)} if t >= t0 else None
        except (AttributeError, KeyError, TypeError):
            return None

    def _frames_between(self, a, b):
        return [h for h in self._hist if a <= h[1] <= b]

    def _cut_clips(self, w):
        """Cut the replays whose window has passed out of the history, and ask the worker for their signals."""
        with self.lock:
            newest = self._hist[-1][1] if self._hist else -1e18
            due = [(i, c) for i, c in self._clips.items() if c['frames'] is None and (newest >= c['b'] or time.time() > c['b'] + 3)]
            for i, c in due:
                c['frames'] = self._frames_between(c['a'], c['b'])
        for i, c in due:
            if c['frames']:
                w.send({'op': 'trace', 'id': i, 't0': round(c['a'], 4), 't1': round(c['b'], 4)})

    def _replay_state(self, eid):
        c = self._clips.get(eid)
        if c is None:
            return None
        return 'recording' if c['frames'] is None else ('ready' if c['frames'] else None)

    def replay(self, eid):
        """(HTTP status, reply): one event's replay. Mat frames as base64 of n x rows x cols uint16 (little-endian,
        mV), the model's skeleton per frame as 33 landmarks (null off the mat), its posture and signals, the camera
        skeleton when the page had it on, and the worker's trace (posture signals smoothed as for the events; null
        until it answers). complete is false while the frames after the event are still arriving."""
        with self.lock:
            e = next((x for x in self.events if x.get('id') == eid), None)
            c = self._clips.get(eid)
            if e is None or c is None:
                return 404, {'ok': False, 'message': f'That movement is no longer kept (the latest {EVENTS_MAX} are)'}
            complete = c['frames'] is not None
            frames = c['frames'] if complete else self._frames_between(c['a'], c['b'])
            cams = [x for x in self._cam_hist if c['a'] - 1 <= x[0] <= c['b'] + 1]
            trace, scene, ev = c['trace'], self.scene, self._event_view(e)
        if frames:
            size = (frames[0][4], frames[0][5])
            frames = [h for h in frames if (h[4], h[5]) == size and len(h[2]) == size[0] * size[1]]
        reply = {'ok': True, 'event': ev, 'complete': complete, 't0': round(c['a'], 3),
                 't1': round(c['b'], 3), 'scene': scene, 'n': len(frames), 'trace': trace}
        if not frames:
            reply['message'] = ('No mat frames were kept for this movement' if complete
                                else 'The replay starts recording when the movement is found')
            return 200, reply
        preds = [h[3] or {} for h in frames]
        ct = np.array([x[0] for x in cams]) if cams else None

        def cam_at(t):
            if ct is None:
                return None
            k = int(np.argmin(np.abs(ct - t)))
            return cams[k][1] if abs(ct[k] - t) <= CAMERA_MATCH_S else None
        reply.update({
            'rows': frames[0][4], 'cols': frames[0][5], 'saturation_mv': frames[0][6],
            't': [round(h[1], 3) for h in frames],
            'mat_b64': base64.b64encode(np.stack([h[2] for h in frames]).astype('<u2').tobytes()).decode('ascii'),
            'points': [self._as_landmarks(p.get('xyz')) for p in preds],
            'posture': [p.get('posture') for p in preds],
            'contact': [p.get('contact') for p in preds],
            'load': [p.get('load') for p in preds],
            'trunk_deg': [(p.get('signals') or {}).get('trunk_deg') for p in preds],
            'hip_cm': [None if (p.get('signals') or {}).get('hip_m') is None else round(p['signals']['hip_m'] * 100, 1)
                       for p in preds],
            'camera': [cam_at(h[1]) for h in frames] if cams else None,
        })
        return 200, reply

    def _event_view(self, e):
        return dict(e, replay=self._replay_state(e.get('id')))
