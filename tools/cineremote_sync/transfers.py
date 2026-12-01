"""Clip transfer for MDE Capture: after Stop all, copy each phone's clip into its take folder, over Wi-Fi, or
over USB while the phone is plugged into this Mac.

The phone side runs in ios_transfer_worker.py, in its own environment (.venv-ios, pymobiledevice3), as a
subprocess this module talks to over JSON lines (WorkerBackend). Nothing here imports pymobiledevice3, and
nothing a transfer does can stop or slow a recording: transfers pause while a take records (by default) and
a dead worker is simply restarted.

A phone is identified by its UDID, kept in cameras.local.json next to the dashboard's phone entry. It is
learned from a phone plugged in over USB, or by trying the UDIDs macOS knows (USB, earlier matches, and on
request the system log) against the phone's IP until one's pairing is accepted ("Find Wi-Fi pairing").

USB: every few seconds the manager asks which phones are plugged in. A phone that is copies over the cable
(same pairing, same files); one plugged in mid-copy has its Wi-Fi copy stopped and resumed over USB from the
bytes already in the .part file, and one unplugged mid-copy carries on over Wi-Fi the same way.

Copying is safe: into <file>.part (resumed after an interruption), size checked, then linked into place
without ever replacing an existing file; nothing is deleted from the phone. Each copy is recorded in the take's
take.json camera slot (rewritten atomically) and in transfer_log.csv in the take folder (events.csv is
closed by then).
"""
from __future__ import annotations

import csv
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time

log = logging.getLogger('mde.transfers')

MEDIA_DIR = '/Documents/Media'
SLOTS = ('camA', 'camB')
VIA = 'Wi-Fi: lockdown + house_arrest (pymobiledevice3), from Blackmagic Camera /Documents/Media'
VIA_USB = 'USB: lockdown via usbmuxd + house_arrest (pymobiledevice3), from Blackmagic Camera /Documents/Media'
LINK_POLL_S = 3.0          # how often to ask which phones are plugged in over USB (while copies are pending)
LOG_FILE = 'transfer_log.csv'
UDID_RE = re.compile(r'\b[0-9A-F]{8}-[0-9A-F]{16}\b')
BACKOFF_S = (5, 10, 20, 40, 60)
PAIRING_BACKOFF_S = (30, 60, 120, 300, 600)   # automatic pairing search, per phone without a UDID
NO_CLIP_TRIES = 3
FINAL = ('done', 'no_clip', 'failed', 'present')   # a job in one of these is finished
CATCHUP_DAYS = 7
SLACK_BEFORE_S = 3.0       # a clip's file time is when it was finalized: at (or just after) the stop
SLACK_AFTER_S = 20.0
MAC_CLOCK_SLACK_S = 10.0   # extra slack when only the Mac's times are known (no phone start time)
LATE_START_SLACK_S = 5.0   # a clip that ended late is matched by when it began: within this of the phone's start
LATE_MAX_S = 4 * 3600.0    # ... and finalized at most this long after the take's expected end
CLIP_NAME_TIME_RE = re.compile(r'_(\d{2})(\d{2})(\d{2})(\d{2})_C\d+', re.I)   # Blackmagic Camera: <reel>_MMDDHHMM_C<n>
_manifest_lock = threading.Lock()


class TransferError(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def _short(exc):
    return f'{type(exc).__name__}: {exc}'[:200]


def norm_udid(u):
    """usbmuxd may report a UDID without its dash."""
    return u.replace('-', '').upper() if u else None


def iso(unix_s):
    return None if unix_s is None else datetime.fromtimestamp(unix_s).astimezone().isoformat(timespec='seconds')


# ---- backends: the worker process, or an in-process fake ----------------------------------

class WorkerBackend:
    """ios_transfer_worker.py in .venv-ios, started on first use and restarted if it dies."""

    def __init__(self, python, script, args=()):
        self.python, self.script, self.args = str(python), str(script), list(args)
        self._lock = threading.Lock()
        self._proc = None
        self._pending = {}
        self._next = 0
        self._started = 0.0
        self.version = None
        self.error = None if Path(self.python).exists() else (
            f'Wi-Fi transfer is not set up ({self.python} is missing): run setup.sh')

    @property
    def available(self):
        return Path(self.python).exists()

    def _ensure(self):
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            if not Path(self.python).exists():
                raise TransferError('unavailable', self.error or 'Wi-Fi transfer is not set up')
            if self._started and time.monotonic() - self._started < 5:
                raise TransferError('worker', 'the transfer worker is restarting')
            if self._proc is not None:
                self._close_pipes(self._proc)
            self._started = time.monotonic()
            proc = subprocess.Popen([self.python, '-B', self.script, *self.args], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
                                    cwd=str(Path(self.script).parent))
            self._proc = proc
        threading.Thread(target=self._read, args=(proc,), name='ios-worker-out', daemon=True).start()
        threading.Thread(target=self._stderr, args=(proc,), name='ios-worker-err', daemon=True).start()
        return proc

    def _read(self, proc):
        try:
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                pending = self._pending.get(msg.get('id'))
                if pending is not None:
                    pending[0].put(msg)
                elif msg.get('id') is None and msg.get('ok') is False:
                    self.error = msg.get('error')
        except (OSError, ValueError):
            pass                                   # pipe closed
        for rid, (q, owner) in list(self._pending.items()):
            if owner is proc:
                q.put({'id': rid, 'ok': False, 'kind': 'worker', 'error': 'the transfer worker stopped'})

    def _stderr(self, proc):
        try:
            for line in proc.stderr:
                line = line.rstrip()
                if line:
                    log.warning('ios worker: %s', line[:300])
        except (OSError, ValueError):
            pass

    @staticmethod
    def _close_pipes(proc):
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                pipe.close()
            except (OSError, ValueError):
                pass

    def _send(self, proc, obj):
        try:
            proc.stdin.write(json.dumps(obj) + '\n')
            proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            raise TransferError('worker', 'the transfer worker is not running') from None

    def call(self, op, timeout=60.0, progress=None, cancel=None, **params):
        """Run one op; returns the reply dict, raises TransferError. `timeout` counts from the last sign
        of life (progress messages extend it). Setting `cancel` cancels the op in the worker."""
        proc = self._ensure()
        with self._lock:
            self._next += 1
            rid = self._next
            q = queue.Queue()
            self._pending[rid] = (q, proc)
        try:
            self._send(proc, {'id': rid, 'op': op, **params})
            deadline, cancelled = time.monotonic() + timeout, False
            while True:
                try:
                    msg = q.get(timeout=0.2)
                except queue.Empty:
                    now = time.monotonic()
                    if not cancelled and ((cancel is not None and cancel.is_set()) or now > deadline):
                        cancelled = True
                        self._send(proc, {'id': -rid, 'op': 'cancel', 'target': rid})
                        if now > deadline:
                            deadline = now + 5
                    elif cancelled and now > deadline:
                        raise TransferError('unreachable', f'{op}: no answer (timed out)')
                    continue
                if 'progress' in msg:
                    deadline = time.monotonic() + timeout
                    if progress is not None:
                        progress(int(msg['progress']), int(msg.get('total') or 0))
                    continue
                if msg.get('ok'):
                    return msg
                kind = msg.get('kind') or 'error'
                if kind == 'cancelled' and not (cancel is not None and cancel.is_set()):
                    kind = 'unreachable'      # we cancelled it because it stalled
                raise TransferError(kind, msg.get('error') or f'{op} failed')
        finally:
            self._pending.pop(rid, None)

    def close(self):
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            try:
                self._send(proc, {'op': 'quit'})
                proc.wait(timeout=4)
            except Exception:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        self._close_pipes(proc)


def fake_bytes(name, offset, n):
    """Deterministic content for a fake clip (so tests can check every byte)."""
    block = (f'MDE fake clip {name} '.encode() * 200)[:4096]
    start = offset % len(block)
    reps = (start + n) // len(block) + 1
    return (block * reps)[start:start + n]


class FakeBackend:
    """In-process stand-in for the worker (tests and --demo). phones: udid -> {'ip', 'clips': {name: {size,
    mtime, birth}}, 'offline': calls to fail as unreachable (-1 forever), 'drop_at': byte offset to drop at once}."""

    def __init__(self, rate=3e6, usb=(), chunk=256 * 1024, probe_delay=0.0, usb_rate=None):
        self.phones, self.rate, self.usb, self.chunk = {}, rate, list(usb), chunk
        self.usb_rate = usb_rate          # bytes/s over USB (None: same as rate)
        self.probe_delay = probe_delay
        self.calls = []
        self.pulls = []               # (udid, start, end) of every pull, for tests
        self._active = {}
        self.max_active = {}          # udid -> most pulls at once
        self.available, self.error, self.version = True, None, 'fake'

    def add_phone(self, udid, ip, clips=None, name='Fake iPhone'):
        self.phones[udid] = {'ip': ip, 'clips': clips if clips is not None else {}, 'offline': 0, 'drop_at': None,
                             'name': name}
        return self.phones[udid]

    def _phone(self, ip, udid):
        p = self.phones.get(udid)
        if p is None or p['ip'] != ip:
            if any(q['ip'] == ip for q in self.phones.values()):
                raise TransferError('not_paired', f'the phone at {ip} does not accept this pairing')
            if p is None:
                raise TransferError('not_paired', 'macOS has no pairing record for this phone')
            raise TransferError('unreachable', f'nothing answers at {ip}')
        if p['offline']:
            if p['offline'] > 0:
                p['offline'] -= 1
            raise TransferError('unreachable', f'{ip} timed out')
        return p

    def call(self, op, timeout=60.0, progress=None, cancel=None, **p):
        self.calls.append((op, dict(p), time.monotonic()))
        if op == 'hello':
            return {'ok': True, 'version': 'fake'}
        if op == 'usb_devices':
            return {'ok': True, 'devices': [{'udid': u, 'name': self.phones.get(u, {}).get('name')} for u in self.usb]}
        if op == 'usb_udids':
            return {'ok': True, 'udids': list(self.usb)}
        if op == 'probe':
            time.sleep(self.probe_delay)
            try:
                phone = self._phone(p['ip'], p['udid'])
            except TransferError as e:
                if e.kind == 'not_paired':
                    return {'ok': True, 'paired': False, 'reason': str(e)}
                raise
            return {'ok': True, 'paired': True, 'name': phone['name']}
        if p.get('link') == 'usb':
            if p['udid'] not in self.usb:
                raise TransferError('unreachable', 'the phone is not plugged in over USB')
            phone = self.phones[p['udid']]
        else:
            phone = self._phone(p['ip'], p['udid'])
        if op == 'list_clips':
            return {'ok': True, 'clips': [{'name': n, 'size': c['size'], 'mtime': c['mtime'], 'birth': c.get('birth')}
                                          for n, c in list(phone['clips'].items())]}
        if op == 'pull':
            name = p['src'].rsplit('/', 1)[1]
            clip = phone['clips'].get(name)
            if clip is None:
                raise TransferError('not_found', f'{name} is not on the phone')
            size, offset = int(p['size']), int(p.get('offset') or 0)
            if clip['size'] != size:
                raise TransferError('changed', f'{name} changed size')
            t0 = time.monotonic()
            udid = p['udid']
            self._active[udid] = self._active.get(udid, 0) + 1
            self.max_active[udid] = max(self.max_active.get(udid, 0), self._active[udid])
            try:
                return self._pull(phone, name, clip, size, offset, p, progress, cancel, t0)
            finally:
                self._active[udid] -= 1
                self.pulls.append((udid, t0, time.monotonic()))
        raise TransferError('error', f'unknown op {op}')

    def _pull(self, phone, name, clip, size, offset, p, progress, cancel, t0):
        with open(p['dst'], 'r+b' if offset else 'wb') as f:
            f.truncate(offset)
            f.seek(offset)
            done = offset
            usb = p.get('link') == 'usb'
            rate = self.usb_rate if usb and self.usb_rate is not None else self.rate
            while done < size:
                if cancel is not None and cancel.is_set():
                    raise TransferError('cancelled', 'cancelled')
                if usb and p['udid'] not in self.usb:
                    raise TransferError('unreachable', 'USB unplugged')
                if phone['drop_at'] is not None and done >= phone['drop_at']:
                    phone['drop_at'] = None
                    raise TransferError('unreachable', 'Wi-Fi dropped')
                n = min(self.chunk, size - done)
                if phone['drop_at'] is not None:
                    n = min(n, max(1, phone['drop_at'] - done))
                f.write(fake_bytes(name, done, n))
                done += n
                if rate:
                    time.sleep(n / rate)
                if progress is not None:
                    progress(done, size)
        return {'ok': True, 'bytes': size - offset, 'seconds': time.monotonic() - t0, 'link': p.get('link') or 'wifi'}

    def close(self):
        pass


def scan_system_log(hours=168, timeout=120):
    """UDIDs of iOS devices this Mac has seen recently, from the unified log (usbmuxd, remoted, MobileDevice).
    Newest-format UDIDs only (iPhone XS and later). macOS only; [] elsewhere or on error."""
    if sys.platform != 'darwin':
        return []
    cmd = ['/usr/bin/log', 'show', '--last', f'{int(hours)}h', '--style', 'compact', '--predicate',
           'process == "usbmuxd" OR process == "remoted" OR subsystem CONTAINS "MobileDevice"']
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning('system log scan failed: %s', _short(e))
        return []
    seen = []
    for u in UDID_RE.findall(out):
        if u not in seen and u != '00000000-0000000000000000':
            seen.append(u)
    return seen[:20]


# ---- which clip belongs to a take ----------------------------------------------------------

def clip_start(manifest, slot):
    """(start, basis): when this slot's phone began recording, phone-clock unix seconds: the phone's own start
    time (basis 'phone'), or the Mac's start command (basis 'mac') when that is missing."""
    c = manifest['cameras'][slot]
    start = (c.get('phone_start') or {}).get('unix_s')
    if start:
        return float(start), 'phone'
    return manifest['clock']['anchor_unix_ns'] / 1e9 + ((c.get('start') or {}).get('sent_t_ns') or 0) / 1e9, 'mac'


def clip_window(manifest, slot):
    """(earliest, latest, basis): the phone-clock unix-seconds window in which this slot's clip file was last
    written (finalized), from the phone's own start time and clip length (basis 'phone'), or from the Mac's
    command times when the phone's start time is missing (basis 'mac', wider)."""
    c = manifest['cameras'][slot]
    clock = manifest['clock']
    anchor = clock['anchor_unix_ns'] / 1e9
    start, basis = clip_start(manifest, slot)
    dur = c.get('recorded_duration_s')
    if dur is None:
        stop_t = (c.get('stop') or {}).get('answered_t_ns') or clock.get('stop_t_ns')
        if stop_t is not None:
            dur = anchor + stop_t / 1e9 - start
        else:
            dur = manifest.get('duration_s') or 0.0
    extra = MAC_CLOCK_SLACK_S if basis == 'mac' else 0.0
    return start - SLACK_BEFORE_S - extra, start + max(float(dur), 0.0) + SLACK_AFTER_S + extra, basis


def _name_minute_matches(name, start, slack):
    """Blackmagic Camera names a clip after the minute it began (<reel>_MMDDHHMM_C<n>, the phone's local time):
    does that minute fall within start +- slack?"""
    m = CLIP_NAME_TIME_RE.search(name)
    if not m:
        return False
    want = tuple(int(g) for g in m.groups())
    minutes = {(t.month, t.day, t.hour, t.minute) for t in
               (datetime.fromtimestamp(start + d) for d in (-slack, 0.0, slack))}
    return want in minutes


def match_late_clip(clips, manifest, slot, claimed=()):
    """[the clip] that began with the take but was finalized after its window, or []. That happens when the stop
    never reached the phone (e.g. Wi-Fi dropped) and it kept recording until someone stopped it. Matched by when
    the clip began: its file's creation time within LATE_START_SLACK_S of the phone's start (wider on the Mac's
    clock), or, if the phone doesn't report one, the start minute in Blackmagic Camera's file name. Finalized at
    most LATE_MAX_S after the window; the closest start wins."""
    start, basis = clip_start(manifest, slot)
    hi = clip_window(manifest, slot)[1]
    slack = LATE_START_SLACK_S + (MAC_CLOCK_SLACK_S if basis == 'mac' else 0.0)
    best = None
    for c in clips:
        if c['name'] in claimed or c.get('mtime') is None or not hi < c['mtime'] <= hi + LATE_MAX_S:
            continue
        if c.get('birth') is not None:
            off = abs(c['birth'] - start)
            if off > slack:
                continue
        elif _name_minute_matches(c['name'], start, slack):
            off = slack                                   # weaker evidence than a creation time
        else:
            continue
        if best is None or off < best[0]:
            best = (off, c)
    return [best[1]] if best else []


def match_clips(clips, window, claimed=()):
    """Clips finalized inside the window and not claimed by another take, oldest first."""
    lo, hi = window[0], window[1]
    out = [c for c in clips if c.get('mtime') is not None and lo <= c['mtime'] <= hi and c['name'] not in claimed]
    return sorted(out, key=lambda c: (c['mtime'], c['name']))


def dest_name(take_id, slot, index, original):
    ext = os.path.splitext(original)[1].lower() or '.mov'
    return f'{take_id}_{slot}{ext}' if index == 0 else f'{take_id}_{slot}_{index + 1}{ext}'


# ---- take folder writes ---------------------------------------------------------------------

def read_manifest(folder):
    with open(Path(folder) / 'take.json', encoding='utf-8') as f:
        return json.load(f)


def update_manifest(folder, fn):
    """Read take.json, apply fn(manifest), write it back atomically (temp file, fsync, rename)."""
    path = Path(folder) / 'take.json'
    with _manifest_lock:
        with open(path, encoding='utf-8') as f:
            m = json.load(f)
        fn(m)
        tmp = path.with_name(path.name + '.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(m, f, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return m


def append_log(folder, slot, event, detail=''):
    path = Path(folder) / LOG_FILE
    try:
        new = not path.exists()
        with open(path, 'a', newline='', encoding='utf-8') as f:
            w = csv.writer(f, lineterminator='\n')
            if new:
                w.writerow(['time', 'slot', 'event', 'detail'])
            w.writerow([datetime.now().astimezone().isoformat(timespec='milliseconds'), slot, event,
                        re.sub(r'[\x00-\x1f]', ' ', str(detail))[:300]])
    except OSError as e:
        log.warning('cannot write %s: %s', path, e)


def link_into_place(part, dst):
    """Rename part -> dst, never replacing dst (hard link, then unlink; plain rename if links aren't supported)."""
    try:
        os.link(part, dst)
    except FileExistsError:
        raise TransferError('conflict', f'{Path(dst).name} appeared in the take folder; not overwritten') from None
    except OSError:
        if os.path.exists(dst):
            raise TransferError('conflict', f'{Path(dst).name} already exists; not overwritten') from None
        os.rename(part, dst)
        return
    os.unlink(part)


# ---- jobs and the queue ---------------------------------------------------------------------

class Job:
    def __init__(self, take_id, slot, folder, device, reason, take_time=0.0):
        self.take_id, self.slot, self.folder, self.reason = take_id, slot, Path(folder), reason
        self.device = dict(device or {})
        self.take_time = take_time          # the take's start (unix s): newest takes are copied first
        self.status, self.detail, self.error = 'queued', '', None
        self.attempts = self.unreachable = self.no_clip = 0
        self.next_try = 0.0
        self.created = time.monotonic()
        self.cancel = threading.Event()
        self.cancel_reason = None
        self.thread = None
        self.bytes_done = self.bytes_total = 0
        self._rate_pts = []
        self.rate = None
        self.clip = None
        self.clip_index = self.clip_count = 0
        self.size_done = 0
        self.link = None                    # 'wifi' or 'usb' while running

    def progress(self, done, total):
        self.bytes_done, self.bytes_total = done, total
        now = time.monotonic()
        self._rate_pts.append((now, done))
        while len(self._rate_pts) > 2 and now - self._rate_pts[0][0] > 5:
            self._rate_pts.pop(0)
        (t0, b0), (t1, b1) = self._rate_pts[0], self._rate_pts[-1]
        if t1 - t0 > 0.5:
            self.rate = (b1 - b0) / (t1 - t0)

    def view(self):
        pct = round(100 * self.bytes_done / self.bytes_total, 1) if self.bytes_total else None
        wait = max(0.0, self.next_try - time.monotonic()) if self.status not in FINAL else 0.0
        copying = self.status == 'copying'
        eta = (self.bytes_total - self.bytes_done) / self.rate if copying and self.rate and self.bytes_total else None
        return {'take_id': self.take_id, 'slot': self.slot, 'status': self.status, 'detail': self.detail,
                'device_name': self.device.get('name'), 'take_time': self.take_time,
                'eta_s': round(eta, 1) if eta is not None else None,
                'error': self.error, 'clip': self.clip, 'clip_index': self.clip_index, 'clip_count': self.clip_count,
                'bytes_done': self.bytes_done, 'bytes_total': self.bytes_total, 'pct': pct,
                'mb_per_s': round(self.rate / 1e6, 2) if self.rate and self.status == 'copying' else None,
                'retry_in_s': round(wait) if wait else None, 'attempts': self.attempts,
                'link': self.link if self.status in ('looking', 'copying') else None}


class TransferManager:
    """Queue of (take, slot) copies; at most one per phone at a time, both phones in parallel.

    Thread-safe entry points: queue_take, retry, scan, find_pairing, snapshot, take_overlay, wifi_status,
    close. Pauses while a take records (pause_while_recording), resumes after."""

    def __init__(self, capture, cameras, backend, *, pause_while_recording=True, auto=True, demo=False,
                 backoff=BACKOFF_S, no_clip_retry_s=5.0, log_scanner=scan_system_log, catchup_days=CATCHUP_DAYS,
                 pairing_poll_s=5.0, pairing_backoff=PAIRING_BACKOFF_S, usb_poll_s=15.0, max_parallel=2,
                 link_poll_s=LINK_POLL_S):
        self.capture, self.cameras, self.backend = capture, cameras, backend
        self.output = Path(capture.output)
        self.pause_while_recording, self.auto, self.demo = pause_while_recording, auto, demo
        self.backoff, self.no_clip_retry_s = tuple(backoff), no_clip_retry_s
        self.log_scanner, self.catchup_days = log_scanner, catchup_days
        self.pairing_poll_s, self.max_parallel = pairing_poll_s, max_parallel
        self.pairing_backoff, self.usb_poll_s = tuple(pairing_backoff), usb_poll_s
        self.link_poll_s = link_poll_s
        self.usb_now = set()          # normalized UDIDs plugged in over USB (last poll)
        self._next_link = 0.0
        self.lock = threading.RLock()
        self.jobs = {}
        self.paused = False
        self.on_final = None          # callable(take_id): a slot's copy finished (done, present, no_clip, failed)
        self.pairing = {}             # camera key -> {'state': searching|ready|needs_pairing|unreachable, 'detail'}
        self._pair_lock = threading.Lock()
        self._pair_pending = {}       # camera key -> {'log_scan', 'quiet'}: one search per phone, none dropped
        self._pair_thread = None
        self._auto_pair = {}          # camera key -> {'next': monotonic, 'tries': n, 'state': last camera state}
        self._log_cache = (-1e9, [])
        self._usb_seen = set()
        self._next_usb = 0.0
        self._next_auto = 0.0
        self._stop = threading.Event()
        self._thread = None
        self._logged = {}

    @property
    def available(self):
        return bool(getattr(self.backend, 'available', True))

    # -- lifecycle
    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name='transfers', daemon=True)
        self._thread.start()
        if self.auto:
            threading.Thread(target=self._startup, name='transfers-catchup', daemon=True).start()

    def _startup(self):
        if self._stop.wait(3.0):          # let the phones connect first
            return
        self._scan(self.catchup_days, 'catch_up')

    def close(self):
        self._stop.set()
        with self.lock:
            for j in self.jobs.values():
                j.cancel_reason = 'shutdown'
                j.cancel.set()
            threads = [j.thread for j in self.jobs.values() if j.thread is not None]
        for t in threads:
            t.join(timeout=5)
        if self._thread is not None:
            self._thread.join(timeout=2)
        try:
            self.backend.close()
        except Exception:
            pass

    # -- identity (cameras.local.json via the camera manager's config)
    def _config(self):
        return self.cameras.config

    def udid_for(self, key, name):
        entry = self._config().phone_entry(key, name)
        return entry.get('udid') if entry else None

    def _ip_for(self, device):
        h = self.cameras.find(device.get('key'), device.get('name'))
        return (h.host if h is not None else None) or device.get('host')

    def wifi_status(self, cam):
        """For the dashboard's camera popover."""
        if not self.available:
            return {'state': 'unavailable', 'detail': self.backend.error or 'Wi-Fi transfer is not set up'}
        p = self.pairing.get(cam['key'])
        entry = self._config().phone_entry(cam['key'], cam['name'])
        if p and p['state'] == 'searching':
            return {'state': 'searching', 'detail': p.get('detail') or 'looking for this phone\'s Wi-Fi pairing'}
        if entry and entry.get('udid'):
            return {'state': 'ready', 'detail': 'Wi-Fi transfer ready' + (f" ({entry.get('device_name')})"
                                                                          if entry.get('device_name') else ''),
                    'udid_end': entry['udid'][-4:]}
        if p and p['state'] == 'unreachable':
            return {'state': 'unreachable', 'detail': p.get('detail')}
        return {'state': 'needs_pairing',
                'detail': "plug it into this Mac once, tap Trust, and in Finder tick 'Show this iPhone when on "
                          "Wi-Fi'; then Find Wi-Fi pairing"}

    def find_pairing(self, key=None, log_scan=True):
        """Look for the Wi-Fi pairing of one phone (key), or of every slot phone without one, in the background.
        Requests queue per phone: a second request while one runs is kept, not dropped."""
        if not self.available:
            return False, self.backend.error or 'Wi-Fi transfer is not set up'
        keys = [key] if key else [c['key'] for c in self._targets(None) if not self.udid_for(c['key'], c['name'])]
        if not keys:
            return True, 'Every phone already has its Wi-Fi pairing'
        for k in keys:
            self._request_pairing(k, log_scan=log_scan, quiet=False)
        return True, 'Looking for Wi-Fi pairing' + ('s' if len(keys) > 1 else '')

    def _request_pairing(self, key, log_scan=True, quiet=False):
        with self._pair_lock:
            prev = self._pair_pending.get(key)
            self._pair_pending[key] = {'log_scan': log_scan or bool(prev and prev['log_scan']),
                                       'quiet': quiet and (prev is None or prev['quiet'])}
            if not quiet:
                self.pairing[key] = {'state': 'searching', 'detail': 'looking for its Wi-Fi pairing'}
            if self._pair_thread is None or not self._pair_thread.is_alive():
                self._pair_thread = threading.Thread(target=self._pair_worker, name='wifi-pairing', daemon=True)
                self._pair_thread.start()

    def _pair_worker(self):
        while not self._stop.is_set():
            with self._pair_lock:
                if not self._pair_pending:
                    self._pair_thread = None
                    return
                key = next(iter(self._pair_pending))
                req = self._pair_pending.pop(key)
            try:
                self._pair_one(key, req['log_scan'], req['quiet'])
            except Exception:
                log.exception('Wi-Fi pairing for %s', key)
                self.pairing[key] = {'state': 'needs_pairing', 'detail': 'the search failed; see the log'}

    def _log_udids(self):
        """The system-log scan (a few seconds), reused for two minutes."""
        t, udids = self._log_cache
        if time.monotonic() - t > 120:
            udids = list(self.log_scanner())
            self._log_cache = (time.monotonic(), udids)
        return udids

    def _usb_udids(self):
        try:
            devices = self.backend.call('usb_devices', timeout=20).get('devices') or []
        except TransferError as e:
            log.info('USB device list failed: %s', e)
            return []
        return devices

    def _targets(self, key):
        snap = self.cameras.snapshot()
        cams = {c['key']: c for c in snap['list']}
        if key:
            return [cams[key]] if key in cams else []
        return [cams[s['key']] for s in snap['slots'].values() if s.get('key') in cams]

    def _phone_busy(self, ip):
        with self.lock:
            return any(j.thread is not None and self._ip_for(j.device) == ip for j in self.jobs.values())

    def _pair_one(self, key, log_scan, quiet):
        """Try every UDID this Mac knows (earlier matches, USB, the system log) against the phone's address
        until one's pairing is accepted, and remember it for this phone entry."""
        c = next(iter(self._targets(key)), None)
        if c is None or not c.get('host') or (c.get('demo') and not self.demo):
            self.pairing.pop(key, None)
            return
        if self._phone_busy(c['host']):        # copying from it right now (one session per phone): look later
            if not quiet:
                self.pairing[key] = {'state': 'needs_pairing', 'detail': 'busy copying from this phone; '
                                                                         'looking again shortly'}
            self._auto_pair.setdefault(key, {'next': 0.0, 'tries': 0, 'state': None})['next'] = \
                time.monotonic() + 30
            return
        if not quiet:
            self.pairing[key] = {'state': 'searching', 'detail': 'looking for its Wi-Fi pairing'}
        candidates = []

        def add(u):
            if u and u not in candidates:
                candidates.append(u)
        current = self.udid_for(c['key'], c['name'])
        add(current)
        for e in self._config().phones:
            add(e.get('udid'))
        usb = self._usb_udids()
        for d in usb:
            add(d.get('udid'))
        if log_scan:
            if not quiet:
                self.pairing[key]['detail'] = 'reading the system log for phones this Mac knows'
            for u in self._log_udids():
                add(u)
        taken = {e.get('udid') for e in self._config().phones if e.get('udid')} - {current}
        found, unreachable = None, None
        for u in candidates:
            if u in taken:
                continue
            try:
                r = self.backend.call('probe', ip=c['host'], udid=u, timeout=25)
            except TransferError as e:
                if e.kind in ('unreachable', 'worker'):
                    unreachable = str(e)
                    break
                continue
            if r.get('paired'):
                found = (u, r)
                break
        auto = self._auto_pair.setdefault(key, {'next': 0.0, 'tries': 0, 'state': None})
        if found:
            u, r = found
            info = next((d for d in usb if d.get('udid') == u), {})
            self._config().set_phone(c['key'], c['name'], udid=u, device_name=r.get('name') or info.get('name'),
                                     product_type=r.get('product_type') or info.get('product_type'),
                                     ios=r.get('ios') or info.get('ios'))
            self.pairing[key] = {'state': 'ready', 'detail': 'Wi-Fi transfer ready'}
            auto.update(tries=0, next=0.0)
            log.info('Wi-Fi pairing found for %s (%s)', c['name'], r.get('name') or '?')
            self._wake(lambda j: j.status == 'needs_pairing')
        elif unreachable:
            self.pairing[key] = {'state': 'unreachable',
                                 'detail': f"can't reach {c['host']} for Wi-Fi transfer: {unreachable}"}
        else:
            self.pairing[key] = {'state': 'needs_pairing', 'detail': 'no Wi-Fi pairing found for this phone'}
            if not quiet:
                log.info('no Wi-Fi pairing found for %s (%d candidate(s) tried)', c['name'], len(candidates))

    def _auto_pairing(self, now):
        """Every slot phone that is on the dashboard without a stored UDID gets the full search (log scan
        included) automatically, with backoff; a phone newly plugged in over USB restarts the backoff."""
        targets = [c for c in self._targets(None) if c.get('host') and (self.demo or not c.get('demo'))
                   and not self.udid_for(c['key'], c['name'])]
        if not targets:
            return
        if now >= self._next_usb:
            self._next_usb = now + self.usb_poll_s
            seen = {d.get('udid') for d in self._usb_udids() if d.get('udid')}
            if seen - self._usb_seen:
                for a in self._auto_pair.values():
                    a.update(next=0.0, tries=0)
            self._usb_seen = seen
        for c in targets:
            a = self._auto_pair.setdefault(c['key'], {'next': 0.0, 'tries': 0, 'state': None})
            connected = c.get('state') in ('connected', 'previewing')
            if connected and a['state'] not in ('connected', 'previewing'):
                a.update(next=0.0, tries=0)          # (re)connected: look now
            a['state'] = c.get('state')
            if now < a['next'] or c['key'] in self._pair_pending:
                continue
            a['tries'] += 1
            a['next'] = now + self.pairing_backoff[min(a['tries'], len(self.pairing_backoff)) - 1]
            self._request_pairing(c['key'], log_scan=True, quiet=a['tries'] > 1)

    # -- queueing
    def _phone_of(self, job):
        """One copy per physical phone at a time: the UDID when known (the dashboard key can change with the
        phone's IP), else its name."""
        d = job.device
        return self.udid_for(d.get('key'), d.get('name')) or d.get('name') or d.get('key') or d.get('host')

    def queue_take(self, take_id, reason='stop_all', slots=SLOTS):
        """Queue the take's recorded slots (after Stop all). Returns how many were queued."""
        folder = self.output / take_id
        try:
            m = read_manifest(folder)
        except (OSError, ValueError) as e:
            log.warning('transfer: cannot read %s/take.json: %s', take_id, e)
            return 0
        n = 0
        for slot in slots:
            c = (m.get('cameras') or {}).get(slot) or {}
            if not c.get('enabled') or c.get('status') in ('disabled', 'not_recorded') or not c.get('device'):
                continue
            if bool((c.get('device') or {}).get('simulated')) != self.demo:
                continue
            if self._add(take_id, slot, folder, c['device'], reason, m['clock']['anchor_unix_ns'] / 1e9):
                n += 1
        return n

    def _add(self, take_id, slot, folder, device, reason, take_time=0.0):
        with self.lock:
            j = self.jobs.get((take_id, slot))
            if j is not None and (j.thread is not None or j.status not in FINAL):
                return False
            j = Job(take_id, slot, folder, device, reason, take_time)
            self.jobs[(take_id, slot)] = j
        append_log(folder, slot, 'queued', reason)
        return True

    def retry(self, take_id, slot=None):
        if not self.available:
            return False, self.backend.error or 'Wi-Fi transfer is not set up'
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', take_id or '') or take_id in ('.', '..'):
            return False, 'invalid take id'
        slots = [slot] if slot in SLOTS else list(SLOTS)
        with self.lock:
            for s in slots:
                j = self.jobs.get((take_id, s))
                if j is not None and j.thread is None:
                    j.status, j.next_try, j.attempts, j.no_clip, j.unreachable = 'queued', 0.0, 0, 0, 0
        if not (self.output / take_id / 'take.json').exists():
            return False, f'no take {take_id}'
        self._reopen(take_id, slots)
        n = self.queue_take(take_id, 'retry', slots)
        return True, f'Copying {take_id} again' if n else f'Queued {take_id}'

    def _reopen(self, take_id, slots):
        """A retried slot that ended failed / no_clip in take.json may be queued again."""
        def fn(m):
            for s in slots:
                t = ((m.get('cameras') or {}).get(s) or {}).get('transfer')
                if t and t.get('status') in ('failed', 'no_clip'):
                    t['status'] = 'queued'
        try:
            update_manifest(self.output / take_id, fn)
        except (OSError, ValueError):
            pass

    def scan(self, days=None):
        """Catch up: queue every recorder-controlled take whose clips aren't in its folder yet."""
        if not self.available:
            return False, self.backend.error or 'Wi-Fi transfer is not set up'
        threading.Thread(target=self._scan, args=(days, 'catch_up'), name='transfers-scan', daemon=True).start()
        return True, 'Looking for clips still on the phones'

    def _scan(self, days, reason):
        cutoff = time.time() - days * 86400 if days else None
        try:
            folders = sorted(p for p in self.output.iterdir() if (p / 'take.json').is_file())
        except OSError:
            return 0
        n = 0
        for folder in folders:
            if self.capture.active and self.capture.folder == folder:
                continue
            try:
                m = read_manifest(folder)
            except (OSError, ValueError):
                continue
            cams = m.get('cameras') or {}
            if cams.get('control') != 'session_server.py' or m.get('stopped_at') is None:
                continue
            if cutoff and m['clock']['anchor_unix_ns'] / 1e9 < cutoff:
                continue
            for slot in SLOTS:
                c = cams.get(slot) or {}
                dev = c.get('device') or {}
                if not c.get('enabled') or c.get('status') in ('disabled', 'not_recorded') or not dev:
                    continue
                if bool(dev.get('simulated')) != self.demo:
                    continue
                t = c.get('transfer') or {}
                if t.get('status') in ('done', 'no_clip', 'failed') or (t.get('status') == 'present'
                                                                         and t.get('checked_at')):
                    continue
                f = folder / (c.get('file') or f"{m['take_id']}_{slot}.mov")
                if f.exists() and not t:
                    size = f.stat().st_size
                    update_manifest(folder, lambda mm, s=slot, sz=size, fn=f.name: mm['cameras'][s].update(
                        transfer={'status': 'present', 'via': None, 'clips': [{'file': fn, 'size_bytes': sz,
                                                                               'status': 'present'}],
                                  'updated_at': iso(time.time())}))
                    append_log(folder, slot, 'present', f'{f.name} was already in the folder ({size} bytes)')
                if self._add(m['take_id'], slot, folder, dev, reason, m['clock']['anchor_unix_ns'] / 1e9):
                    n += 1
        if n:
            log.info('transfer: %d clip(s) of earlier takes queued', n)
        return n

    def _wake(self, pred):
        with self.lock:
            for j in self.jobs.values():
                if j.thread is None and j.status not in FINAL and pred(j):
                    j.next_try = 0.0

    # -- the scheduler
    def _loop(self):
        while not self._stop.wait(0.25):
            try:
                self._tick()
            except Exception:
                log.exception('transfer scheduler')

    def _tick(self):
        paused = self.pause_while_recording and self.capture.active
        now = time.monotonic()
        if self.available and not paused and now >= self._next_link:    # before starting copies: pick the link
            try:
                if self._poll_links():
                    self._next_link = now + self.link_poll_s
            except Exception:
                log.exception('transfer: USB check')
                self._next_link = now + self.link_poll_s
        with self.lock:
            if paused != self.paused:
                self.paused = paused
                log.info('transfer: %s', 'paused while recording' if paused else 'resumed')
                if not paused:
                    for j in self.jobs.values():
                        if j.thread is None and j.status == 'paused':
                            j.status, j.detail = 'queued', ''
            running =[j for j in self.jobs.values() if j.thread is not None]
            if paused:
                for j in running:
                    if not j.cancel.is_set():
                        j.cancel_reason = 'paused'
                        j.cancel.set()
                for j in self.jobs.values():
                    if j.thread is None and j.status in ('queued', 'waiting_for_phone', 'looking'):
                        j.status, j.detail = 'paused', 'paused while a take records'
                return
            busy = {self._phone_of(j) for j in running}
            now = time.monotonic()
            for j in sorted(self.jobs.values(), key=lambda j: (-j.take_time, j.slot)):     # newest take first
                if len(running) >= self.max_parallel:
                    break
                if j.thread is not None or j.status in FINAL or j.next_try > now:
                    continue
                phone = self._phone_of(j)
                if phone in busy:
                    continue
                if not self.available:
                    j.status, j.detail = 'unavailable', self.backend.error or 'Wi-Fi transfer is not set up'
                    continue
                j.cancel.clear()
                j.cancel_reason = None
                j.link = None
                j.thread = threading.Thread(target=self._run, args=(j,), name=f'transfer-{j.slot}', daemon=True)
                running.append(j)
                busy.add(phone)
                j.thread.start()
        if self.auto and self.available and now >= self._next_auto:
            self._next_auto = now + self.pairing_poll_s
            try:
                self._auto_pairing(now)
            except Exception:
                log.exception('automatic Wi-Fi pairing')

    def _poll_links(self):
        """Which phones are plugged in over USB. A phone that just was: its running Wi-Fi copy stops and resumes
        over the cable (from the .part file), its waiting copies start now. One just unplugged: its copies
        waiting to retry start now (over Wi-Fi)."""
        with self.lock:
            if not any(j.status not in FINAL for j in self.jobs.values()):
                return False                 # nothing to copy: ask again as soon as there is
        try:
            got = self.backend.call('usb_udids', timeout=10).get('udids') or []
        except TransferError:
            return True
        usb = {norm_udid(u) for u in got if u}
        with self.lock:
            plugged, unplugged = usb - self.usb_now, self.usb_now - usb
            self.usb_now = usb
            if not (plugged or unplugged):
                return True
            for j in self.jobs.values():
                if j.status in FINAL:
                    continue
                u = norm_udid(self.udid_for(j.device.get('key'), j.device.get('name')))
                if u in plugged:
                    if j.thread is not None:
                        if j.link == 'wifi' and not j.cancel.is_set():
                            j.cancel_reason = 'usb'
                            j.cancel.set()
                    else:
                        j.next_try = 0.0
                elif u in unplugged and j.thread is None:
                    j.next_try = 0.0
        if plugged:
            log.info('transfer: %d phone(s) plugged in over USB; copying over the cable', len(plugged))
        if unplugged:
            log.info('transfer: %d phone(s) unplugged; copying over Wi-Fi', len(unplugged))
        return True

    # -- one job
    def _run(self, job):
        try:
            try:
                self._copy_take_slot(job)
            except TransferError as e:
                self._failed(job, e)
        except Exception as e:
            log.exception('transfer %s %s', job.take_id, job.slot)
            try:
                self._failed(job, TransferError('error', _short(e)))
            except Exception:
                log.exception('transfer %s %s: recording the failure failed', job.take_id, job.slot)
                job.status, job.detail = 'failed', _short(e)
        finally:
            with self.lock:
                job.thread = None

    def _final(self, job):
        if self.on_final is not None:
            try:
                self.on_final(job.take_id)
            except Exception:
                log.exception('transfer: on_final for %s', job.take_id)

    def _note(self, job, event, detail):
        """transfer_log.csv row and a log line, once per (job, event, detail)."""
        key = (job.take_id, job.slot)
        if self._logged.get(key) == (event, detail):
            return
        self._logged[key] = (event, detail)
        append_log(job.folder, job.slot, event, detail)
        log.info('transfer %s %s: %s %s', job.take_id, job.slot, event, detail)

    def _copy_take_slot(self, job):
        if self.capture.active and self.capture.folder == job.folder:
            job.next_try = time.monotonic() + 2
            job.status = 'queued'
            return
        m = read_manifest(job.folder)
        c = m['cameras'][job.slot]
        device = c.get('device') or {}
        udid = self.udid_for(device.get('key'), device.get('name'))
        if not udid:
            raise TransferError('not_paired', 'needs one-time Wi-Fi pairing')
        with self.lock:
            job.link = 'usb' if norm_udid(udid) in self.usb_now else 'wifi'
        ip = self._ip_for(device)
        if not ip and job.link == 'wifi':
            raise TransferError('unreachable', "the phone's address isn't known (is it on the dashboard?) "
                                               "and it isn't plugged in over USB")
        job.status, job.error = 'looking', None
        job.detail = 'listing the clips on the phone' + (' (USB)' if job.link == 'usb' else '')
        clips = self.backend.call('list_clips', ip=ip, udid=udid, dir=MEDIA_DIR, link=job.link, timeout=40,
                                  cancel=job.cancel)['clips']
        window = clip_window(m, job.slot)
        claimed = self._claimed(job.take_id, device.get('name'))
        # Blackmagic Camera sometimes leaves an empty (0-byte) clip next to the real one when a recording starts
        # (T0022: C029 empty, C030 the take, same second): never copy those, and never let one take the take's name
        empty = [c['name'] for c in match_clips([c for c in clips if not int(c.get('size') or 0)], window, claimed)]
        clips = [c for c in clips if int(c.get('size') or 0) > 0]
        if empty:
            self._note(job, 'empty_clip', f"{', '.join(empty)}: empty on the phone (0 bytes); skipped")
        chosen = match_clips(clips, window, claimed)
        late_s = None
        if not chosen:
            chosen = match_late_clip(clips, m, job.slot, claimed)
            if chosen:
                late_s = chosen[0]['mtime'] - (window[1] - SLACK_AFTER_S)
                self._note(job, 'late_clip', f"{chosen[0]['name']} began with the take but ended {late_s:.0f} s "
                                             "after it (the stop didn't reach the phone?); taking it")
        if not chosen:
            if empty:
                raise TransferError('no_clip', f"the phone's clip for this take ({', '.join(empty)}) is empty "
                                               "(0 bytes): the recording wasn't saved on the phone")
            raise TransferError('no_clip', f"no clip on the phone finished between {iso(window[0])} and "
                                           f"{iso(window[1])}, nor began with the take ({window[2]} clock)")
        done = {e.get('original_name'): e for e in (c.get('transfer') or {}).get('clips') or []
                if e.get('original_name') and e.get('status') in ('copied', 'already_present')}
        names = {e.get('original_name'): e.get('file') for e in (c.get('transfer') or {}).get('clips') or []
                 if e.get('original_name')}
        used = set(names.values())
        job.clip_count = len(chosen)
        for i, clip in enumerate(chosen):
            if clip['name'] in done:
                continue
            name = names.get(clip['name'])
            if name is None:
                k = i
                while (name := dest_name(job.take_id, job.slot, k, clip['name'])) in used:
                    k += 1
                used.add(name)
            job.clip, job.clip_index = clip['name'], i + 1
            entry = self._copy(job, ip, udid, clip, name)
            if late_s is not None:
                entry['ended_after_take_s'] = round(late_s, 1)       # the clip runs past the take by about this
            self._record(job, entry, final=False)
        self._record(job, None, final=True)
        self._note(job, 'done', f'{len(chosen)} clip(s)')
        job.bytes_done = job.bytes_total
        job.status, job.detail, job.error = 'done', '', None          # last: observers see a finished take.json
        self._final(job)

    def _claimed(self, take_id, device_name):
        """Phone clips other takes already took (same phone name), so one clip never lands in two takes."""
        out = set()
        try:
            folders = [p for p in self.output.iterdir() if p.name != take_id and (p / 'take.json').is_file()]
        except OSError:
            return out
        for folder in folders:
            try:
                m = read_manifest(folder)
            except (OSError, ValueError):
                continue
            for slot in SLOTS:
                c = (m.get('cameras') or {}).get(slot) or {}
                if (c.get('device') or {}).get('name') != device_name:
                    continue
                for e in (c.get('transfer') or {}).get('clips') or []:
                    if e.get('original_name'):
                        out.add(e['original_name'])
        return out

    def _copy(self, job, ip, udid, clip, name):
        dst = job.folder / name
        part = dst.with_name(dst.name + '.part')
        size = int(clip['size'])
        entry = {'file': name, 'original_name': clip['name'], 'size_bytes': size,
                 'phone_mtime': iso(clip.get('mtime'))}
        if dst.exists():
            if dst.stat().st_size == size:
                self._note(job, 'already_present', f"{name} = {clip['name']} ({size} bytes)")
                return {**entry, 'status': 'already_present'}
            raise TransferError('conflict', f'{name} is already in the take folder with a different size; '
                                            'not overwritten')
        if size <= 0:
            raise TransferError('conflict', f"{clip['name']} is empty on the phone (0 bytes)")
        offset = part.stat().st_size if part.exists() else 0
        if offset > size:
            part.unlink()
            offset = 0
        link = job.link or 'wifi'
        over = 'USB' if link == 'usb' else 'Wi-Fi'
        job.status, job.detail = 'copying', f"{clip['name']} over {over}"
        job.bytes_done, job.bytes_total, job._rate_pts, job.rate = offset, size, [], None
        started, t0 = time.time(), time.monotonic()
        self._note(job, 'copy_started', f"{clip['name']} -> {name} ({size} bytes"
                                        + (f', resuming at {offset}' if offset else '') + f') over {over}')
        if offset < size:
            self.backend.call('pull', ip=ip, udid=udid, src=f"{MEDIA_DIR}/{clip['name']}", dst=str(part),
                              offset=offset, size=size, link=link, timeout=60, progress=job.progress,
                              cancel=job.cancel)
        got = part.stat().st_size
        if got != size:
            raise TransferError('error', f'copied {got} bytes of {size}')
        link_into_place(part, dst)
        if clip.get('mtime'):
            try:
                os.utime(dst, (time.time(), clip['mtime']))
            except OSError:
                pass
        secs = max(time.monotonic() - t0, 1e-3)
        entry.update(status='copied', link=link, started_at=iso(started), finished_at=iso(time.time()),
                     seconds=round(secs, 1), mb_per_s=round((size - offset) / 1e6 / secs, 2))
        if offset:
            entry['resumed_at_bytes'] = offset
        self._note(job, 'copied', f"{name}: {(size - offset) / 1e6:.1f} MB in {secs:.1f} s ({entry['mb_per_s']} MB/s) "
                                  f"over {over}" + (f', after {offset / 1e6:.1f} MB before' if offset else ''))
        return entry

    def _present_file(self, job):
        try:
            c = read_manifest(job.folder)['cameras'][job.slot]
            return (job.folder / c['file']).exists()
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def _record(self, job, entry, final, status=None, error=None):
        """take.json: the slot's transfer section (and original_name from the first clip)."""
        def fn(m):
            c = m['cameras'][job.slot]
            t = c.get('transfer') or {}
            keep_present = final and status == 'present'
            clips = [e for e in t.get('clips') or [] if keep_present or e.get('status') != 'present']
            if entry is not None:
                clips = [e for e in clips if e.get('original_name') != entry['original_name']] + [entry]
                clips.sort(key=lambda e: e.get('file') or '')
            links = {e.get('link') for e in clips if e.get('status') == 'copied'}
            t.update(via=VIA_USB if links == {'usb'} else VIA if links <= {'wifi', None} else f'{VIA_USB}; {VIA}',
                     clips=clips, updated_at=iso(time.time()))
            if final:
                t['status'] = status or 'done'
                t['error'] = error
                t['attempts'] = job.attempts + job.unreachable + 1
                if t['status'] == 'present':
                    t['checked_at'] = iso(time.time())
            elif entry is not None:
                t['status'] = 'copying'
            first = next((e for e in clips if e.get('file') == c.get('file')), None)
            if first is not None and first.get('original_name'):
                c['original_name'] = first['original_name']
            c['transfer'] = t
        update_manifest(job.folder, fn)

    def _failed(self, job, e):
        kind, msg = e.kind, str(e)
        now = time.monotonic()
        if kind == 'cancelled' or job.cancel.is_set():
            if job.cancel_reason == 'paused':
                job.status, job.detail, job.next_try = 'paused', 'paused while a take records', 0.0
                self._note(job, 'paused', 'a take started; resumes after it')
            elif job.cancel_reason == 'usb':
                where = f' from {job.bytes_done / 1e6:.1f} MB' if job.status == 'copying' and job.bytes_done else ''
                job.status, job.detail, job.next_try = 'queued', 'plugged in: continuing over USB', 0.0
                self._note(job, 'switch_to_usb', f'plugged in over USB; continuing over the cable{where}')
            else:
                job.status, job.next_try = 'queued', 0.0
            return
        job.error = msg
        if kind in ('unreachable', 'worker'):
            job.unreachable += 1
            delay = self.backoff[min(job.unreachable, len(self.backoff)) - 1]
            job.status, job.detail, job.next_try = 'waiting_for_phone', f'{msg}; retrying in {delay:.0f} s', now + delay
            self._note(job, 'waiting_for_phone', msg)
        elif kind == 'not_paired':
            job.status, job.detail, job.next_try = 'needs_pairing', msg, now + 300
            self._note(job, 'needs_pairing', msg)
            for a in self._auto_pair.values():
                a['next'] = 0.0
        elif kind == 'unavailable':
            job.status, job.detail, job.next_try = 'unavailable', msg, now + 60
        elif kind == 'no_clip':
            job.no_clip += 1
            if job.no_clip < NO_CLIP_TRIES:
                job.status, job.detail, job.next_try = 'looking', 'clip not on the phone yet; looking again', \
                    now + self.no_clip_retry_s
            else:
                present = self._present_file(job)
                status, detail = ('present', 'in the folder; no matching clip on the phone') if present \
                    else ('no_clip', msg)
                self._note(job, 'no_clip', msg)
                self._record(job, None, final=True, status=status, error=msg)    # take.json first, then the job
                job.status, job.detail = status, detail
                self._final(job)
        else:
            job.attempts += 1
            if job.attempts < 3 and kind not in ('conflict',):
                delay = self.backoff[min(job.attempts, len(self.backoff)) - 1]
                job.status, job.detail, job.next_try = 'waiting', f'{msg}; trying again in {delay:.0f} s', now + delay
                self._note(job, 'error', msg)
            else:
                self._note(job, 'failed', msg)
                try:
                    self._record(job, None, final=True, status='failed', error=msg)
                except (OSError, ValueError, KeyError):
                    pass
                job.status, job.detail = 'failed', msg
                self._final(job)

    # -- views
    def snapshot(self):
        with self.lock:
            jobs = [j.view() for j in sorted(self.jobs.values(), key=lambda j: j.created)]
        active = [j for j in jobs if j['status'] not in FINAL]
        return {'available': self.available, 'error': None if self.available else self.backend.error,
                'paused': self.paused, 'pause_while_recording': self.pause_while_recording,
                'active': len(active), 'jobs': jobs[-50:]}

    def take_overlay(self, take_id):
        with self.lock:
            return {s: self.jobs[(take_id, s)].view() for s in SLOTS if (take_id, s) in self.jobs}

    def failures(self):
        with self.lock:
            return [j.view() for j in self.jobs.values() if j.status == 'failed']
