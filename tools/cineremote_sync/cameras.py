"""Camera control for MDE Capture: the Blackmagic Camera iPhones, driven by session_server.py.

Each phone is one CineRemote CameraSession (MIT, github.com/jimmyvegas29/cineremote), imported as a
library from the pinned clone setup.sh puts in cineremote_onebutton_source/ (no Qt). One asyncio loop
on its own thread runs every phone's session, Bonjour discovery and the record commands; HTTP threads
call in through CameraManager's thread-safe methods.

Rules from CineRemote's docs/ARCHITECTURE.md that keep real phones working:
- only ever ANSWER the phone's WebRTC offers (CameraSession does);
- StartPreviewRequest always carries a frame rate (CameraSession.start_preview does);
- close every session cleanly (DisconnectEvent, then data channel, then peer connection):
  CameraManager.close() must run on exit, or the phone's listener wedges until its app restarts;
- one controller per phone: CineRemote's own window can't run at the same time.

Passwords live in the macOS Keychain (keyring service KEYRING_SERVICE), never in files or logs. Which
phone is camA / camB, and phones added by IP, are remembered in cameras.local.json (gitignored).

Video stays on the phones. Moving clips over Wi-Fi is a later experiment: --camera-debug logs what a
phone sends that the session doesn't handle (per-camera files in logs/), and a second data channel
never replaces the control channel.
"""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime
from fractions import Fraction
import json
import logging
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
from types import SimpleNamespace
import uuid

log = logging.getLogger('mde.cameras')

SERVICE = '_bmd-cam-control._tcp.local.'
DEFAULT_PORT = 2222
SLOTS = ('camA', 'camB')
KEYRING_SERVICE = 'mde-capture-camera'
CONTROL_CHANNEL = 'signaling-channel'

SLATE_TIMEOUT_S = 2.5        # a slate write that isn't answered by then doesn't hold up the start
RECORD_TIMEOUT_S = 8.0       # CameraSession gives up on an answer after 5 s ("NO_RESPONSE")
CONFIRM_S = 1.5              # wait this long for the phones' recording state to follow a start
LOW_BATTERY_PCT = 20
LOW_RUNTIME_S = 15 * 60
PREVIEW_STALE_MS = 3000


def _short(exc):
    return f'{type(exc).__name__}: {exc}'[:200]


def camera_key(service_name):
    """Stable camera id from an mDNS instance name (CineRemote backend._camera_key): the phone registers
    under its participant UUID, and Android renames it '<uuid> (2)' after an app restart."""
    inst = service_name.split('.' + SERVICE.split('.')[0])[0] if '.' in service_name else service_name
    return inst.split(' (')[0].strip().lower()


def parse_host(text):
    """'192.168.1.23' or '192.168.1.23:2222' -> (host, port). Raises ValueError."""
    text = (text or '').strip()
    if text.startswith('[') and ']' in text:                 # [v6]:port
        host, _, rest = text[1:].partition(']')
        port = rest.lstrip(':') or str(DEFAULT_PORT)
    elif text.count(':') == 1:
        host, _, port = text.partition(':')
    else:
        host, port = text, str(DEFAULT_PORT)
    host = host.strip()
    if not host or not re.fullmatch(r'[A-Za-z0-9.:_-]+', host) or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"'{text}' isn't an IP address or IP:port")
    return host, int(port)


def explain_connect_error(text, host=None):
    """(kind, message for people) for a failed connect. `text` is the error message, or just the exception's
    class name (CameraSession reports 'waiting for camera (<class>)' while it retries for 40 s, then raises
    SessionError('camera unavailable: <error>'))."""
    t = (text or '').lower()
    if 'wrong password' in t:
        return 'password', 'wrong password'
    if 'connectionrefused' in t or 'errno 61' in t or 'connection refused' in t or 'connect call failed' in t:
        return 'refused', ("Blackmagic Camera isn't accepting connections: open the app on the phone, keep it "
                           'in front, in Remote Camera mode')
    if 'said bye' in t:
        return 'bye', ("the phone's camera app turned the session down (app in the background, or it needs "
                       'a restart)')
    if 'already being controlled' in t or 'is busy' in t:
        return 'busy', 'another controller is connected to this phone (CineRemote, or another Mac): close it there'
    if 'releasing a previous session' in t:
        return 'releasing', 'the phone is still closing a previous session'
    if 'busyerror' in t:
        return 'busy', 'the phone is busy: another controller, or it is still closing a previous session'
    if any(k in t for k in ('timeouterror', 'timed out', 'errno 60', 'errno 64', 'errno 65', 'errno 51',
                            'no route', 'host is down', 'network is unreachable', 'oserror')) \
            or t.rstrip().endswith('unavailable:'):
        where = f' at {host}' if host else ''
        return 'unreachable', f"can't reach the phone{where}: is it on the same Wi-Fi (or hotspot), and awake?"
    return 'error', (text or 'error')[:300]


# ---- CineRemote as a library -------------------------------------------------------------

def load_cineremote(root):
    """Import CineRemote's session code from the clone at `root`. Returns (lib, None) or (None, why)."""
    root = Path(root).expanduser().resolve()
    if not (root / 'cineremote' / 'session.py').is_file():
        return None, (f'CineRemote not found at {root} (run setup.sh)')
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from cineremote import session as cr_session
        from cineremote import proto_msgs as pm
    except ImportError as e:
        return None, f'a camera package is missing ({e}); run setup.sh'
    except Exception as e:   # e.g. a corrupt schema.pb
        return None, f'CineRemote failed to load: {_short(e)}'
    try:
        from cineremote import __version__ as version
    except Exception:
        version = None
    return SimpleNamespace(session=cr_session, pm=pm, SessionError=cr_session.SessionError,
                           CameraSession=make_session_class(cr_session, pm), root=str(root),
                           version=version), None


def make_session_class(cr_session, pm):
    """CameraSession that keeps its first data channel for control and can log what it doesn't handle.

    CineRemote's _on_datachannel takes ANY channel as the control channel; a phone that opens a second
    one (clip sync?) would silently break control. Extra channels are kept apart, counted and logged.
    With a debug logger, unhandled subordinate message kinds and undecodable data-channel messages
    are written to it (size, kind, first bytes)."""
    handled = {'heart_beat_request', 'heart_beat_response', 'hello_response', 'property_changed_event',
               'read_property_response', 'write_property_response', 'webrtc_sdp_request', 'disconnect_event'}

    class MdeCameraSession(cr_session.CameraSession):
        def __init__(self, *args, debug_log=None, **kwargs):
            super().__init__(*args, **kwargs)
            self.debug_log = debug_log
            self.extra_channels = []

        def _who(self):
            return self.remote_info.get('device_name') or self.host

        def _on_datachannel(self, dc):
            if self._dc is None:
                if dc.label != CONTROL_CHANNEL:
                    log.warning('%s: first data channel is %r, not %r; using it for control', self._who(),
                                dc.label, CONTROL_CHANNEL)
                return super()._on_datachannel(dc)
            info = {'label': dc.label, 'id': dc.id, 'protocol': dc.protocol, 'messages': 0, 'bytes': 0}
            self.extra_channels.append(info)
            log.info('%s: the phone opened another data channel %r (id %s, protocol %r); control stays on %r',
                     self._who(), dc.label, dc.id, dc.protocol, self._dc.label)

            @dc.on('message')
            def _message(data):
                size = len(data)
                info['messages'] += 1
                info['bytes'] += size
                if self.debug_log is not None:
                    head = data[:48].hex() if isinstance(data, bytes) else repr(data[:80])
                    self.debug_log.debug('channel %r: %s message, %d bytes: %s', dc.label,
                                         'binary' if isinstance(data, bytes) else 'text', size, head)

            @dc.on('close')
            def _closed():
                log.info('%s: data channel %r closed after %d messages, %d bytes', self._who(), dc.label,
                         info['messages'], info['bytes'])

        def _on_dc_message(self, data):
            if self.debug_log is not None:
                try:
                    self._debug_inspect(data)
                except Exception:
                    self.debug_log.debug('inspecting a message failed', exc_info=True)
            super()._on_dc_message(data)

        def _debug_inspect(self, data):
            dlog = self.debug_log
            if isinstance(data, str):
                dlog.debug('text message on the control channel, %d chars: %r', len(data), data[:120])
                return
            msgs = pm.SubordinateMessages()
            try:
                msgs.ParseFromString(data)
            except Exception:
                dlog.debug('undecodable control-channel message, %d bytes: %s', len(data), data[:48].hex())
                return
            waiting = {kind for kind, queue in self._pending.items() if queue}
            for m in msgs.messages:
                kind = m.WhichOneof('message')
                if kind is None:
                    raw = m.SerializeToString()
                    dlog.debug('subordinate message %d with an unknown payload, %d bytes: %s', m.message_id,
                               len(raw), raw[:64].hex())
                elif kind not in handled and kind not in waiting:
                    body = getattr(m, kind)
                    text = str(body).replace('\n', ' ')[:300]
                    dlog.debug('unhandled %s (message %d, %d bytes): %s', kind, m.message_id, body.ByteSize(), text)

    return MdeCameraSession


# ---- passwords ---------------------------------------------------------------------------

class MemoryPasswords:
    """Passwords for this run only (demo mode, tests, or no keyring)."""
    persistent = False

    def __init__(self, initial=None):
        self._pw = dict(initial or {})

    def get(self, key, name=None):
        return self._pw.get(key) or (self._pw.get('name:' + name) if name else None)

    def set(self, key, name, password):
        self._pw[key] = password
        if name:
            self._pw['name:' + name] = password

    def delete(self, key, name=None):
        self._pw.pop(key, None)
        if name:
            self._pw.pop('name:' + name, None)


class KeyringPasswords:
    """macOS Keychain (via keyring), service KEYRING_SERVICE: one entry per camera key, plus one per
    device name so a phone added by IP finds the password saved when it was discovered."""
    persistent = True

    def __init__(self, service=KEYRING_SERVICE):
        import keyring
        self._k, self.service = keyring, service

    def get(self, key, name=None):
        for user in (key, 'name:' + name if name else None):
            if user:
                pw = self._k.get_password(self.service, user)
                if pw:
                    return pw
        return None

    def set(self, key, name, password):
        self._k.set_password(self.service, key, password)
        if name:
            self._k.set_password(self.service, 'name:' + name, password)

    def delete(self, key, name=None):
        for user in (key, 'name:' + name if name else None):
            if user:
                try:
                    self._k.delete_password(self.service, user)
                except Exception:
                    pass


def default_passwords():
    try:
        return KeyringPasswords()
    except Exception as e:
        log.warning('keyring unavailable (%s): camera passwords are kept for this run only', _short(e))
        return MemoryPasswords()


# ---- cameras.local.json ------------------------------------------------------------------

class SlotConfig:
    """Slot assignments, manually added phones, and each phone's UDID for Wi-Fi clip transfer (transfers.py);
    saved to `path` (None: memory only). No passwords, no pairing records."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.slots = {s: {'key': None, 'name': None, 'enabled': True} for s in SLOTS}
        self.manual = []           # [{'host': ..., 'port': ...}]
        self.phones = []           # [{'key', 'name', 'udid', 'device_name', 'product_type', 'ios', 'learned_at'}]
        self.error = None
        self._lock = threading.Lock()
        if self.path is not None:
            self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            self.error = f'cannot read {self.path.name}: {e}'
            log.warning('%s', self.error)
            return
        for s in SLOTS:
            v = (data.get('slots') or {}).get(s) or {}
            self.slots[s] = {'key': v.get('key') or None, 'name': v.get('name') or None,
                             'enabled': bool(v.get('enabled', True))}
        for m in data.get('manual') or []:
            try:
                host, port = str(m['host']), int(m.get('port', DEFAULT_PORT))
            except (KeyError, TypeError, ValueError):
                continue
            if {'host': host, 'port': port} not in self.manual:
                self.manual.append({'host': host, 'port': port})
        for e in data.get('phones') or []:
            if isinstance(e, dict) and e.get('udid') and (e.get('key') or e.get('name')):
                self.phones.append({k: e.get(k) for k in ('key', 'name', 'udid', 'device_name', 'product_type',
                                                          'ios', 'learned_at')})

    def phone_entry(self, key, name):
        """The stored identity of a dashboard phone entry: by key first, then by name."""
        with self._lock:
            for e in self.phones:
                if key and e.get('key') == key:
                    return dict(e)
            for e in self.phones:
                if name and e.get('name') == name:
                    return dict(e)
        return None

    def set_phone(self, key, name, **info):
        with self._lock:
            entry = next((e for e in self.phones if key and e.get('key') == key), None) or \
                next((e for e in self.phones if name and e.get('name') == name), None)
            if entry is None:
                entry = {}
                self.phones.append(entry)
            # one UDID belongs to one phone entry
            self.phones[:] = [e for e in self.phones if e is entry or e.get('udid') != info.get('udid')]
            entry.update(key=key, name=name, learned_at=datetime.now().astimezone().isoformat(timespec='seconds'),
                         **{k: v for k, v in info.items() if v is not None})
        self.save()

    def save(self):
        if self.path is None:
            return
        with self._lock:
            data = {'note': 'Written by session_server.py: which phone is camA / camB, phones added by IP, and '
                            "each phone's UDID for Wi-Fi clip transfer. Camera passwords are in the macOS "
                            'Keychain and pairing records stay with macOS: neither is ever here.',
                    'slots': self.slots, 'manual': self.manual, 'phones': self.phones}
            tmp = self.path.with_name(self.path.name + '.tmp')
            try:
                tmp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
                os.replace(tmp, self.path)
                self.error = None
            except OSError as e:
                self.error = f'cannot write {self.path.name}: {e}'
                log.warning('%s', self.error)


# ---- property helpers (protobuf messages, or the fake's SimpleNamespaces) -----------------

def _has(msg, field):
    try:
        return msg.HasField(field)
    except (AttributeError, ValueError, TypeError):
        return getattr(msg, field, None) is not None


def frame_rate(props):
    fr = props.get('cam_framerate')
    if fr is None or not fr.playback_frame_rate.num:
        return None
    num, den = int(fr.playback_frame_rate.num), max(int(fr.playback_frame_rate.den), 1)
    fps = num / den
    return {'num': num, 'den': den, 'fps': round(fps, 4), 'text': f'{fps:.2f}'.rstrip('0').rstrip('.')}


_ASPECTS = [(16 / 9, '16:9'), (256 / 135, '17:9'), (4 / 3, '4:3'), (3 / 2, '3:2'), (2.39, '2.4:1'), (1.0, '1:1'),
            (9 / 16, '9:16'), (3 / 4, '3:4')]


def recording_format(props):
    """{'width', 'height', 'label': '4K 16:9', 'open_gate'} (CineRemote model.recording_format), or None."""
    rf = props.get('recording_format')
    if rf is None or not rf.width or not rf.height:
        return None
    w, hh = max(rf.width, rf.height), min(rf.width, rf.height)
    res = ('8K' if w >= 7680 else '6K' if w >= 5760 else '4K DCI' if w >= 4096 else '4K' if w >= 3840 else
           '2.7K' if w >= 2560 else 'HD' if w >= 1920 else '720p' if w >= 1280 else f'{hh}p')
    ratio = rf.width / rf.height
    aspect = next((n for r, n in _ASPECTS if abs(ratio / r - 1) < 0.02), f'{ratio:.2f}:1')
    gate = bool(getattr(rf, 'is_open_gate', False))
    return {'width': int(rf.width), 'height': int(rf.height), 'open_gate': gate,
            'label': f"{'Open Gate' if gate else res} {aspect}"}


def _tc_seconds(tc, fps):
    return tc.seconds + tc.frame_count / (fps or 30.0)


class CamHandle:
    """One phone: where it is, what we know about it, and its session (if any)."""

    def __init__(self, key, host, port, name, manual=False, demo=None):
        self.key, self.host, self.port, self.name = key, host, port, name
        self.model = None
        self.slate_name = None
        self.manual, self.demo = manual, demo          # demo: kwargs for FakeCameraSession
        self.discovered = demo is not None
        self.instances = set()
        self.session = None
        self.task = None
        self.want_connected = False
        self.user_disconnected = False
        self.autoconnect_tried = False
        self.password = None
        self.remember = True
        self.has_password = False
        self.password_from_store = False
        self.state, self.detail, self.error = 'idle', '', None
        self.problem = None                  # kind from explain_connect_error, while connecting fails
        self.logged_problem = None           # the last one logged: problems are logged when they change
        self.disconnect_reason = None
        self.last_rec = None                 # (is_recording, is_writing) last seen
        self.rec_seen_mono = None            # when we saw recording begin (fallback elapsed clock)
        self.encoder = None
        self.debug_log = None


# ---- preview: decoded frames -> small JPEGs ---------------------------------------------

class PreviewEncoder:
    """Turns the newest decoded frame into a JPEG (long side <= max_side) at most `fps` times a second,
    on its own thread with its own reformatter (CineRemote: sharing one across threads deadlocks).

    Any input works: 8- or 10-bit, any size, portrait or landscape, sizes changing mid-stream. A frame that
    fails to encode is skipped, the encoder is rebuilt for the next one, and each distinct error is logged
    once (never per frame). Errors are only counted in stats(); they are not shown on the dashboard."""

    def __init__(self, name, fps=12.0, max_side=640):
        self.name, self.period, self.max_side = name, 1.0 / max(fps, 0.5), max_side
        self._lock = threading.Lock()
        self._work = threading.Condition(self._lock)
        self._out = threading.Condition(self._lock)
        self._pending = None
        self._stop = False
        self.jpeg, self.seq, self.mono = None, 0, None
        self.width = self.height = 0
        self._times = deque(maxlen=24)
        self._ctx = self._reformatter = None
        self._pts = 0
        self.last_frame = None          # the newest decoded frame (full size), for snapshot()
        self._snap_lock = threading.Lock()
        self._snap = None               # (reformatter, ctx, pts) used only by snapshot()
        self.errors = 0
        self._logged_errors = set()
        self._thread = threading.Thread(target=self._run, name=f'preview-{name}', daemon=True)
        self._thread.start()

    def submit(self, frame):
        with self._lock:
            self._pending = frame
            self.last_frame = frame
            self._work.notify()

    def snapshot(self, max_side=1920):
        """The newest decoded frame as a JPEG with its long side at most max_side (e.g. for AprilTag detection,
        which the 640 px previews are too small for), or None. Thread-safe; its own reformatter and encoder."""
        frame = self.last_frame
        if frame is None:
            return None
        import av
        from av.video.reformatter import VideoReformatter
        with self._snap_lock:
            scale = min(1.0, max_side / max(frame.width, frame.height))
            w = max(2, int(frame.width * scale) // 2 * 2)
            h = max(2, int(frame.height * scale) // 2 * 2)
            if self._snap is None or (self._snap[1].width, self._snap[1].height) != (w, h):
                ctx = av.CodecContext.create('mjpeg', 'w')
                ctx.width, ctx.height, ctx.pix_fmt = w, h, 'yuvj420p'
                ctx.time_base = Fraction(1, 1000)
                self._snap = [VideoReformatter(), ctx, 0]
            ref, ctx, pts = self._snap
            img = ref.reformat(frame, width=w, height=h, format='yuvj420p', interpolation='BILINEAR')
            img.time_base, img.pts = ctx.time_base, pts
            self._snap[2] += 1
            return b''.join(bytes(pk) for pk in ctx.encode(img)) or None

    def clear(self):
        """No live picture any more: never serve the last frame as if it were live."""
        with self._lock:
            self._pending = None
            self.last_frame = None
            if self.jpeg is not None:
                self.jpeg, self.mono = None, None
                self.seq += 1
                self._times.clear()
            self._out.notify_all()

    def stop(self):
        with self._lock:
            self._stop = True
            self._work.notify_all()
            self._out.notify_all()
        self._thread.join(timeout=2)

    def latest(self):
        with self._lock:
            return self.seq, self.jpeg

    def wait_newer(self, seq, timeout):
        with self._lock:
            self._out.wait_for(lambda: self.seq != seq or self._stop, timeout)
            return self.seq, self.jpeg

    def stats(self):
        with self._lock:
            now = time.monotonic()
            fps = 0.0
            if len(self._times) >= 2 and now - self._times[-1] < 2:
                fps = (len(self._times) - 1) / max(self._times[-1] - self._times[0], 1e-3)
            age = (time.monotonic_ns() - self.mono) / 1e6 if self.mono is not None else None
            return {'fps': round(fps, 1), 'age_ms': None if age is None else round(age),
                    'width': self.width, 'height': self.height, 'seq': self.seq, 'errors': self.errors}

    def _run(self):
        next_at = 0.0
        while True:
            with self._lock:
                while self._pending is None and not self._stop:
                    self._work.wait(0.5)
                if self._stop:
                    return
            delay = next_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            with self._lock:
                frame, self._pending = self._pending, None
                if self._stop:
                    return
            if frame is None:
                continue
            next_at = time.monotonic() + self.period
            try:
                jpeg, w, h = self._encode(frame)
            except Exception as e:
                self.errors += 1
                self._ctx = None              # start the next frame with a fresh encoder
                key = type(e).__name__ + str(e)[:80]
                if key not in self._logged_errors and len(self._logged_errors) < 20:
                    self._logged_errors.add(key)
                    log.warning('preview %s: skipped a frame (%s %dx%d): %s; further errors like this are '
                                'not logged', self.name, getattr(frame.format, 'name', '?'), frame.width,
                                frame.height, _short(e))
                continue
            with self._lock:
                self.jpeg, self.width, self.height = jpeg, w, h
                self.mono = time.monotonic_ns()
                self.seq += 1
                self._times.append(time.monotonic())
                self._out.notify_all()

    def _encode(self, frame):
        import av
        from av.video.reformatter import VideoReformatter
        if self._reformatter is None:
            self._reformatter = VideoReformatter()
        scale = min(1.0, self.max_side / max(frame.width, frame.height))
        w = max(2, int(frame.width * scale) // 2 * 2)
        h = max(2, int(frame.height * scale) // 2 * 2)
        # Whatever comes in (H.265 Main 10 is yuv420p10le) leaves as 8-bit full-range 4:2:0 at preview size.
        small = self._reformatter.reformat(frame, width=w, height=h, format='yuvj420p', interpolation='BILINEAR')
        if self._ctx is None or (self._ctx.width, self._ctx.height) != (w, h):
            ctx = av.CodecContext.create('mjpeg', 'w')
            ctx.width, ctx.height, ctx.pix_fmt = w, h, 'yuvj420p'
            ctx.time_base = Fraction(1, 1000)
            self._ctx = ctx
        # Decoded RTP frames keep the stream's 1/90000 time base. PyAV would rescale our counter into the
        # encoder's time base, repeating pts values (90 frames per step), and FFmpeg rejects a repeated pts
        # with EINVAL: that was "1 preview frame every 8 s" on a real phone. Use the encoder's time base.
        small.time_base = self._ctx.time_base
        small.pts = self._pts
        self._pts += 1
        data = b''.join(bytes(p) for p in self._ctx.encode(small))
        if not data:
            raise ValueError('the JPEG encoder returned nothing')
        return data, w, h


# ---- fake phone (demo mode and tests) ----------------------------------------------------

_FONT = {
    '0': '01110 10001 10011 10101 11001 10001 01110', '1': '00100 01100 00100 00100 00100 00100 01110',
    '2': '01110 10001 00001 00010 00100 01000 11111', '3': '11110 00001 00001 01110 00001 00001 11110',
    '4': '00010 00110 01010 10010 11111 00010 00010', '5': '11111 10000 11110 00001 00001 10001 01110',
    '6': '00110 01000 10000 11110 10001 10001 01110', '7': '11111 00001 00010 00100 01000 01000 01000',
    '8': '01110 10001 10001 01110 10001 10001 01110', '9': '01110 10001 10001 01111 00001 00010 01100',
    ':': '00000 01100 01100 00000 01100 01100 00000', '.': '00000 00000 00000 00000 00000 01100 01100',
    '_': '00000 00000 00000 00000 00000 00000 11111', '-': '00000 00000 00000 11111 00000 00000 00000',
    'A': '01110 10001 10001 11111 10001 10001 10001', 'B': '11110 10001 10001 11110 10001 10001 11110',
    'C': '01110 10001 10000 10000 10000 10001 01110', 'D': '11100 10010 10001 10001 10001 10010 11100',
    'E': '11111 10000 10000 11110 10000 10000 11111', 'I': '01110 00100 00100 00100 00100 00100 01110',
    'M': '10001 11011 10101 10101 10001 10001 10001', 'O': '01110 10001 10001 10001 10001 10001 01110',
    'P': '11110 10001 10001 11110 10000 10000 10000', 'R': '11110 10001 10001 11110 10100 10010 10001',
    'T': '11111 00100 00100 00100 00100 00100 00100', 'N': '10001 11001 10101 10011 10001 10001 10001',
    'S': '01111 10000 10000 01110 00001 00001 11110', 'L': '10000 10000 10000 10000 10000 10000 11111',
    'H': '10001 10001 10001 11111 10001 10001 10001', 'G': '01110 10001 10000 10111 10001 10001 01111',
}


# Clips the simulated phones "recorded": host -> {name: {'size', 'mtime', 'birth'}}. transfers.FakeBackend reads
# these in --demo, so Wi-Fi transfer can be shown without phones.
FAKE_PHONE_CLIPS = {}
FAKE_CLIP_BYTES_PER_S = 400_000      # small demo clips: about 12 MB for a 30 s take


class FakeCameraSession:
    """A simulated phone with CameraSession's surface (connect, start_preview, start/stop_recording,
    set_slate, identify, close, props, on_* callbacks): no network. Frames are a test pattern (needs av
    and numpy; without them the fake still works, just without a picture). `calls` records every
    command with its monotonic time, for tests."""

    def __init__(self, host, port, password, *, name='Demo iPhone', model='iPhone (simulated)', letter='A',
                 expected_password='demo', tint=(252, 165, 10), width=3840, height=2160, fps=(30, 1),
                 battery=0.86, free_bytes=118e9, total_bytes=256e9, bitrate_bps=60e6, connect_delay=0.3,
                 start_latency=0.18, stop_latency=0.12, start_status='START_RECORDING_STATUS_OKAY',
                 stop_status='STOP_RECORDING_STATUS_OKAY', slate_status='WRITE_PROPERTY_STATUS_OK',
                 records_on_failed_start=False, frames=True, frame_fps=15, frame_size=(640, 360)):
        self.host, self.port, self.password = host, port, password
        self.name, self.model, self.letter, self.expected_password = name, model, letter, expected_password
        self.tint, self.frame_fps, self.frame_size, self.frames = tint, frame_fps, frame_size, frames
        self.start_latency, self.stop_latency = start_latency, stop_latency
        self.start_status, self.stop_status, self.slate_status = start_status, stop_status, slate_status
        self.records_on_failed_start = records_on_failed_start
        self.connect_delay, self.bitrate_bps = connect_delay, bitrate_bps
        self.on_state = lambda s, d='': None
        self.on_property = lambda n, v: None
        self.on_video = lambda f: None
        self.on_audio = lambda f: None
        self.on_event = lambda k, m: None
        self.remote_info = {}
        self.props = {}
        self.state = 'idle'
        self.preview_active = False
        self.stats = {'video_frames': 0, 'width': 0, 'height': 0, 'fps': 0.0}
        self.extra_channels = []
        self.calls = []
        self.closed_clean = None
        self._rec_cmd = None
        self._tasks = []
        self._closing = False
        self._rec_t0 = None
        self._battery, self._free, self._total = battery, float(free_bytes), float(total_bytes)
        self._res, self._fps = (width, height), fps
        self._base = None

    # -- helpers
    def _call(self, name, detail=''):
        self.calls.append((name, time.monotonic_ns(), detail))

    def _set_state(self, s, detail=''):
        self.state = s
        self.on_state(s, detail)

    def _store(self, field, value):
        self.props[field] = value
        self.on_property(field, value)

    def _storage(self):
        runtime = int(self._free * 8 / self.bitrate_bps)
        return SimpleNamespace(storage_device=SimpleNamespace(
            name='iPhone', is_internal=True, total_size_bytes=int(self._total), free_size_bytes=int(self._free),
            runtime_secs=runtime))

    def _rec_state(self, recording, duration_s=None):
        now = time.time()
        fps = self._fps[0] / self._fps[1]
        tc = SimpleNamespace(seconds=int(now), frame_count=int((now % 1) * fps))
        dur = None
        if duration_s is not None:
            dur = SimpleNamespace(seconds=int(duration_s), frame_count=int((duration_s % 1) * fps))
        return SimpleNamespace(is_recording=recording, is_writing_to_storage=recording, timecode_mode=1,
                               system_timecode=tc, recorded_duration=dur, is_recording_paused=False)

    def _check_open(self):
        if self._closing:
            raise ConnectionError('session closed')

    # -- CameraSession surface
    async def connect(self, timeout=20, busy_retry_secs=40):
        self._check_open()
        self._call('connect')
        self._set_state('connecting', f'{self.host}:{self.port}')
        await asyncio.sleep(self.connect_delay)
        self._check_open()
        if self.password != self.expected_password:
            raise PermissionError('wrong password')
        self.remote_info = {'device_name': self.name, 'model_name': self.model}
        w, h = self._res
        self._store('battery', SimpleNamespace(available_percentage=self._battery))
        self._store('active_storage', self._storage())
        self._store('recording_format', SimpleNamespace(width=w, height=h, color_space=0, is_open_gate=False))
        self._store('cam_framerate', SimpleNamespace(playback_frame_rate=SimpleNamespace(num=self._fps[0],
                                                                                         den=self._fps[1])))
        self._store('slate', SimpleNamespace(scene='1', take=1, reel=1))
        self._store('recording_state', self._rec_state(False))
        self._tasks.append(asyncio.ensure_future(self._tick()))
        self._set_state('connected', self.name)

    async def start_preview(self, fps=None, audio_channels=2):
        self._call('start_preview')
        if self.frames and not any(getattr(t, '_mde_frames', False) for t in self._tasks):
            t = asyncio.ensure_future(self._frame_loop())
            t._mde_frames = True
            self._tasks.append(t)
        self.preview_active = True
        self._set_state('previewing', '')
        return True

    async def stop_preview(self):
        self.preview_active = False

    async def start_recording(self, dim_screen=False, source=''):
        if self._rec_cmd is not None:
            return 'IGNORED_PENDING'
        rs = self.props.get('recording_state')
        if rs is not None and rs.is_recording:
            return 'IGNORED_RECORDING'
        self._rec_cmd = 'start'
        self._call('start_recording', source)
        try:
            await asyncio.sleep(self.start_latency)
        finally:
            self._rec_cmd = None
        if self.start_status.endswith('OKAY') or self.records_on_failed_start:
            self._rec_t0 = time.monotonic()
            self._store('recording_state', self._rec_state(True))
        return self.start_status

    async def stop_recording(self, source=''):
        if self._rec_cmd is not None:
            return 'IGNORED_PENDING'
        self._rec_cmd = 'stop'
        self._call('stop_recording', source)
        try:
            await asyncio.sleep(self.stop_latency)
        finally:
            self._rec_cmd = None
        if self.stop_status.endswith('OKAY'):
            dur = time.monotonic() - self._rec_t0 if self._rec_t0 else 0.0
            self._rec_t0 = None
            self._store('recording_state', self._rec_state(False, dur))
            clips = FAKE_PHONE_CLIPS.setdefault(self.host, {})
            now = time.time()
            name = f"{self.letter}001_{datetime.fromtimestamp(now - dur).strftime('%m%d%H%M')}_C{len(clips) + 1:03d}.mov"
            clips[name] = {'size': max(1, int(dur * FAKE_CLIP_BYTES_PER_S)), 'mtime': now, 'birth': now - dur}
        return self.stop_status

    async def set_slate(self, **fields):
        self._call('set_slate', fields.get('scene', ''))
        await asyncio.sleep(0.03)
        if self.slate_status.endswith('_OK'):
            cur = self.props.get('slate') or SimpleNamespace(scene='', take=1, reel=1)
            self._store('slate', SimpleNamespace(**{**vars(cur), **fields}))
        return self.slate_status

    async def identify(self):
        self._call('identify')
        return 'OK'

    async def close(self, clean=True):
        if self._closing:
            return
        self._closing = True
        self._call('close', 'clean' if clean else 'unclean')
        self.closed_clean = clean
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await asyncio.sleep(0.05)   # the real one waits for the phone; keep it async
        self.preview_active = False
        self._set_state('disconnected', '')

    def drop(self):
        """Test helper: the link dies (like a Wi-Fi drop); the manager should reconnect."""
        self._set_state('disconnected', 'link lost')

    # -- simulation
    async def _tick(self):
        n = 0
        while True:
            await asyncio.sleep(1.0)
            n += 1
            self._battery = max(0.01, self._battery - (0.00015 if self._rec_t0 else 0.00003))
            if self._rec_t0:
                self._free = max(0.0, self._free - self.bitrate_bps / 8)
            if n % 5 == 0:
                self._store('battery', SimpleNamespace(available_percentage=self._battery))
                self._store('active_storage', self._storage())

    async def _frame_loop(self):
        try:
            import av
            import numpy as np
        except ImportError:
            return
        period = 1.0 / self.frame_fps
        t0 = time.monotonic()
        while True:
            img = self._pattern(np, time.monotonic() - t0)
            frame = av.VideoFrame.from_ndarray(img, format='rgb24')
            # like aiortc's decoded RTP frames: 90 kHz clock (the real preview path broke on exactly this)
            frame.time_base = Fraction(1, 90000)
            frame.pts = int((time.monotonic() - t0) * 90000)
            self.stats['video_frames'] += 1
            self.stats['width'], self.stats['height'] = frame.width, frame.height
            self.on_video(frame)
            await asyncio.sleep(period)

    def _text(self, np, img, text, x, y, scale, color):
        for ch in text.upper():
            glyph = _FONT.get(ch)
            if glyph:
                bits = np.array([[c == '1' for c in row] for row in glyph.split()], dtype=bool)
                mask = np.kron(bits, np.ones((scale, scale), dtype=bool))
                h, w = mask.shape
                region = img[y:y + h, x:x + w]
                region[mask[:region.shape[0], :region.shape[1]]] = color
            x += 6 * scale

    def _pattern(self, np, t):
        w, h = self.frame_size
        if self._base is None:
            base = np.zeros((h, w, 3), np.uint8)
            ramp = np.linspace(14, 34, h, dtype=np.float32)[:, None]
            for c, k in enumerate((1.0, 1.05, 1.25)):
                base[:, :, c] = (ramp * k).astype(np.uint8)
            bars = [(191, 191, 191), (191, 191, 0), (0, 191, 191), (0, 191, 0), (191, 0, 191), (191, 0, 0),
                    (0, 0, 191)]
            bw = w // len(bars)
            for i, col in enumerate(bars):
                base[: h // 7, i * bw:(i + 1) * bw] = col
            base[h - 10:, :] = self.tint
            self._text(np, base, f'CAM {self.letter}', 24, h // 7 + 24, 6, self.tint)
            self._base = base
        img = self._base.copy()
        x = int(t * 90) % (w - 12)
        img[h // 7:h - 10, x:x + 6] = (230, 230, 230)
        now = datetime.now()
        self._text(np, img, now.strftime('%H:%M:%S.') + str(now.microsecond // 100000), 24, h // 2 + 10, 5,
                   (235, 235, 235))
        slate = self.props.get('slate')
        if slate is not None and getattr(slate, 'scene', ''):
            self._text(np, img, f'SCENE {slate.scene}'[:26], 24, h - 54, 3, (160, 170, 190))
        rs = self.props.get('recording_state')
        if rs is not None and rs.is_recording:
            red = (230, 60, 60)
            img[:6], img[-6:], img[:, :6], img[:, -6:] = red, red, red, red
            el = time.monotonic() - self._rec_t0 if self._rec_t0 else 0
            text = f'REC {int(el // 60):02d}:{int(el % 60):02d}'
            self._text(np, img, text, w - 6 * 4 * len(text) - 20, h // 7 + 24, 4, red)
        return img


def demo_profiles():
    """Three simulated phones: A and B assigned and connected, C discovered but needing a password ('demo')."""
    return [
        ('demo-a', 'Demo iPhone A', dict(letter='A', model='iPhone 15 Pro (simulated)', tint=(252, 165, 10),
                                         battery=0.86, free_bytes=118e9, start_latency=0.21, stop_latency=0.13)),
        ('demo-b', 'Demo iPhone B', dict(letter='B', model='iPhone 14 (simulated)', tint=(76, 201, 240),
                                         battery=0.64, free_bytes=41e9, width=1920, height=1080, fps=(30000, 1001),
                                         start_latency=0.16, stop_latency=0.11)),
        ('demo-c', 'Demo iPad', dict(letter='C', model='iPad (simulated)', tint=(167, 139, 250),
                                     battery=0.31, free_bytes=12e9)),
    ]


# ---- the manager -------------------------------------------------------------------------

class _DiscoveryLog(logging.Handler):
    """zeroconf logs socket errors (e.g. '[Errno 65] No route to host') instead of raising: keep the
    latest one for the dashboard."""

    def __init__(self, manager):
        super().__init__(logging.WARNING)
        self.manager = manager

    def emit(self, record):
        try:
            self.manager._discovery_problem(record.getMessage())
        except Exception:
            pass


class CameraManager:
    """Every phone's session on one asyncio thread, discovery, slot assignment, record commands.

    Thread-safe entry points (for HTTP threads): snapshot, connect, disconnect, identify,
    forget_password, add_manual, remove, assign, set_enabled, readiness, slot_details,
    start_recording, stop_recording, recording_slots, preview, close.

    listener(slot, key, event, label, extra) is called on the camera thread for recording-state
    changes, link changes, phone error events and command results (slot is None for unassigned phones).
    """

    def __init__(self, *, demo=False, cineremote_root=None, config_path=None, passwords=None,
                 session_factory=None, discovery=True, preview_fps=12.0, preview_size=640, debug_dir=None,
                 controller_name=None, listener=None, demo_profiles_=None):
        self.demo = demo
        self.cineremote_root = cineremote_root
        self.config = SlotConfig(None if demo and config_path is None else config_path)
        self.passwords = passwords if passwords is not None else (MemoryPasswords() if demo else None)
        self._factory_override = session_factory
        self.discovery_enabled = discovery and not demo
        self.preview_fps, self.preview_size = preview_fps, preview_size
        self.debug_dir = Path(debug_dir) if debug_dir else None
        self.listener = listener
        host = socket.gethostname().split('.')[0]
        self.controller_name = controller_name or f'MDE Capture ({host})'
        self.controller_id = uuid.uuid5(uuid.NAMESPACE_DNS, 'mde-capture-' + self.controller_name)
        self.lib, self.error = None, None
        self.available = False
        self.loading = True
        self.handles = {}
        self.lock = threading.RLock()
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name='cameras-asyncio', daemon=True)
        self._closing = self._closed = False
        self._azc = self._browser = None
        self._zc_log = None
        self.discovery = {'state': 'off', 'error': None, 'since_mono': time.monotonic()}
        self._demo_profiles = demo_profiles_
        self._started = False

    # -- loop plumbing
    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _run(self, coro, timeout=10.0):
        return self._submit(coro).result(timeout)

    def start(self):
        if self._started:
            return
        self._started = True
        self._thread.start()
        self._submit(self._startup())

    async def _startup(self):
        try:
            if self.passwords is None:
                self.passwords = await self.loop.run_in_executor(None, default_passwords)
            if self._factory_override is None and not self.demo:
                lib, err = await self.loop.run_in_executor(None, load_cineremote, self.cineremote_root)
                self.lib, self.error = lib, err
                if err:
                    log.warning('%s', err)
            self.available = self.error is None
            if self.demo:
                for key, name, kw in (self._demo_profiles or demo_profiles()):
                    h = self._add_handle(CamHandle(key, f'demo-{key[-1]}', 0, name, demo=kw))
                    h.model = kw.get('model')
                    if key in ('demo-a', 'demo-b'):
                        self.passwords.set(key, name, 'demo')
                for slot, key in zip(SLOTS, ('demo-a', 'demo-b')):
                    if not self.config.slots[slot]['key'] and not self.config.slots[slot]['name']:
                        h = self.handles.get(key)
                        if h is not None:
                            self.config.slots[slot].update(key=h.key, name=h.name)
            for m in list(self.config.manual):
                self._add_handle(CamHandle(f"manual-{m['host']}:{m['port']}", m['host'], m['port'], m['host'],
                                           manual=True))
            if self.available and self.discovery_enabled:
                await self._start_discovery()
            for h in list(self.handles.values()):
                await self._after_seen(h)
        except Exception as e:
            self.available, self.error = False, f'camera startup failed: {_short(e)}'
            log.exception('startup failed')
        finally:
            self.loading = False

    # -- handles
    def _add_handle(self, h):
        with self.lock:
            existing = self.handles.get(h.key)
            if existing is not None:
                return existing
            h.encoder = PreviewEncoder(h.key, self.preview_fps, self.preview_size)
            self.handles[h.key] = h
        if self.debug_dir is not None and h.demo is None:
            h.debug_log = self._debug_logger(h)
        return h

    def _debug_logger(self, h):
        safe = re.sub(r'[^A-Za-z0-9_.-]+', '_', h.key)[:60]
        logger = logging.getLogger(f'mde.cameras.debug.{safe}')
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        if not logger.handlers:
            try:
                self.debug_dir.mkdir(parents=True, exist_ok=True)
                fh = logging.FileHandler(self.debug_dir / f'camera_{safe}.log', encoding='utf-8')
                fh.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
                logger.addHandler(fh)
            except OSError as e:
                log.warning('cannot open the debug log for %s: %s', h.key, e)
                return None
        logger.debug('--- %s (%s:%s) ---', h.name, h.host, h.port)
        return logger

    def _resolve(self, slot):
        cfg = self.config.slots[slot]
        with self.lock:
            if cfg['key'] and cfg['key'] in self.handles:
                return self.handles[cfg['key']]
            if cfg['name']:
                same = [h for h in self.handles.values() if h.name == cfg['name']]
                same.sort(key=lambda h: h.session is None)
                return same[0] if same else None
        return None

    def find(self, key=None, name=None):
        """The phone entry with this key, else the one with this name (prefer a connected one)."""
        with self.lock:
            if key and key in self.handles:
                return self.handles[key]
            same = [h for h in self.handles.values() if name and h.name == name]
        same.sort(key=lambda h: h.session is None)
        return same[0] if same else None

    def _slot_of(self, h):
        for slot in SLOTS:
            if self._resolve(slot) is h:
                return slot
        return None

    def _emit(self, h, event, label='', **extra):
        if self.listener is None:
            return
        try:
            self.listener(self._slot_of(h), h.key, event, label, extra)
        except Exception:
            log.exception('listener failed for %s', event)

    def _set_state(self, h, state, detail=''):
        h.state, h.detail = state, detail

    # -- discovery
    async def _start_discovery(self):
        try:
            from zeroconf import ServiceStateChange
            from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf
        except ImportError as e:
            self.discovery.update(state='error', error=f'zeroconf missing ({e}); run setup.sh')
            return
        self._zc_log = _DiscoveryLog(self)
        logging.getLogger('zeroconf').addHandler(self._zc_log)
        try:
            self._azc = AsyncZeroconf()
        except OSError as e:
            self.discovery.update(state='error', error=f'Bonjour unavailable: {e}')
            log.warning('Bonjour unavailable: %s', e)
            return
        loop = self.loop

        def on_change(zeroconf, service_type, name, state_change):
            if state_change is ServiceStateChange.Removed:
                loop.call_soon_threadsafe(self._on_lost, camera_key(name), name)
            else:
                loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._resolve_service(service_type, name)))

        self._browser = AsyncServiceBrowser(self._azc.zeroconf, [SERVICE], handlers=[on_change])
        self.discovery.update(state='browsing', error=None, since_mono=time.monotonic())
        log.info('looking for phones (Bonjour %s)', SERVICE)

    def _discovery_problem(self, message):
        message = ' '.join(str(message).split())[:300]
        self.discovery['error'] = message
        self.discovery['error_mono'] = time.monotonic()

    async def _resolve_service(self, service_type, name):
        from zeroconf.asyncio import AsyncServiceInfo
        info = AsyncServiceInfo(service_type, name)
        try:
            ok = await info.async_request(self._azc.zeroconf, 3000)
        except Exception as e:
            self._discovery_problem(f'resolving {name}: {_short(e)}')
            return
        if not ok:
            return
        addrs = [a for a in info.parsed_addresses() if ':' not in a] or info.parsed_addresses()
        if not addrs:
            return
        props = {}
        for k, v in (info.properties or {}).items():
            try:
                props[k.decode()] = v.decode() if v else ''
            except (AttributeError, UnicodeDecodeError):
                continue
        await self._on_discovered(camera_key(name), name, addrs[0], info.port or DEFAULT_PORT, props)

    async def _on_discovered(self, key, instance, host, port, props):
        name = props.get('name') or props.get('model_name') or host
        with self.lock:
            h = self.handles.get(key)
            if h is None:
                h = self._add_handle(CamHandle(key, host, port, name))
                log.info('found %s at %s:%s', name, host, port)
            else:
                h.host, h.port = host, port
                if not h.session:
                    h.name = name
            h.model = props.get('model_name') or h.model
            h.slate_name = props.get('slate_name') or None
            h.instances.add(instance)
            h.discovered = True
        await self._after_seen(h)

    def _on_lost(self, key, instance):
        h = self.handles.get(key)
        if h is not None:
            h.instances.discard(instance)
            h.discovered = bool(h.instances)

    async def _after_seen(self, h):
        """A phone appeared: look up its saved password; reconnect it if it is assigned to a slot (or it
        was connected before and dropped off the network)."""
        if self.passwords is not None and not h.has_password:
            try:
                h.has_password = bool(await self.loop.run_in_executor(None, self.passwords.get, h.key, h.name))
            except Exception:
                h.has_password = False
        if h.want_connected and (h.task is None or h.task.done()):
            self._start_task(h)
        elif (not h.autoconnect_tried and not h.user_disconnected and h.has_password
              and self._slot_of(h) is not None and self._can_connect(h) and self._conflict(h) is None):
            h.autoconnect_tried = True
            h.want_connected = True
            self._start_task(h)

    def _can_connect(self, h):
        return self.available or h.demo is not None or self._factory_override is not None

    def _conflict(self, h):
        """Another entry (e.g. added by IP and also found by Bonjour) already holds a session to this phone:
        a second controller would make the phone drop or wedge the first."""
        with self.lock:
            return next((o for o in self.handles.values() if o is not h and o.session is not None
                         and o.demo is None and (o.host, o.port) == (h.host, h.port)), None)

    # -- sessions
    def _make_session(self, h, password):
        if self._factory_override is not None:
            return self._factory_override(h, password)
        if h.demo is not None:
            return FakeCameraSession(h.host, h.port, password, name=h.name, **h.demo)
        return self.lib.CameraSession(h.host, h.port, password, self.controller_name, self.controller_id,
                                      debug_log=h.debug_log)

    def _start_task(self, h):
        if h.task is None or h.task.done():
            h.task = asyncio.ensure_future(self._connect_task(h))

    async def _connect_task(self, h):
        try:
            await self._connect_loop(h)
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception('connect loop for %s failed', h.name)
        finally:
            s = h.session
            if s is not None:
                try:
                    await asyncio.shield(s.close())
                except Exception:
                    pass
                h.session = None
            if h.encoder is not None:
                h.encoder.clear()
            if h.state != 'needs_password':
                self._set_state(h, 'idle', '')

    async def _connect_loop(self, h):
        backoff = 2.0
        while h.want_connected and not self._closing:
            password = h.password
            if password is None and self.passwords is not None:
                try:
                    password = await self.loop.run_in_executor(None, self.passwords.get, h.key, h.name)
                except Exception as e:
                    log.warning('cannot read the Keychain: %s', _short(e))
                h.password_from_store = password is not None
            if password is None:
                h.want_connected = False
                self._set_state(h, 'needs_password', 'enter the Remote Camera password set on the phone')
                return
            s = self._make_session(h, password)
            s.on_state = lambda st, d='', s=s: self._on_session_state(h, s, st, d)
            s.on_property = lambda f, v, s=s: self._on_property(h, s, f, v)
            s.on_event = lambda k, m, s=s: self._on_event(h, s, k, m)
            s.on_video = h.encoder.submit
            s.on_audio = lambda f: None
            h.session = s
            h.disconnect_reason = None
            started = time.monotonic()
            try:
                await s.connect()
                if not h.want_connected:
                    break
                h.password, h.error, h.problem, h.logged_problem = password, None, None, None
                if h.remember and not h.password_from_store and self.passwords is not None:
                    await self._save_password(h, password)
                ok = await s.start_preview()
                if not ok and h.want_connected:
                    log.warning('%s: no video after StartPreview, asking again', h.name)
                    ok = await s.start_preview()
                if not ok and h.want_connected:
                    # e.g. the phone still streams to a previous controller: reconnect rather than sit blind
                    raise ConnectionError('the phone did not start the preview video')
                if not h.want_connected:
                    break
                while s.state not in ('disconnected', 'error') and h.want_connected and not self._closing:
                    await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                msg = str(e) or type(e).__name__
                if 'wrong password' in msg.lower():
                    h.want_connected, h.password = False, None
                    h.error = 'wrong password'
                    if h.password_from_store and self.passwords is not None:
                        await self.loop.run_in_executor(None, self.passwords.delete, h.key, h.name)
                        h.has_password = False
                    self._set_state(h, 'needs_password', 'wrong password: enter it again')
                    log.warning('%s: wrong password', h.name)
                else:
                    self._problem(h, msg)
            try:
                await s.close()
            except Exception:
                pass
            h.session = None
            h.encoder.clear()
            if h.want_connected and not self._closing:
                if time.monotonic() - started > 30:
                    backoff = 2.0
                self._set_state(h, 'reconnecting', f'retrying in {backoff:.0f} s')
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 15.0)

    async def _save_password(self, h, password):
        try:
            await self.loop.run_in_executor(None, self.passwords.set, h.key, h.name, password)
            h.has_password, h.password_from_store = True, True
        except Exception as e:
            log.warning('could not save the password for %s in the Keychain: %s', h.name, _short(e))

    def _problem(self, h, text):
        """Record why connecting fails; log it only when it changes (not on every retry)."""
        kind, message = explain_connect_error(text, h.host)
        h.problem, h.error = kind, message
        if (kind, message) != h.logged_problem:
            h.logged_problem = (kind, message)
            log.warning('%s: %s%s', h.name, message, f' ({text})' if kind != 'error' and text else '')

    def _on_session_state(self, h, s, st, detail):
        if h.session is not s:
            return
        prev = h.state
        if st == 'connecting':
            m = re.fullmatch(r'waiting for camera \((\w+)\)', detail or '')
            if m:                         # CameraSession retrying inside connect(): say why, not the class name
                self._problem(h, m.group(1))
                detail = 'retrying'
            self._set_state(h, 'connecting', detail)
        elif st in ('connected', 'previewing'):
            self._set_state(h, st, '')
            device = (s.remote_info or {}).get('device_name')
            if device and (h.manual or h.name == h.host):
                h.name = device
            if prev not in ('connected', 'previewing'):
                log.info('%s connected (%s:%s)', h.name, h.host, h.port)
                self._emit(h, 'camera_connected', f'{h.name} {h.host}:{h.port}')
        elif st == 'disconnected':
            detail = h.disconnect_reason or detail
            if prev in ('connected', 'previewing'):
                log.info('%s disconnected%s', h.name, f' ({detail})' if detail else '')
                self._emit(h, 'camera_disconnected', detail or 'link closed')
            if prev != 'needs_password':
                self._set_state(h, 'reconnecting' if h.want_connected and not self._closing else 'idle', detail)
        elif st == 'error':
            h.error = detail or 'error'

    def _on_property(self, h, s, field, value):
        if field != 'recording_state' or h.session is not s:
            return
        now = (bool(value.is_recording), bool(value.is_writing_to_storage))
        prev = h.last_rec
        h.last_rec = now
        if now[0] and not (prev and prev[0]):
            h.rec_seen_mono = time.monotonic()
        elif not now[0]:
            h.rec_seen_mono = None
        if prev == now or (prev is None and not now[0]):
            return
        fr = frame_rate(s.props)
        fps = fr['fps'] if fr else 30.0
        extra = {'recording': now[0], 'writing': now[1]}
        if now[0]:
            tc = value.system_timecode
            label = 'recording' + (', writing to storage' if now[1] else '')
            if tc is not None and tc.seconds:
                extra['system_timecode'] = {'seconds': int(tc.seconds), 'frame_count': int(tc.frame_count)}
                extra['phone_start_unix_s'] = round(_tc_seconds(tc, fps), 4)
                label += f'; phone start {datetime.fromtimestamp(extra["phone_start_unix_s"]).strftime("%H:%M:%S.%f")[:-4]}'
        else:
            label = 'idle'
            if _has(value, 'recorded_duration') and value.recorded_duration is not None:
                d = round(_tc_seconds(value.recorded_duration, fps), 3)
                extra['recorded_duration_s'] = d
                label += f', clip {d:.2f} s'
        self._emit(h, 'camera_recording', label, **extra)

    def _on_event(self, h, s, kind, msg):
        if h.session is not s:
            return
        if kind == 'error_event':
            code = getattr(msg, 'error_type', None)
            name = str(code)
            if self.lib is not None and code is not None:
                try:
                    name = self.lib.pm.enum_name('ErrorEventType', code)
                except Exception:
                    pass
            log.warning('%s reports %s', h.name, name)
            self._emit(h, 'camera_error', name)
        elif kind == 'disconnect_event':
            h.disconnect_reason = 'the phone ended the session (camera app closed or in the background?)'
        elif kind == 'frames_dropped_event':
            self._emit(h, 'camera_frames_dropped', str(msg).replace('\n', ' ')[:120])

    # -- snapshots (any thread)
    def _ready(self, h):
        """(ready, reason): connected, recording state known, idle, no record command pending."""
        s = h.session
        if not self._can_connect(h):
            return False, self.error or 'camera control unavailable'
        if s is None or h.state not in ('connected', 'previewing'):
            what = {'needs_password': 'needs its password', 'connecting': 'still connecting',
                    'reconnecting': 'reconnecting', 'idle': 'not connected'}.get(h.state, h.state)
            return False, what + (f' ({h.error})' if h.error and h.state != 'needs_password' else '')
        rs = s.props.get('recording_state')
        if rs is None:
            return False, 'no recording state from the phone yet'
        if rs.is_recording:
            return False, 'already recording'
        if getattr(s, '_rec_cmd', None):
            return False, 'a record command is still waiting for its answer'
        return True, None

    def _camera_dict(self, h, slot_of):
        s = h.session
        props = s.props if s is not None else {}
        bat = props.get('battery')
        st = props.get('active_storage')
        storage = None
        if st is not None:
            sd = st.storage_device
            storage = {'name': sd.name, 'free_bytes': int(sd.free_size_bytes), 'total_bytes': int(sd.total_size_bytes),
                       'runtime_s': int(sd.runtime_secs)}
        fr = frame_rate(props)
        rs = props.get('recording_state')
        recording = bool(rs and rs.is_recording)
        elapsed = last_clip = None
        fps = fr['fps'] if fr else 30.0
        if recording:
            elapsed = 0.0
            if rs.system_timecode is not None and rs.system_timecode.seconds:
                el = time.time() - _tc_seconds(rs.system_timecode, fps)
                if -2 <= el < 86400:
                    elapsed = max(0.0, el)
                elif h.rec_seen_mono:
                    elapsed = time.monotonic() - h.rec_seen_mono
            elif h.rec_seen_mono:
                elapsed = time.monotonic() - h.rec_seen_mono
            elapsed = round(elapsed, 2)
        elif rs is not None and _has(rs, 'recorded_duration') and rs.recorded_duration is not None:
            last_clip = round(_tc_seconds(rs.recorded_duration, fps), 2)
        slate = props.get('slate')
        ready, why = self._ready(h)
        return {
            'key': h.key, 'name': h.name, 'model': h.model, 'host': h.host, 'port': h.port,
            'manual': h.manual, 'demo': h.demo is not None, 'discovered': h.discovered, 'slot': slot_of.get(h.key),
            'state': h.state, 'detail': h.detail, 'error': h.error, 'problem': h.problem,
            'has_password': bool(h.has_password or h.password), 'want_connected': h.want_connected,
            'ready': ready, 'not_ready_reason': why,
            'battery_pct': None if bat is None else round(bat.available_percentage * 100, 1),
            'storage': storage, 'format': recording_format(props),
            'fps': fr['fps'] if fr else None, 'fps_text': fr['text'] if fr else None,
            'recording': recording, 'writing': bool(rs and rs.is_writing_to_storage),
            'rec_elapsed_s': elapsed, 'last_clip_s': last_clip,
            'slate_scene': getattr(slate, 'scene', None) if slate is not None else None,
            'pending_command': getattr(s, '_rec_cmd', None) if s is not None else None,
            'preview': h.encoder.stats() if h.encoder else {'fps': 0, 'age_ms': None, 'width': 0, 'height': 0, 'seq': 0},
            'extra_channels': [dict(c) for c in getattr(s, 'extra_channels', [])] if s is not None else [],
        }

    def snapshot(self):
        with self.lock:
            handles = list(self.handles.values())
        slots, slot_of = {}, {}
        for slot in SLOTS:
            cfg = self.config.slots[slot]
            h = self._resolve(slot)
            if h is not None:
                slot_of.setdefault(h.key, slot)
            slots[slot] = {'slot': slot, 'enabled': cfg['enabled'], 'assigned_name': cfg['name'],
                           'assigned_key': cfg['key'], 'key': h.key if h else None}
        disc = self.discovery
        found = sum(1 for h in handles if h.discovered)
        state = disc['state']
        cams = [self._camera_dict(h, slot_of) for h in handles]
        cams.sort(key=lambda c: (c['slot'] is None, c['slot'] or '', not c['discovered'] and not c['manual'],
                                 c['name'].casefold()))
        return {
            'available': self.available or self.demo, 'loading': self.loading, 'error': self.error,
            'demo': self.demo, 'controller_name': self.controller_name,
            'config_error': self.config.error,
            'remembers_passwords': bool(getattr(self.passwords, 'persistent', False)),
            'cineremote': ({'root': self.lib.root, 'version': self.lib.version} if self.lib else None),
            'discovery': {'state': state, 'error': disc.get('error'), 'found': found,
                          'since_s': round(time.monotonic() - disc['since_mono'], 1)},
            'slots': slots, 'list': cams,
        }

    def readiness(self):
        """{slot: (ok, reason)} for every slot; a disabled slot is always ok."""
        out = {}
        for slot in SLOTS:
            cfg = self.config.slots[slot]
            if not cfg['enabled']:
                out[slot] = (True, 'disabled')
                continue
            h = self._resolve(slot)
            if h is None:
                if not cfg['name'] and not cfg['key']:
                    out[slot] = (False, f"{slot}: no phone assigned (assign one, or untick 'Use in takes' "
                                        'for a take without it)')
                else:
                    out[slot] = (False, f"{slot}: {cfg['name'] or cfg['key']} not found on the network")
                continue
            ok, why = self._ready(h)
            out[slot] = (ok, None if ok else f'{slot} ({h.name}): {why}')
        return out

    def enabled_slots(self):
        return [s for s in SLOTS if self.config.slots[s]['enabled']]

    def slot_details(self, slot):
        """What take.json records about a slot's phone right now (None if no phone resolves)."""
        h = self._resolve(slot)
        if h is None:
            return None
        s = h.session
        props = s.props if s is not None else {}
        d = {'device': {'name': h.name, 'key': h.key, 'host': h.host, 'port': h.port, 'model': h.model,
                        'simulated': h.demo is not None},
             'connected': h.state in ('connected', 'previewing')}
        d['recording_format'] = recording_format(props)
        fr = frame_rate(props)
        d['frame_rate'] = {k: fr[k] for k in ('num', 'den', 'fps')} if fr else None
        bat = props.get('battery')
        d['battery_pct'] = None if bat is None else round(bat.available_percentage * 100, 1)
        st = props.get('active_storage')
        if st is not None:
            d['storage_free_bytes'] = int(st.storage_device.free_size_bytes)
            d['storage_runtime_s'] = int(st.storage_device.runtime_secs)
        rs = props.get('recording_state')
        d['recording'] = bool(rs and rs.is_recording)
        if rs is not None:
            fps = fr['fps'] if fr else 30.0
            if self.lib is not None:
                try:
                    d['timecode_mode'] = self.lib.pm.enum_name('TimeCodeMode', rs.timecode_mode)
                except Exception:
                    d['timecode_mode'] = str(rs.timecode_mode)
            if not rs.is_recording and _has(rs, 'recorded_duration') and rs.recorded_duration is not None:
                d['recorded_duration_s'] = round(_tc_seconds(rs.recorded_duration, fps), 3)
        slate = props.get('slate')
        d['slate_scene'] = getattr(slate, 'scene', None) if slate is not None else None
        zoom = props.get('cam_zoom')            # the 3D calibration wants to know which lens and zoom filmed
        d['zoom'] = round(float(zoom.zoom_factor), 3) if zoom is not None and getattr(zoom, 'zoom_factor', 0) else None
        lens = props.get('active_cam')
        d['lens'] = (getattr(lens, 'camera_id', None) or None) if lens is not None else None
        return d

    def recording_slots(self):
        """Slots whose phone reports recording right now."""
        out = []
        for slot in SLOTS:
            h = self._resolve(slot)
            rs = h.session.props.get('recording_state') if h is not None and h.session is not None else None
            if rs is not None and rs.is_recording:
                out.append(slot)
        return out

    def preview(self, slot_or_key):
        h = self._resolve(slot_or_key) if slot_or_key in SLOTS else self.handles.get(slot_or_key)
        return h.encoder if h is not None else None

    # -- commands from HTTP threads
    def connect(self, key, password=None, remember=True):
        """(ok, message, needs_password)."""
        return self._run(self._connect_cmd(key, password, remember), 10)

    async def _connect_cmd(self, key, password, remember):
        h = self.handles.get(key)
        if h is None:
            return False, 'unknown camera', False
        if not self._can_connect(h):
            return False, self.error or 'camera control unavailable', False
        other = self._conflict(h)
        if other is not None:
            return False, f'{h.host} is already connected as {other.name}', False
        if password:
            h.password, h.remember, h.password_from_store = password, bool(remember), False
        elif h.password is None:
            stored = None
            if self.passwords is not None:
                try:
                    stored = await self.loop.run_in_executor(None, self.passwords.get, h.key, h.name)
                except Exception:
                    stored = None
            if stored is None:
                self._set_state(h, 'needs_password', 'enter the Remote Camera password set on the phone')
                return False, f'Password needed for {h.name}', True
            h.password, h.password_from_store = stored, True
        h.user_disconnected = False
        h.want_connected = True
        h.error = None
        if h.state in ('idle', 'needs_password', 'error'):
            self._set_state(h, 'connecting', '')
        self._start_task(h)
        return True, f'Connecting to {h.name}', False

    def disconnect(self, key):
        return self._run(self._disconnect_cmd(key), 12)

    async def _disconnect_cmd(self, key):
        h = self.handles.get(key)
        if h is None:
            return False, 'unknown camera'
        h.want_connected, h.user_disconnected = False, True
        task = h.task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)   # closes the session cleanly
        elif h.session is not None:
            await h.session.close()
            h.session = None
        self._set_state(h, 'idle', '')
        return True, f'Disconnected {h.name}'

    def identify(self, key):
        return self._run(self._identify_cmd(key), 8)

    async def _identify_cmd(self, key):
        h = self.handles.get(key)
        if h is None or h.session is None:
            return False, 'not connected'
        try:
            await asyncio.wait_for(h.session.identify(), 5)
        except Exception as e:
            return False, f'identify failed: {_short(e)}'
        return True, f'{h.name} should flash'

    def forget_password(self, key):
        return self._run(self._forget_cmd(key), 8)

    async def _forget_cmd(self, key):
        h = self.handles.get(key)
        if h is None:
            return False, 'unknown camera'
        if self.passwords is not None:
            await self.loop.run_in_executor(None, self.passwords.delete, h.key, h.name)
        h.password, h.has_password, h.password_from_store = None, False, False
        return True, f'Forgot the password for {h.name}'

    def add_manual(self, text):
        try:
            host, port = parse_host(text)
        except ValueError as e:
            return False, str(e), None
        return self._run(self._add_cmd(host, port), 8)

    async def _add_cmd(self, host, port):
        key = f'manual-{host}:{port}'
        with self.lock:
            dup = next((h for h in self.handles.values() if (h.host, h.port) == (host, port) and h.key != key), None)
        if dup is not None:
            return True, f'{host} is already listed as {dup.name}', dup.key
        h = self._add_handle(CamHandle(key, host, port, host, manual=True))
        if {'host': host, 'port': port} not in self.config.manual:
            self.config.manual.append({'host': host, 'port': port})
            self.config.save()
        await self._after_seen(h)
        return True, f'Added {host}:{port}', key

    def remove(self, key):
        return self._run(self._remove_cmd(key), 12)

    async def _remove_cmd(self, key):
        h = self.handles.get(key)
        if h is None:
            return False, 'unknown camera'
        if not h.manual:
            return False, 'only phones added by IP can be removed'
        await self._disconnect_cmd(key)
        with self.lock:
            self.handles.pop(key, None)
        if h.encoder:
            h.encoder.stop()
        self.config.manual = [m for m in self.config.manual if (m['host'], m['port']) != (h.host, h.port)]
        self.config.save()
        return True, f'Removed {h.host}'

    def assign(self, slot, key):
        if slot not in SLOTS:
            return False, f'unknown slot {slot}'
        return self._run(self._assign_cmd(slot, key), 8)

    async def _assign_cmd(self, slot, key):
        if key in (None, ''):
            self.config.slots[slot].update(key=None, name=None)
            self.config.save()
            return True, f'{slot} unassigned'
        h = self.handles.get(key)
        if h is None:
            return False, 'unknown camera'
        for other in SLOTS:
            if other != slot and self._resolve(other) is h:
                self.config.slots[other].update(key=None, name=None)
        self.config.slots[slot].update(key=h.key, name=h.name)
        self.config.save()
        if not h.want_connected and not h.user_disconnected and self._can_connect(h):
            h.autoconnect_tried = False
            await self._after_seen(h)
        return True, f'{h.name} is {slot}'

    def set_enabled(self, slot, enabled):
        if slot not in SLOTS:
            return False, f'unknown slot {slot}'
        self.config.slots[slot]['enabled'] = bool(enabled)
        self.config.save()
        return True, f"{slot} {'used' if enabled else 'not used'} in takes"

    # -- recording
    async def _write_scene(self, s, scene):
        if self.lib is not None and isinstance(s, self.lib.session.CameraSession):
            pm = self.lib.pm
            m = pm.msg('SlateProperty')()
            cur = s.props.get('slate')
            if cur is not None:
                m.CopyFrom(cur)         # keep reel, take, production... as the phone has them
            m.scene = scene
            r = await s.write('slate', m)
            return pm.enum_name('WritePropertyStatus', r.status) if r is not None else 'NO_RESPONSE'
        r = await s.set_slate(scene=scene)
        return r if isinstance(r, str) else str(r)

    async def _timed(self, coro, timeout):
        t0 = time.monotonic_ns()
        try:
            status = await asyncio.wait_for(coro, timeout)
        except asyncio.TimeoutError:
            status = 'TIMEOUT'
        except Exception as e:
            status = f'ERROR {_short(e)}'
        t1 = time.monotonic_ns()
        return {'status': str(status), 'sent_mono_ns': t0, 'answered_mono_ns': t1,
                'latency_ms': round((t1 - t0) / 1e6, 1)}

    def start_recording(self, slots, take_id, source='dashboard', slate=True):
        """Slate (scene = take id) then start every slot's phone at once. {slot: result}."""
        return self._run(self._start_all(list(slots), take_id, source, slate),
                         SLATE_TIMEOUT_S * 2 + RECORD_TIMEOUT_S + CONFIRM_S + 5)

    async def _start_all(self, slots, take_id, source, slate):
        targets = [(slot, self._resolve(slot)) for slot in slots]
        results = {slot: {'key': h.key if h else None} for slot, h in targets}
        live = [(slot, h) for slot, h in targets if h is not None and h.session is not None]
        for slot, h in targets:
            if (slot, h) not in live:
                results[slot]['error'] = 'not connected'

        async def do_slate(slot, h):
            r = await self._timed(self._write_scene(h.session, take_id), SLATE_TIMEOUT_S)
            r['scene'] = take_id
            short = take_id.split('_')[0]
            if r['status'].endswith('INVALID_VALUE') and short != take_id and h.session is not None:
                r = await self._timed(self._write_scene(h.session, short), SLATE_TIMEOUT_S)
                r['scene'] = short
            results[slot]['slate'] = r
            self._emit(h, 'camera_slate', f"{r['status']} scene={r['scene']} {r['latency_ms']:.0f} ms")

        async def do_start(slot, h):
            r = await self._timed(h.session.start_recording(source=source), RECORD_TIMEOUT_S)
            results[slot]['start'] = r
            self._emit(h, 'camera_start', f"{r['status']} {r['latency_ms']:.0f} ms")

        if slate and live:
            await asyncio.gather(*(do_slate(slot, h) for slot, h in live))
        live = [(slot, h) for slot, h in live if h.session is not None]
        await asyncio.gather(*(do_start(slot, h) for slot, h in live))
        await self._await_recording(live, True)
        for slot, h in live:
            results[slot]['confirmed'] = self._is_recording(h)
        return results

    def stop_recording(self, slots, source='dashboard', confirm_s=CONFIRM_S):
        return self._run(self._stop_all(list(slots), source, confirm_s), RECORD_TIMEOUT_S + confirm_s + 5)

    async def _stop_all(self, slots, source, confirm_s):
        targets = [(slot, self._resolve(slot)) for slot in slots]
        results = {slot: {'key': h.key if h else None} for slot, h in targets}
        live = [(slot, h) for slot, h in targets if h is not None and h.session is not None]
        for slot, h in targets:
            if (slot, h) not in live:
                results[slot]['error'] = 'not connected'

        async def do_stop(slot, h):
            r = await self._timed(h.session.stop_recording(source=source), RECORD_TIMEOUT_S)
            results[slot]['stop'] = r
            self._emit(h, 'camera_stop', f"{r['status']} {r['latency_ms']:.0f} ms")

        await asyncio.gather(*(do_stop(slot, h) for slot, h in live))
        await self._await_recording(live, False, confirm_s)
        for slot, h in live:
            results[slot]['confirmed'] = not self._is_recording(h)
        return results

    def _is_recording(self, h):
        s = h.session
        rs = s.props.get('recording_state') if s is not None else None
        return bool(rs and rs.is_recording)

    async def _await_recording(self, live, want, timeout=CONFIRM_S):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if all(self._is_recording(h) == want for _, h in live):
                return True
            await asyncio.sleep(0.03)
        return False

    # -- shutdown
    def close(self, timeout=15.0):
        """Close every phone's session cleanly (DisconnectEvent, data channel, peer connection), stop
        discovery and the loop. Recording on the phones is NOT stopped here (the orchestrator decides)."""
        if self._closed:
            return
        self._closed = True
        if self._started and self._thread.is_alive():
            try:
                self._run(self._shutdown(), timeout)
            except Exception as e:
                log.warning('some phones did not close cleanly: %s', _short(e) if str(e) else 'timeout')
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(timeout=3)
        if not self.loop.is_running():
            self.loop.close()
        for h in list(self.handles.values()):
            if h.encoder is not None:
                h.encoder.stop()
        if self._zc_log is not None:
            logging.getLogger('zeroconf').removeHandler(self._zc_log)

    async def _shutdown(self):
        self._closing = True
        handles = list(self.handles.values())
        n = sum(1 for h in handles if h.session is not None)
        for h in handles:
            h.want_connected = False
        tasks = [h.task for h in handles if h.task is not None and not h.task.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)       # each closes its own session
        stray = [h.session for h in handles if h.session is not None]
        await asyncio.gather(*(s.close() for s in stray), return_exceptions=True)
        if self._browser is not None:
            try:
                await self._browser.async_cancel()
            except Exception:
                pass
        if self._azc is not None:
            try:
                await asyncio.wait_for(self._azc.async_close(), 3)
            except Exception:
                pass
        if n:
            log.info('closed %d phone session(s)', n)


def camera_warnings(snapshot, take_active, take_slots=()):
    """Live warnings about the phones: [{'level', 'code', 'text', 'slot'}]."""
    out = []
    if snapshot.get('loading'):
        return [{'level': 'info', 'code': 'cameras_loading', 'slot': None, 'text': 'Camera control starting…'}]
    if not snapshot.get('available'):
        out.append({'level': 'error', 'code': 'cameras_unavailable', 'slot': None,
                    'text': f"Camera control unavailable: {snapshot.get('error') or 'unknown error'}"})
        return out
    if snapshot.get('config_error'):
        out.append({'level': 'warn', 'code': 'cameras_config', 'slot': None, 'text': snapshot['config_error']})
    cams = {c['key']: c for c in snapshot['list']}
    for slot, cfg in snapshot['slots'].items():
        if not cfg['enabled']:
            continue
        c = cams.get(cfg['key']) if cfg['key'] else None
        if c is None:
            text = (f"{slot}: no phone assigned" if not cfg['assigned_name'] and not cfg['assigned_key']
                    else f"{slot}: {cfg['assigned_name'] or cfg['assigned_key']} not found")
            out.append({'level': 'error', 'code': 'camera_missing', 'slot': slot, 'text': text})
            continue
        name = c['name']
        if take_active and slot in take_slots and not c['recording']:
            out.append({'level': 'error', 'code': 'camera_not_recording', 'slot': slot,
                        'text': f'{slot} ({name}) is not recording'})
        elif not take_active and c['recording']:
            out.append({'level': 'warn', 'code': 'camera_recording_without_take', 'slot': slot,
                        'text': f'{slot} ({name}) is recording outside a take'})
        if not c['ready'] and not c['recording']:
            out.append({'level': 'error' if c['state'] not in ('connecting', 'reconnecting') else 'warn',
                        'code': 'camera_not_ready', 'slot': slot,
                        'text': f"{slot} ({name}): {c['not_ready_reason']}"})
        if c['state'] in ('connected', 'previewing'):
            age = c['preview']['age_ms']
            if age is None or age > PREVIEW_STALE_MS:
                out.append({'level': 'warn', 'code': 'camera_no_preview', 'slot': slot,
                            'text': f'{slot} ({name}): no preview picture'})
        if c['battery_pct'] is not None and c['battery_pct'] < LOW_BATTERY_PCT:
            out.append({'level': 'warn', 'code': 'camera_battery', 'slot': slot,
                        'text': f"{slot} battery {c['battery_pct']:.0f}%"})
        st = c['storage']
        if st is not None and (st['runtime_s'] < LOW_RUNTIME_S or st['free_bytes'] < 2e9):
            out.append({'level': 'warn', 'code': 'camera_storage', 'slot': slot,
                        'text': f"{slot} storage low: {st['free_bytes'] / 1e9:.1f} GB, "
                                f"{st['runtime_s'] // 60} min left"})
    return out
