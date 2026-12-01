"""After the clips are in: 2D pose per camera, camera calibration from the AprilTags, 3D skeleton.

The work runs in pose_worker.py, in its own environment (.venv-pose: mediapipe, OpenCV), one take at a time,
niced, and frozen (SIGSTOP) while a take records, so recording and the previews stay smooth; it continues
(SIGCONT) after Stop all. This module queues a take once its copies are finished (newest take first), catches
up earlier takes, re-runs a take on request, and writes the worker's summary into take.json's `pose` section.
It also gives the dashboard one list of stages per take: copy camA / camB (from transfers.py), then 2D pose
camA / camB, calibration and 3D (from here).
"""
from __future__ import annotations

from collections import deque
import json
import logging
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time

from transfers import iso, read_manifest, update_manifest

log = logging.getLogger('mde.processing')

SLOTS = ('camA', 'camB')
POSE_STAGES = ('pose2d_camA', 'pose2d_camB', 'calibration', 'triangulation')
LABELS = {'copy_camA': 'Copy A', 'copy_camB': 'Copy B', 'pose2d_camA': '2D pose A', 'pose2d_camB': '2D pose B',
          'calibration': 'Calibration', 'triangulation': '3D skeleton'}
COPY_FINAL = ('done', 'present', 'no_clip', 'failed')
TAKE_ID_RE = re.compile(r'[A-Za-z0-9_.-]{1,80}')


def _take_time(m):
    try:
        return m['clock']['anchor_unix_ns'] / 1e9
    except (KeyError, TypeError):
        return 0.0


class PoseJob:
    def __init__(self, take_id, folder, take_time, reason):
        self.take_id, self.folder, self.take_time, self.reason = take_id, Path(folder), take_time, reason
        self.status, self.detail, self.error = 'queued', '', None
        self.stages = {}            # name -> {'status', 'pct', 'fps', 'eta_s', 'detail', 'error'}
        self.proc = None
        self.thread = None
        self.stopped = False        # SIGSTOP'ed while a take records
        self.paused = threading.Event()
        self.cancel = threading.Event()
        self.created = time.monotonic()
        self.started = None
        self.interrupted = 0        # times its worker was stopped from outside (and the run started again)

    def view(self):
        return {'take_id': self.take_id, 'status': self.status, 'detail': self.detail, 'error': self.error,
                'stages': {k: dict(v) for k, v in self.stages.items()}}


# ---- runners: the real worker process, or a simulation for --demo and tests --------------

class WorkerRunner:
    """Runs pose_worker.py for one take and feeds its JSON-lines events to on_event. The worker reads the pose
    settings (calibration/pose_settings.json) itself; `model` (from --pose-model) overrides their model."""

    def __init__(self, python, script, model=None, overlay=False):
        self.python, self.script, self.model, self.overlay = str(python), Path(script), model, overlay

    def _model(self):
        if self.model:
            return self.model
        import pose_settings
        return pose_settings.load(self.script.parent / 'calibration')['offline_model']

    @property
    def error(self):
        if not Path(self.python).exists():
            return f'3D pose is not set up ({self.python} is missing): run setup.sh'
        if not self.script.exists():
            return f'{self.script.name} is missing'
        model = self.script.parent / 'models' / f'pose_landmarker_{self._model()}.task'
        if not model.exists():
            return f'the pose model {model.name} is missing: run setup.sh'
        return None

    def __call__(self, job, on_event):
        cmd = [self.python, '-B', str(self.script), '--take', str(job.folder)]
        if self.model:
            cmd += ['--model', self.model]
        if self.overlay:
            cmd.append('--overlay')
        tail = deque(maxlen=40)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                text=True, bufsize=1, cwd=str(self.script.parent), start_new_session=True)
        job.proc = proc

        def errors():
            for line in proc.stderr:
                if line.strip():
                    tail.append(line.rstrip()[:300])
        t = threading.Thread(target=errors, name='pose-worker-err', daemon=True)
        t.start()
        got_result = False
        try:
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get('event') == 'result':
                    got_result = True
                on_event(ev)
            proc.wait()
        finally:
            t.join(timeout=2)
            for pipe in (proc.stdout, proc.stderr):
                try:
                    pipe.close()
                except (OSError, ValueError):
                    pass
            job.proc = None
        if not got_result:
            sig = -proc.returncode if (proc.returncode or 0) < 0 else None
            on_event({'event': 'result', 'ok': False, 'pose': None, 'warnings': [], 'signal': sig,
                      'error': f'the pose worker stopped (exit {proc.returncode})'
                               + (f': {tail[-1]}' if tail else '')})
            if tail:
                log.warning('pose worker for %s:\n  %s', job.take_id, '\n  '.join(tail))


def simulated_runner(seconds_per_stage=1.5):
    """--demo: walk through the stages with progress, write no files, and say so in the result."""
    def run(job, on_event):
        m = read_manifest(job.folder)
        slots = [s for s in SLOTS if ((m.get('cameras') or {}).get(s) or {}).get('enabled')
                 and (job.folder / m['cameras'][s].get('file', '')).exists()]
        stages = [f'pose2d_{s}' for s in slots] + ['calibration', 'triangulation']
        on_event({'event': 'start', 'take_id': job.take_id, 'slots': slots, 'stages': stages})
        for st in stages:
            skip = st in ('calibration', 'triangulation') and len(slots) < 2
            steps = 10
            for i in range(steps + 1):
                while job.paused.is_set() and not job.cancel.is_set():
                    time.sleep(0.05)
                if job.cancel.is_set() or skip:
                    break
                on_event({'event': 'progress', 'stage': st, 'pct': 100.0 * i / steps, 'fps': 140.0,
                          'eta_s': seconds_per_stage * (steps - i) / steps})
                time.sleep(seconds_per_stage / steps)
            on_event({'event': 'stage_done', 'stage': st, 'ok': not skip, 'skipped': skip,
                      'detail': 'needs both cameras' if skip else 'simulated', 'error': None, 'stats': {}})
        on_event({'event': 'result', 'ok': True, 'warnings': ['simulated (--demo): no pose files were written'],
                  'pose': {'status': 'done', 'simulated': True, 'files': [], 'stages': {}}, 'error': None})
    run.error = None
    return run


# ---- the queue ------------------------------------------------------------------------------

POSE_JOBS = 2      # takes processed at once (each runs its two cameras at once): ~2.9x one camera at a time on
                   # an M5 Pro (4 MediaPipe streams 161 fps vs 1 stream 56); a third take adds only ~20%


class PoseManager:
    """Up to `max_parallel` pose jobs at a time, newest takes first; frozen while a take records."""

    def __init__(self, capture, transfers=None, runner=None, *, auto=True, demo=False, catchup_days=7,
                 tick_s=0.25, max_parallel=POSE_JOBS):
        self.capture, self.transfers, self.runner = capture, transfers, runner
        self.max_parallel = max(1, int(max_parallel))
        self.output = Path(capture.output)
        self.auto, self.demo, self.catchup_days, self.tick_s = auto, demo, catchup_days, tick_s
        self.lock = threading.RLock()
        self.jobs = {}
        self._stop = threading.Event()
        self._thread = None
        if transfers is not None:
            transfers.on_final = self.notify_copied

    @property
    def error(self):
        return getattr(self.runner, 'error', None) if self.runner is not None else '3D pose is off'

    @property
    def available(self):
        return self.error is None

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name='pose', daemon=True)
        self._thread.start()
        if self.auto:
            threading.Thread(target=self._startup, name='pose-catchup', daemon=True).start()

    def _startup(self):
        if not self._stop.wait(5.0):
            self.scan(self.catchup_days)

    def close(self):
        self._stop.set()
        with self.lock:
            jobs = [j for j in self.jobs.values() if j.thread is not None]
        for j in jobs:
            j.cancel.set()
            j.paused.clear()
            self._signal(j, signal.SIGCONT)
            self._signal(j, signal.SIGTERM)
        for j in jobs:
            if j.thread is not None:
                j.thread.join(timeout=5)
            if j.proc is not None and j.proc.poll() is None:
                self._signal(j, signal.SIGKILL)
        if self._thread is not None:
            self._thread.join(timeout=2)

    # -- which takes
    def _manifest(self, take_id):
        try:
            return read_manifest(self.output / take_id)
        except (OSError, ValueError):
            return None

    def ready(self, m, folder):
        """Copies are finished for every recorded slot and at least one clip is in the folder."""
        cams = (m or {}).get('cameras') or {}
        if cams.get('control') != 'session_server.py' or m.get('stopped_at') is None:
            return False
        clips = 0
        for slot in SLOTS:
            c = cams.get(slot) or {}
            if not c.get('enabled') or c.get('status') in ('disabled', 'not_recorded') or not c.get('device'):
                continue
            if bool((c.get('device') or {}).get('simulated')) != self.demo:
                return False
            present = (folder / c.get('file', '')).exists()
            t = (c.get('transfer') or {}).get('status')
            if not present and t not in COPY_FINAL:
                return False                       # still to be copied
            if self.transfers is not None:
                j = self.transfers.jobs.get((m['take_id'], slot))
                if j is not None and j.status not in COPY_FINAL:
                    return False
            clips += present
        return clips > 0

    def notify_copied(self, take_id):
        m = self._manifest(take_id)
        if m is None or not self.ready(m, self.output / take_id):
            return
        pose = m.get('pose') or {}
        if not pose.get('status'):
            self._queue(take_id, m, 'after_copy')
        elif pose.get('status') in ('partial', 'failed') and self._new_clips(m, pose, self.output / take_id):
            # processed before a clip arrived (e.g. one that ended late and was copied later): run again with it
            self._queue(take_id, m, 'clip_arrived', force=True)

    @staticmethod
    def _new_clips(m, pose, folder):
        """Recorded slots whose clip is in the folder now but had no 2D pass in the last run."""
        done = set(pose.get('files') or [])
        out = []
        for slot in SLOTS:
            c = (m.get('cameras') or {}).get(slot) or {}
            if c.get('enabled') and c.get('file') and (folder / c['file']).exists() and f'pose2d_{slot}.csv' not in done:
                out.append(slot)
        return out

    def _queue(self, take_id, m, reason, force=False):
        with self.lock:
            j = self.jobs.get(take_id)
            if j is not None and (j.thread is not None or j.status == 'queued'):
                return False
            if j is not None and not force and j.status in ('done', 'failed'):
                return False
            self.jobs[take_id] = PoseJob(take_id, self.output / take_id, _take_time(m), reason)
        return True

    def reprocess(self, take_id):
        if not TAKE_ID_RE.fullmatch(take_id or '') or take_id in ('.', '..'):
            return False, 'invalid take id'
        if not self.available:
            return False, self.error
        m = self._manifest(take_id)
        if m is None:
            return False, f'no take {take_id}'
        if not self.ready(m, self.output / take_id):
            return False, 'the clips of this take are not all copied yet'
        if self.capture.active and self.capture.folder == self.output / take_id:
            return False, 'this take is still recording'
        with self.lock:
            j = self.jobs.get(take_id)
            if j is not None and j.thread is not None:
                return False, 'already running'
        self._queue(take_id, m, 'reprocess', force=True)
        return True, f'{take_id} queued for 2D pose, calibration and 3D' + (
            ' (after the take that is recording)' if self.capture.active else '')

    def reprocess_all(self):
        """Queue every processed (or failed) take again, e.g. after the pose settings changed. Takes that never
        had their clips copied are left alone. Returns how many were queued."""
        if not self.available:
            return 0
        n = 0
        try:
            folders = sorted(p for p in self.output.iterdir() if (p / 'take.json').is_file())
        except OSError:
            return 0
        for folder in folders:
            if self.capture.active and self.capture.folder == folder:
                continue
            m = self._manifest(folder.name)
            if m is None or not self.ready(m, folder):
                continue
            with self.lock:
                j = self.jobs.get(m.get('take_id') or folder.name)
                if j is not None and j.thread is not None:
                    continue
            if self._queue(m.get('take_id') or folder.name, m, 'reprocess', force=True):
                n += 1
        if n:
            log.info('3D pose: %d take(s) queued to reprocess with the current settings', n)
        return n

    def scan(self, days=None):
        """Catch up: queue recorder-controlled takes whose clips are in and which have no pose yet."""
        if not self.available:
            return 0
        cutoff = time.time() - days * 86400 if days else None
        n = 0
        try:
            folders = sorted(p for p in self.output.iterdir() if (p / 'take.json').is_file())
        except OSError:
            return 0
        for folder in folders:
            m = self._manifest(folder.name)
            if m is None or (cutoff and _take_time(m) < cutoff) or (m.get('pose') or {}).get('status'):
                continue
            if self.ready(m, folder) and self._queue(m.get('take_id') or folder.name, m, 'catch_up'):
                n += 1
        if n:
            log.info('3D pose: %d earlier take(s) queued', n)
        return n

    # -- the scheduler
    def _signal(self, job, sig):
        proc = job.proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                pass

    def _loop(self):
        while not self._stop.wait(self.tick_s):
            try:
                self._tick()
            except Exception:
                log.exception('pose scheduler')

    def _tick(self):
        recording = self.capture.active
        with self.lock:
            running = [j for j in self.jobs.values() if j.thread is not None]
            for j in running:
                if recording and not j.stopped:
                    j.stopped = True
                    j.paused.set()
                    self._signal(j, signal.SIGSTOP)          # frozen: no CPU while a take records
                    j.status, j.detail = 'paused', 'paused while a take records'
                elif not recording and j.stopped:
                    j.stopped = False
                    j.paused.clear()
                    self._signal(j, signal.SIGCONT)
                    j.status, j.detail = 'running', ''
            if recording or not self.available or len(running) >= self.max_parallel:
                return
            queued = sorted((j for j in self.jobs.values() if j.status == 'queued'),
                            key=lambda j: (j.take_time, -j.created), reverse=True)        # newest take first
            for job in queued[:self.max_parallel - len(running)]:
                job.status, job.started = 'running', time.time()
                job.thread = threading.Thread(target=self._run, args=(job,), name='pose-job', daemon=True)
                job.thread.start()

    def _run(self, job):
        results, outcome = {}, {}

        def on_event(ev):
            kind = ev.get('event')
            if kind == 'start':
                job.stages = {s: {'status': 'queued'} for s in ev.get('stages') or POSE_STAGES}
            elif kind == 'progress':
                st = job.stages.setdefault(ev.get('stage'), {})
                st.update(status='paused' if job.stopped else 'running', pct=ev.get('pct'), fps=ev.get('fps'),
                          eta_s=ev.get('eta_s'), detail=ev.get('detail') or '')
            elif kind == 'stage_done':
                status = 'skipped' if ev.get('skipped') else 'done' if ev.get('ok') else 'failed'
                job.stages[ev.get('stage')] = {'status': status, 'pct': 100.0 if status == 'done' else None,
                                               'detail': ev.get('detail') or '', 'error': ev.get('error')}
                results[ev.get('stage')] = {'status': status, 'detail': ev.get('detail') or '',
                                            'error': ev.get('error')}
            elif kind == 'result':
                outcome.update(ev)

        log.info('3D pose: %s started (%s)', job.take_id, job.reason)
        try:
            self.runner(job, on_event)
        except Exception as e:
            log.exception('3D pose %s', job.take_id)
            outcome.update(ok=False, pose=None, error=f'{type(e).__name__}: {e}'[:300])
        # A worker stopped by a signal we didn't send: usually the recorder itself is being stopped (stopping its
        # process tree signals the worker too, before close() runs). That is not a failed run.
        outside = outcome.get('signal') in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP) and not job.cancel.is_set()
        if outside:
            self._stop.wait(3.0)
        if job.cancel.is_set() or self._stop.is_set():   # shutting down: leave take.json as it was; the next start catches up
            job.status = 'queued'
            job.thread = None
            return
        if outside and job.interrupted < 1:              # only the worker was stopped: run it again, once
            job.interrupted += 1
            log.info('3D pose: %s: the pose worker was stopped from outside (signal %s); running it again',
                     job.take_id, outcome.get('signal'))
            job.status, job.detail = 'queued', ''
            job.thread = None
            return
        pose = dict(outcome.get('pose') or {})
        pose.setdefault('status', 'done' if outcome.get('ok') else 'failed')
        pose['stage_results'] = results
        if outcome.get('error'):
            pose['error'] = outcome['error']
        if outcome.get('warnings'):
            pose['warnings'] = sorted(set((pose.get('warnings') or []) + list(outcome['warnings'])))
        pose.setdefault('finished_at', iso(time.time()))
        pose['reason'] = job.reason
        def write(m):
            before = (m.get('pose') or {})
            if quality(before) is not None:     # keep the last run's coverage, for a before/after readout
                pose['previous'] = previous_record(before)
            elif isinstance(before.get('previous'), dict):
                pose['previous'] = before['previous']
            m['pose'] = pose
        try:
            update_manifest(job.folder, write)
        except (OSError, ValueError) as e:
            log.warning('3D pose: cannot write %s/take.json: %s', job.take_id, e)
        ok = pose['status'] in ('done', 'partial')
        job.status = 'done' if ok else 'failed'
        job.error = None if ok else (outcome.get('error') or 'failed')
        job.detail = '' if ok else job.error
        log.info('3D pose: %s %s%s', job.take_id, pose['status'], f" ({job.error})" if job.error else '')
        job.thread = None

    # -- views
    def summary_counts(self):
        """In-memory only (cheap enough for /api/latest at 10 Hz)."""
        with self.lock:
            return [j.view() for j in self.jobs.values()]


# ---- 3D quality per take: coverage per body part, bone-length steadiness ------------------------------------

BODY_PARTS = ('head', 'torso', 'left_arm', 'right_arm', 'left_leg', 'right_leg')


def quality(pose):
    """From a take.json `pose` section: per body part, % of the frames with a person that have a 3D point (total,
    and from both cameras), and the median over bones of the bone length's coefficient of variation. None when
    the take has no coverage figures (not processed, or by a worker before coverage was recorded)."""
    tri = ((pose or {}).get('stages') or {}).get('triangulation') or {}
    groups = (tri.get('coverage_3d_pct') or {}).get('groups') if isinstance(tri, dict) else None
    if not isinstance(groups, dict):
        return None
    cov = {}
    for g in BODY_PARTS:
        v = groups.get(g)
        if isinstance(v, dict) and isinstance(v.get('total'), (int, float)):
            cov[g] = {'total': v['total'], 'two_view': v.get('two_view')}
    if not cov:
        return None
    cvs = sorted(v['cv'] for v in (tri.get('bone_jitter') or {}).values()
                 if isinstance(v, dict) and isinstance(v.get('cv'), (int, float)))
    cv = None
    if cvs:
        k = len(cvs) // 2
        cv = round(cvs[k] if len(cvs) % 2 else (cvs[k - 1] + cvs[k]) / 2, 3)
    return {'coverage': cov, 'bone_cv': cv}


def previous_record(pose):
    """What take.json keeps of the run before a Reprocess (pose.previous)."""
    q = quality(pose) or {}
    return {'finished_at': pose.get('finished_at'), 'model': pose.get('model'), 'settings': pose.get('settings'),
            'coverage': q.get('coverage'), 'bone_cv': q.get('bone_cv')}


def pose_readout(pose, current_settings=None):
    """For the dashboard's take list: quality(), the same for the previous run if kept, and which offline settings
    differ from the current ones (None when unknown)."""
    q = quality(pose)
    if q is None:
        return None
    prev = (pose or {}).get('previous')
    out = dict(q, model=(pose.get('model') or '').replace('pose_landmarker_', '') or None,
               previous={'coverage': prev.get('coverage'), 'bone_cv': prev.get('bone_cv'),
                         'finished_at': prev.get('finished_at')}
               if isinstance(prev, dict) and prev.get('coverage') else None,
               settings_changed=None)
    if current_settings is not None and isinstance(pose.get('settings'), dict):
        import pose_settings
        out['settings_changed'] = [{'key': k, 'used': a, 'now': b}
                                   for k, a, b in pose_settings.offline_differences(pose['settings'],
                                                                                    current_settings)]
    return out


# ---- one stage list per take, for the dashboard ----------------------------------------------

def _copy_stage(slot, c, job, cameras):
    st = {'id': f'copy_{slot}', 'label': LABELS[f'copy_{slot}'], 'kind': 'copy', 'slot': slot, 'status': 'pending',
          'pct': None, 'rate': None, 'eta_s': None, 'detail': '', 'action': None, 'camera_key': None}
    dev = c.get('device') or {}
    if cameras is not None:
        h = cameras.find(dev.get('key'), dev.get('name'))
        st['camera_key'] = h.key if h is not None else None
    t = c.get('transfer') or {}
    if job is not None and job['status'] not in ('done', 'present'):
        s = job['status']
        st['detail'] = job.get('detail') or ''
        if s == 'copying':
            st.update(status='running', pct=job.get('pct'), eta_s=job.get('eta_s'),
                      rate=f"{job['mb_per_s']:.1f} MB/s" if job.get('mb_per_s') else None,
                      detail=f"clip {job['clip_index']} of {job['clip_count']}" if job.get('clip_count', 0) > 1 else '')
        elif s in ('queued', 'looking'):
            st.update(status='queued', detail='looking for the clip' if s == 'looking' else 'waiting its turn')
        elif s == 'paused':
            st.update(status='paused', detail='paused while a take records')
        elif s == 'waiting':
            st.update(status='waiting', detail=job.get('detail') or 'retrying')
        elif s == 'waiting_for_phone':
            st.update(status='needs_user', detail="phone not reachable: on the same Wi-Fi? awake? "
                                                  + (f"(next try in {job['retry_in_s']} s)" if job.get('retry_in_s')
                                                     else ''))
        elif s == 'needs_pairing':
            st.update(status='needs_user', action='find_pairing',
                      detail="Wi-Fi pairing not found: plug the phone in once, tap Trust, tick 'Show this iPhone "
                             "when on Wi-Fi' in Finder")
        elif s == 'unavailable':
            st.update(status='needs_user', detail=job.get('detail') or 'Wi-Fi transfer is not set up')
        elif s == 'no_clip':
            st.update(status='needs_user', action='retry', detail=job.get('detail') or 'no matching clip on the phone')
        elif s == 'failed':
            st.update(status='failed', action='retry', detail=job.get('detail') or job.get('error') or 'failed')
        return st
    s = t.get('status')
    clips = t.get('clips') or []
    size = sum(e.get('size_bytes') or 0 for e in clips)
    rate = next((e.get('mb_per_s') for e in clips if e.get('mb_per_s')), None)
    if s in ('done', 'present') or (job is not None and job['status'] in ('done', 'present')):
        st.update(status='done', pct=100.0, detail=(f'{size / 1e6:.0f} MB' if size else '')
                  + (f' at {rate:.1f} MB/s' if rate else '') + (' (was already there)' if s == 'present' else ''))
    elif s == 'no_clip':
        st.update(status='needs_user', action='retry', detail=t.get('error') or 'no matching clip on the phone')
    elif s == 'failed':
        st.update(status='failed', action='retry', detail=t.get('error') or 'failed')
    elif s in ('queued', 'copying'):
        st.update(status='queued', detail='will continue')
    else:
        st.update(status='pending', detail='not copied yet')
    return st


def take_stages(m, folder, transfers=None, poses=None, cameras=None):
    """Every stage of one take, in order: copies, then 2D pose per camera, calibration, 3D."""
    take_id = m.get('take_id') or Path(folder).name
    cams = m.get('cameras') or {}
    if cams.get('control') != 'session_server.py':
        return []
    stages, slots = [], []
    for slot in SLOTS:
        c = cams.get(slot) or {}
        if not c.get('enabled') or c.get('status') in ('disabled', 'not_recorded') or not c.get('device'):
            continue
        slots.append(slot)
        job = transfers.take_overlay(take_id).get(slot) if transfers is not None else None
        stages.append(_copy_stage(slot, c, job, cameras))
    if not slots:
        return stages
    pose = m.get('pose') or {}
    pj = poses.jobs.get(take_id) if poses is not None else None
    live = pj.view() if pj is not None and pj.status in ('queued', 'running', 'paused') else None
    results = pose.get('stage_results') or {}
    names = [f'pose2d_{s}' for s in slots] + ['calibration', 'triangulation']
    copies_done = all(s['status'] == 'done' for s in stages)
    for name in names:
        st = {'id': name, 'label': LABELS[name], 'kind': 'pose', 'slot': name[-4:] if name.startswith('pose2d')
              else None, 'status': 'pending', 'pct': None, 'rate': None, 'eta_s': None, 'detail': '',
              'action': None}
        if live is not None:
            s = live['stages'].get(name)
            if live['status'] == 'queued' or s is None:
                st.update(status='queued', detail='waiting its turn')
            else:
                st.update(status=s.get('status') or 'queued', pct=s.get('pct'), eta_s=s.get('eta_s'),
                          rate=f"{s['fps']:.0f} fps" if s.get('fps') and s.get('status') == 'running' else None,
                          detail=s.get('detail') or s.get('error') or '')
                if live['status'] == 'paused' and st['status'] == 'running':
                    st['status'] = 'paused'
        elif name in results:
            r = results[name]
            st.update(status=r['status'], detail=r.get('detail') or r.get('error') or '',
                      pct=100.0 if r['status'] == 'done' else None)
            if r['status'] == 'failed':
                st['action'] = 'reprocess'
        elif pose.get('status') == 'failed':
            st.update(status='failed', detail=pose.get('error') or 'failed', action='reprocess')
        elif poses is not None and not poses.available:
            st.update(status='off', detail=poses.error)
        elif not copies_done:
            st.update(status='pending', detail='after the copies')
        elif pj is not None and pj.status == 'failed':
            st.update(status='failed', detail=pj.error or 'failed', action='reprocess')
        else:
            st.update(status='queued', detail='waiting its turn')
        stages.append(st)
    return stages


CATEGORY = {'running': 'running', 'queued': 'waiting', 'pending': 'waiting', 'paused': 'waiting',
            'waiting': 'waiting', 'needs_user': 'needs_user', 'failed': 'failed'}


def pipeline_summary(transfers=None, poses=None):
    """Counts for the header chip, from the in-memory queues only: running / waiting / needs_user / failed
    stages, and the progress of what is running."""
    counts = {'running': 0, 'waiting': 0, 'needs_user': 0, 'failed': 0}
    pcts, takes = [], set()
    if transfers is not None:
        for j in transfers.snapshot()['jobs']:
            s = j['status']
            cat = ('running' if s == 'copying' else 'needs_user' if s in ('waiting_for_phone', 'needs_pairing',
                                                                          'no_clip', 'unavailable')
                   else 'failed' if s == 'failed' else None if s in ('done', 'present') else 'waiting')
            if cat:
                counts[cat] += 1
                takes.add(j['take_id'])
                if cat == 'running' and j.get('pct') is not None:
                    pcts.append(j['pct'])
    if poses is not None:
        for v in poses.summary_counts():
            if v['status'] in ('done',):
                continue
            if v['status'] == 'failed':
                counts['failed'] += 1
                takes.add(v['take_id'])
                continue
            takes.add(v['take_id'])
            if v['status'] == 'queued' or not v['stages']:
                counts['waiting'] += 1
                continue
            for s in v['stages'].values():
                cat = CATEGORY.get(s.get('status'))
                if cat:
                    counts[cat] += 1
                    if cat == 'running' and s.get('pct') is not None:
                        pcts.append(s['pct'])
    return {**counts, 'takes': sorted(takes), 'pct': round(sum(pcts) / len(pcts), 1) if pcts else None,
            'active': counts['running'] + counts['waiting'] > 0}
