#!/usr/bin/env python3
"""MDE Capture recorder and dashboard: the 18x64 pressure mat, a Bluetooth heart-rate strap
(optional) and two Blackmagic Camera iPhones, with one Record all / Stop all.

- Mat: reads the firmware's text lines over USB serial (firmware/mat18x64/README.md):
  M frames, C circuit, I status, T/H environment (legacy F frames too).
- Heart rate (--hr-name): connects to the strap whose advertised name is EXACTLY that
  name and subscribes to Heart Rate Measurement (0x2A37). It runs in its own thread with
  its own asyncio loop and reconnects by itself; nothing it does can stop the mat recording.
- Cameras (cameras.py): the phones are controlled from here, through CineRemote's session code
  used as a library. The dashboard at / shows both previews and does Record all (POST
  /api/record_all: mat + HR take, then slate and start both phones) and Stop all (POST
  /api/stop_all: phones, then the take about 1 s later). --no-cameras leaves the phones alone,
  e.g. for CineRemote's own window with patch_cineremote_onebutton.py, whose Record all /
  Stop all call POST /api/start and /api/stop here.

Every stream is live all the time (/api/status, /api/latest) and written to disk only
while a take is active, into sessions/<take_id>/. The folder format (take.json manifest,
pressure.bin, CSVs) is documented in docs/session_format.md; load_take.py reads it.

Listens on 127.0.0.1 only. Dependencies: stdlib + pyserial (+ bleak with --hr-name; + the
camera packages in requirements.txt and the CineRemote clone from setup.sh for the phones).
"""
from __future__ import annotations

import argparse
import asyncio
from collections import deque
import csv
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
import os
from pathlib import Path
import platform
import random
import re
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
import traceback
from urllib.parse import parse_qs, unquote, urlparse

FORMAT = 'mde-take'
SCHEMA_VERSION = 2

PRESSURE_LIVE_NS = 3_000_000_000   # no valid frame for this long = pressure not live
HR_LIVE_NS = 5_000_000_000         # no HR notification for this long = HR not live (strap sends ~1/s)
FSYNC_EVERY_NS = 5_000_000_000     # take files are fsynced this often (and at stop)
HR_HISTORY = 1200                  # HR notifications kept for the dashboard (~20 min at 1/s)
MAX_TEXT_LINE = 400                # longer non-frame lines are frame fragments, not status lines
MAX_PENDING_BYTES = 1 << 16        # serial bytes without a newline before we give up on them
PING_INTERVAL_S = 1.0              # clock pings to the mat board during a take (mat_time.py)
MAT_TIME_IN_BACKGROUND = True      # sample times after stop in a thread (tests: False, so they finish first)

FILES = {
    'manifest': 'take.json',
    'pressure': 'pressure.bin',
    'hr': 'hr.csv',
    'env': 'env.csv',
    'mat_status': 'mat_status.csv',
    'events': 'events.csv',
}
COLUMNS = {
    'hr': ['t_ns', 'bpm', 'rr_ms', 'rr_rejected', 'flags', 'contact', 'energy_kj', 'raw_hex'],
    'env': ['t_ns', 'temp_c', 'humidity_pct'],
    'mat_status': ['t_ns', 'line'],
    'events': ['t_ns', 'event', 'source', 'label'],
}
T_NS_DOC = {'name': 't_ns', 'type': 'int64', 'units': 'ns', 'description': 'host receipt time, ns since take start (see clock)'}
COLUMN_DOCS = {
    'hr': [
        T_NS_DOC,
        {'name': 'bpm', 'type': 'int', 'units': '1/min', 'description': "the strap's own heart-rate value"},
        {'name': 'rr_ms', 'type': 'float list, ;-separated', 'units': 'ms',
         'description': 'beat-to-beat intervals in this notification, oldest first (1/1024 s ticks in ms, '
                        '1 decimal; exact ticks are in raw_hex). Empty when the strap sent none'},
        {'name': 'rr_rejected', 'type': '0/1 list, ;-separated',
         'description': '1 per rr_ms value outside 300-2000 ms or more than 30% away from bpm '
                        '(the tools/hr_monitor rule)'},
        {'name': 'flags', 'type': 'hex byte', 'description': 'Heart Rate Measurement flags byte'},
        {'name': 'contact', 'type': 'yes / no / empty', 'description': 'sensor contact, if reported (WHOOP does not)'},
        {'name': 'energy_kj', 'type': 'int or empty', 'units': 'kJ', 'description': 'energy expended, if sent'},
        {'name': 'raw_hex', 'type': 'hex string', 'description': 'the notification bytes, lossless'},
    ],
    'env': [
        T_NS_DOC,
        {'name': 'temp_c', 'type': 'float or empty', 'units': 'degC', 'description': 'BME280 temperature (T line)'},
        {'name': 'humidity_pct', 'type': 'float or empty', 'units': '%RH', 'description': 'BME280 humidity (H line)'},
    ],
    'mat_status': [
        T_NS_DOC,
        {'name': 'line', 'type': 'text', 'description': 'the line exactly as received: I (status), C (circuit), '
                                                        'P (radio power) and any other non-frame, non-T/H line'},
    ],
    'events': [
        T_NS_DOC,
        {'name': 'event', 'type': 'text', 'description': 'start, stop, marker, hr_not_live, hr_connected, '
                                                         'hr_disconnected, hr_battery, serial_connected, '
                                                         'serial_disconnected, pressure_shape_changed, '
                                                         'camera_slate, camera_start, camera_stop, '
                                                         'camera_recording, camera_connected, '
                                                         'camera_disconnected, camera_error, '
                                                         'camera_frames_dropped'},
        {'name': 'source', 'type': 'text', 'description': 'who caused it: the API caller for start/stop/marker '
                                                          '(e.g. "dashboard"), else mat, hr, or the camera slot '
                                                          '(camA / camB) for camera_* events'},
        {'name': 'label', 'type': 'text', 'description': 'marker text, take id for start, or detail'},
    ],
}
STREAM_DESCRIPTIONS = {
    'hr': 'one row per Heart Rate Measurement (0x2A37) notification from the strap',
    'env': 'one row per T or H line from the mat board (BME280, about every 2 s); the other column is empty',
    'mat_status': 'every non-frame text line from the mat board except T/H, verbatim (I and C about every 1 s)',
    'events': 'take start/stop, markers, link changes, and camera commands (result and latency) and '
              'recording-state changes',
}

HRM_UUID = '00002a37-0000-1000-8000-00805f9b34fb'       # Heart Rate Measurement (service 0x180D)
BATTERY_UUID = '00002a19-0000-1000-8000-00805f9b34fb'   # Battery Level (service 0x180F)
DIS_UUIDS = {                                           # Device Information (service 0x180A)
    'manufacturer': '00002a29-0000-1000-8000-00805f9b34fb',
    'model': '00002a24-0000-1000-8000-00805f9b34fb',
    'firmware': '00002a26-0000-1000-8000-00805f9b34fb',
    'hardware': '00002a27-0000-1000-8000-00805f9b34fb',
    'software': '00002a28-0000-1000-8000-00805f9b34fb',
}


VERBOSE = True   # tests turn this off


def log(message):
    if VERBOSE:
        print(f'{datetime.now().strftime("%H:%M:%S")} {message}', flush=True)


def _short(exc):
    return f'{type(exc).__name__}: {exc}'[:200]


def _clean(text, limit=80):
    """One-line text for CSV labels: no control characters, bounded length."""
    return re.sub(r'[\x00-\x1f\x7f]', ' ', str(text))[:limit]


def iso_local(unix_ns):
    return datetime.fromtimestamp(unix_ns / 1e9).astimezone().isoformat(timespec='microseconds')


# ---- Mat protocol ---------------------------------------------------------------------

def parse_frame(line):
    """Firmware frame line -> dict, or None. 18x64 M lines (mV) or legacy 3x5 F lines (raw counts).

    mat18x64 firmware from 2026-11-25 on adds its own timing after the cells: ,seq=<n>,t_us=<board µs at scan
    start>,scan_us=<scan duration>. Those come back as 'board': (seq, t_us, scan_us), else 'board': None."""
    fields = line.strip().split(',')
    if not fields or fields[0] not in ('M', 'F') or len(fields) < 5:
        return None
    try:
        rows, cols = int(fields[1]), int(fields[2])
        if not (1 <= rows <= 128 and 1 <= cols <= 128):
            return None
        first = 4 if fields[0] == 'M' else 3
        end = first + rows * cols
        if len(fields) < end or (len(fields) > end and fields[0] != 'M'):
            return None
        extra = {}
        for item in fields[end:]:
            key, sep, value = item.partition('=')
            if not sep or not key.isidentifier() or not value.isdigit():
                return None
            extra[key] = int(value)
        nums = [int(x) for x in fields[first:end]]
        if any(v < 0 or v > 65535 for v in nums):
            return None
        board = None
        if all(k in extra for k in ('seq', 't_us', 'scan_us')):
            board = (extra['seq'], extra['t_us'], extra['scan_us'])
            if not (board[0] < 2 ** 32 and board[1] < 2 ** 63 and board[2] < 2 ** 32):
                return None
        return {
            'rows': rows, 'cols': cols, 'values': nums,
            'saturation_mv': int(fields[3]) if fields[0] == 'M' else None,
            'units': 'mV' if fields[0] == 'M' else 'raw_adc',
            'tag': fields[0], 'board': board,
        }
    except ValueError:
        return None


def clean_subject(value):
    """Who is on the mat, as typed: one line, at most 60 characters; '' or None -> None."""
    if value is None:
        return None
    text = re.sub(r'\s+', ' ', re.sub(r'[\x00-\x1f\x7f]', ' ', str(value))).strip()[:60]
    return text or None


def parse_info_line(line):
    """'I,scan_ms=66.0,fps=14.2,sensor=BME280@0x76' -> {'scan_ms': 66.0, 'fps': 14.2, 'sensor': 'BME280@0x76'}."""
    out = {}
    for item in (line or '').split(',')[1:]:
        key, sep, value = item.partition('=')
        if sep:
            out[key] = float(value) if re.fullmatch(r'-?\d+(\.\d+)?', value) else value
    return out


def parse_circuit_line(line):
    """'C,3.30,4700,270' -> row drive V, pulldown ohms, row ohms (None if malformed)."""
    try:
        _, volts, pulldown, row = (line or '').split(',')
        return {'row_drive_v': float(volts), 'pulldown_ohms': float(pulldown), 'row_ohms': float(row)}
    except ValueError:
        return None


# ---- Heart Rate Measurement (0x2A37), same rules as tools/hr_monitor -------------------

def rr_rejected(rr_ms, bpm):
    """A beat interval is rejected if outside 300-2000 ms or more than 30% away from the strap's bpm."""
    return rr_ms < 300 or rr_ms > 2000 or (bpm > 0 and abs(60000 / rr_ms - bpm) / bpm > 0.3)


def parse_hrm(data):
    """Heart Rate Measurement payload -> dict. Raises ValueError if too short."""
    data = bytes(data)
    if len(data) < 2:
        raise ValueError('Heart Rate Measurement shorter than 2 bytes')
    flags = data[0]
    if flags & 0x01:
        if len(data) < 3:
            raise ValueError('Heart Rate Measurement truncated (16-bit value)')
        bpm, i = int.from_bytes(data[1:3], 'little'), 3
    else:
        bpm, i = data[1], 2
    contact = ('yes' if flags & 0x02 else 'no') if flags & 0x04 else None
    energy = None
    if flags & 0x08:
        if i + 2 <= len(data):
            energy = int.from_bytes(data[i:i + 2], 'little')
        i += 2
    rr = []
    if flags & 0x10:
        while i + 1 < len(data):
            rr.append(int.from_bytes(data[i:i + 2], 'little') * 1000 / 1024)
            i += 2
    return {'flags': flags, 'bpm': bpm, 'contact': contact, 'energy_kj': energy, 'rr_ms': rr,
            'rr_rejected': [rr_rejected(v, bpm) for v in rr], 'raw_hex': data.hex()}


def hr_name_matches(wanted, local_name, device_name):
    """Exact advertised-name match only: never a prefix, never 'the strongest WHOOP'."""
    if local_name:
        return local_name == wanted
    return device_name == wanted


# ---- One take on disk -----------------------------------------------------------------

class TakeWriter:
    """The open files of one take. Callers hold Capture.lock for every call.

    pressure.bin: fixed-size little-endian records (int64 t_ns, uint16[rows*cols], then the board's timing:
    uint32 board_seq, int64 board_us, uint32 scan_us; board_us = -1 for a frame without it), written
    unbuffered, one write per record, so a crash can lose at most the record being written; CSVs are
    line-buffered. Everything is fsynced every few seconds.
    """

    NO_BOARD = (0, -1, 0)

    def __init__(self, folder, anchor_mono_ns, rows, cols, units, with_hr):
        self.folder = Path(folder)
        self.anchor_mono_ns = anchor_mono_ns
        self.rows, self.cols, self.units = rows, cols, units
        self.saturation_mv = None
        self._record = struct.Struct(f'<q{rows * cols}HIqI')
        self.record_bytes = self._record.size
        self.streams = ['pressure', 'env', 'mat_status', 'events'] + (['hr'] if with_hr else [])
        self.counts = {name: 0 for name in self.streams}
        self.errors = {}                 # stream -> first write error
        self.rejected_lines = 0          # malformed M/F lines and over-long text lines
        self.shape_mismatch = 0          # frames whose shape/units differ from the take's
        self.link_losses = {'mat': 0, 'hr': 0}
        self.warnings = []
        self._files, self._writers = {}, {}
        self._last_sync_ns = anchor_mono_ns
        try:
            self._files['pressure'] = open(self.folder / FILES['pressure'], 'xb', buffering=0)
            for name in self.streams[1:]:
                f = open(self.folder / FILES[name], 'x', newline='', encoding='utf-8', buffering=1)
                self._files[name] = f
                self._writers[name] = csv.writer(f, lineterminator='\n')
                self._writers[name].writerow(COLUMNS[name])
        except BaseException:
            self.close()
            raise

    def t(self, mono_ns):
        return mono_ns - self.anchor_mono_ns

    def _guard(self, stream, write):
        f = self._files.get(stream)
        if f is None or f.closed:
            return False
        try:
            write(f)
        except (OSError, ValueError, struct.error) as e:
            if stream not in self.errors:
                self.errors[stream] = _short(e)
                log(f'WRITE ERROR in {FILES[stream]}: {e}')
            return False
        self.counts[stream] += 1
        return True

    def pressure(self, mono_ns, values, board=None):
        def write(f):
            data = self._record.pack(self.t(mono_ns), *values, *(board or self.NO_BOARD))
            n = f.write(data)
            if n != len(data):
                # Never leave a torn record behind: every later record would be misaligned.
                f.truncate(self.counts['pressure'] * len(data))
                f.seek(0, os.SEEK_END)
                raise OSError(f'short write ({n} of {len(data)} bytes); disk full?')
        ok = self._guard('pressure', write)
        if mono_ns - self._last_sync_ns >= FSYNC_EVERY_NS:
            self._last_sync_ns = mono_ns
            self.sync()
        return ok

    def row(self, stream, mono_ns, *fields):
        writer = self._writers.get(stream)
        if writer is None:
            return False
        return self._guard(stream, lambda f: writer.writerow((self.t(mono_ns),) + fields))

    def event(self, mono_ns, event, source='', label=''):
        return self.row('events', mono_ns, event, _clean(source, 60), _clean(label, 200))

    def sync(self):
        for name, f in self._files.items():
            if f.closed:
                continue
            try:
                f.flush()
                os.fsync(f.fileno())
            except (OSError, ValueError) as e:
                self.errors.setdefault(name, _short(e))

    def close(self):
        self.sync()
        for f in self._files.values():
            try:
                f.close()
            except OSError:
                pass

    def write_manifest(self, manifest):
        path = self.folder / FILES['manifest']
        tmp = path.with_name(path.name + '.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(manifest, f, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)   # atomic: take.json is always a complete file


def stream_entries(take):
    rows, cols = take.rows, take.cols
    after = 8 + 2 * rows * cols
    entries = [{
        'name': 'pressure', 'file': FILES['pressure'], 'format': 'binary-records',
        'description': 'one record per mat frame received during the take (M line over USB, S message over '
                       'Bluetooth); sample times: pressure_time.csv (see mat_time)',
        'byte_order': 'little-endian', 'header_bytes': 0, 'record_bytes': take.record_bytes,
        'fields': [
            dict(T_NS_DOC, offset=0),
            {'name': 'values', 'type': 'uint16', 'offset': 8, 'shape': [rows, cols],
             'order': 'row-major: row 1 col 1, row 1 col 2, ... row 1 col N, row 2 col 1, ...',
             'units': take.units},
            {'name': 'board_seq', 'type': 'uint32', 'offset': after,
             'description': "the board's frame number since it booted; a gap means it skipped frames"},
            {'name': 'board_us', 'type': 'int64', 'offset': after + 4, 'units': 'us',
             'description': "the board's clock (µs since boot) when the scan of this frame started; "
                            '-1: the frame came without board timing (older firmware)'},
            {'name': 'scan_us', 'type': 'uint32', 'offset': after + 12, 'units': 'us',
             'description': 'how long the scan took; rows are read in order across it'},
        ],
        'numpy_dtype': [['t_ns', '<i8'], ['values', '<u2', [rows, cols]], ['board_seq', '<u4'],
                        ['board_us', '<i8'], ['scan_us', '<u4']],
        'rows': rows, 'cols': cols, 'units': take.units, 'saturation_mv': take.saturation_mv,
        'count': None, 'rejected_lines': 0, 'shape_mismatch': 0,
    }]
    for name in ('hr', 'env', 'mat_status', 'events'):
        if name in take.streams:
            entries.append({'name': name, 'file': FILES[name], 'format': 'csv', 'header_rows': 1,
                            'description': STREAM_DESCRIPTIONS[name], 'columns': COLUMN_DOCS[name],
                            'count': None})
    return entries


def _merge(dst, src):
    """Recursive dict update: nested dicts are merged, everything else replaced."""
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst[k] = v
    return dst


CAMERA_NOTE = ("The phones keep their own clips. After the take, copy each slot's clip into this folder "
               "under 'file' (<take_id>_camA.mov) and record its original name in 'original_name'.")


def camera_slots(take_id, cameras=None, control=None):
    """take.json 'cameras': one entry per slot. Without recorder control (/api/start) only file names."""
    out = {'note': CAMERA_NOTE, 'control': control}
    for slot in ('camA', 'camB'):
        entry = {'file': f'{take_id}_{slot}.mov', 'original_name': None}
        if cameras and slot in cameras:
            _merge(entry, cameras[slot])
        out[slot] = entry
    return out


# ---- Recorder -------------------------------------------------------------------------

class Capture:
    """Live mat + HR state, and the active take (if any). Thread-safe through self.lock."""

    LINKS = ('usb', 'ble')

    def __init__(self, output, port=None, baud=115200, demo=False, hr_name=None, link_file=None, hr_file=None):
        self.output = Path(output).expanduser().resolve()
        self.port, self.baud, self.demo = port, baud, demo
        # How the mat board is read: 'usb' (serial) or 'ble' (mat_ble.py). Chosen in the dashboard and kept in
        # link_file (mat_link.local.json) across restarts.
        self.link_file = Path(link_file) if link_file else None
        self.link, self.ble_name = self._load_link()
        # Whether takes record the heart-rate strap ("Use in takes" on the dashboard, kept in hr_file =
        # hr.local.json). Off: the strap stays connected and shown live, but takes don't record it.
        self.hr_file = Path(hr_file) if hr_file else None
        self.hr_use = self._load_hr_use()
        self._ble = None             # mat_ble.BleSession while connected over Bluetooth
        self._ble_state = None       # (state, detail) of the Bluetooth link
        self._rx_mono = deque(maxlen=64)   # receipt times of recent frames, for the received frame rate
        self.hr_name = hr_name or None
        self.lock = threading.RLock()
        self._take = None            # TakeWriter while recording
        self._manifest = None        # manifest of the current / last take
        self._last_counts = None     # counts of the last finished take
        self.folder = None           # current / last take folder
        self.take_id = None
        self._stop_thread = threading.Event()
        self._thread = None
        self._hr_source = None
        self._serial = None          # the open mat port, for board commands (send_board)
        self._board_error_logged = False
        self._ping_thread = None
        self._demo_boot_ns = time.monotonic_ns() - 5_000_000_000   # the demo board "booted" 5 s ago
        # mat, live
        self.latest = None           # last valid frame dict
        self.latest_mono = None      # its host receipt time (monotonic ns)
        # Called with (frame, mono_ns) for every accepted frame, after it is recorded and outside the lock (the
        # Live page's inference, live_infer.py). Must return quickly: it runs on the mat's reader thread.
        self.frame_listeners = []
        self.last_serial_line_ns = None   # same, unix ns (kept for /api/latest compatibility)
        self.serial_error = None
        self.connected_port = None
        self.last_circuit = None
        self.last_info = None
        self.last_temp_c = None
        self.last_humidity_pct = None
        self.rejected_lines = 0
        # heart rate, live
        self.hr_state = 'starting' if self.hr_name else 'off'
        self.hr_error = None
        self.hr_simulated = bool(self.hr_name) and demo
        self.hr_device = {}
        self.hr_battery_pct = None
        self.hr_last = None          # last parsed notification
        self.hr_last_mono = None
        self.hr_connected_mono = None
        self.hr_bad_payloads = 0
        self._hr_logged = None
        self.hr_history = deque(maxlen=HR_HISTORY)   # (seq, mono_ns, bpm, rr_ms, rr_rejected) for the dashboard
        self.hr_seq = 0

    @property
    def active(self):
        return self._take is not None

    # -- threads --

    def run_serial(self):
        self._thread = threading.Thread(target=self._serial_worker, name='mat-serial', daemon=True)
        self._thread.start()
        self._ping_thread = threading.Thread(target=self._ping_loop, name='mat-ping', daemon=True)
        self._ping_thread.start()

    def _ping_loop(self):
        """During a take, once a second: 'K,<take t_ns now>' to the board, which answers K,<t_ns>,<its clock in
        µs when the ping arrived>. The answers land in mat_status.csv like the board's other lines; mat_time.py
        uses them to pin the board's clock to the take clock (the board's reading lies between the two times).
        Firmware without K ignores it."""
        while not self._stop_thread.wait(PING_INTERVAL_S):
            with self.lock:
                take = self._take
                if take is None or self.latest is None:
                    continue
                token = take.t(time.monotonic_ns())
            if token >= 0:
                self.send_board(f'K,{token}')

    def run_hr(self, source=None):
        """Start the HR source (a simulated one in demo mode). No-op without --hr-name."""
        if not self.hr_name:
            return
        if source is None:
            source = SimulatedHRSource(self, self.hr_name) if self.demo else BleakHRSource(self, self.hr_name)
        self._hr_source = source
        source.start()

    def close(self):
        """Stop the take (if any), then the serial and HR threads."""
        if self.active:
            self.stop('server_exit')
        self._stop_thread.set()
        if self._hr_source is not None:
            self._hr_source.stop()
        if self._thread is not None:
            self._thread.join(timeout=2)

    # -- mat --

    def _auto_port(self):
        """Find the most likely ESP32-S3 native USB serial port on macOS."""
        import serial.tools.list_ports
        ports = list(serial.tools.list_ports.comports())
        usb = [p for p in ports if 'usbmodem' in (p.device or '').lower()]
        if not usb:
            raise OSError('No /dev/cu.usbmodem* device detected; reconnect ESP32-S3 USB')

        def score(p):
            text = ' '.join(str(x or '') for x in
                            (p.manufacturer, p.product, p.description, p.interface, p.hwid)).lower()
            return sum(weight for token, weight in (('espressif', 20), ('esp32', 20), ('jtag', 8),
                                                    ('serial', 3), ('usb', 1)) if token in text)

        ranked = sorted(usb, key=lambda p: (score(p), p.device), reverse=True)
        if len(ranked) == 1 or score(ranked[0]) > score(ranked[1]):
            return ranked[0].device
        return sorted(p.device for p in usb)[0]

    def _serial_worker(self):
        while not self._stop_thread.is_set():
            reader = None
            try:
                if self.demo:
                    self._demo_loop()
                elif self.link == 'ble':
                    self._ble_worker()
                    continue
                else:
                    import serial
                    # An exact /dev/cu.usbmodem* path can change after an ESP32 reset/replug:
                    # fall back to auto-discovery rather than stay stuck on a stale path.
                    if self.port == 'auto' or (self.port and 'usbmodem' in self.port
                                               and not Path(self.port).exists()):
                        path = self._auto_port()
                    else:
                        path = self.port
                    # pyserial's default open asserts DTR/RTS, which is right for the ESP32-S3
                    # (clearing DTR while RTS is set resets the chip): don't touch them.
                    reader = serial.Serial(path, self.baud, timeout=0.25, write_timeout=0.2)
                    with self.lock:
                        was_down = self.serial_error is not None
                        self._serial = reader
                        self.connected_port = path
                        self.serial_error = None
                        if self._take is not None and was_down:
                            self._take.event(time.monotonic_ns(), 'serial_connected', 'mat', path)
                    log(f'mat: reading {path}')
                    self._read_lines(reader)
            except Exception as e:
                with self.lock:
                    was_ok = self.serial_error is None
                    self.serial_error = repr(e)
                    self.connected_port = None
                    if self._take is not None and was_ok:
                        self._take.link_losses['mat'] += 1
                        self._take.event(time.monotonic_ns(), 'serial_disconnected', 'mat', str(e))
                if was_ok:
                    log(f'mat: serial error: {e!r}')
            finally:
                with self.lock:
                    self._serial = None
                if reader is not None:
                    try:
                        reader.close()
                    except Exception:
                        pass
            if not self._stop_thread.is_set():
                self._stop_thread.wait(0.8)   # retry, even if the macOS port name changes

    def _load_hr_use(self):
        if self.hr_file is None:
            return True
        try:
            return bool(json.loads(self.hr_file.read_text(encoding='utf-8')).get('use_in_takes', True))
        except (OSError, ValueError, AttributeError):
            return True

    def set_hr_use(self, enabled):
        """Record the heart-rate strap in takes, or not ("Use in takes"). Not during a take."""
        enabled = bool(enabled)
        with self.lock:
            if self._take is not None:
                return False, 'Stop the take first: the heart rate would be recorded for only part of it'
            self.hr_use = enabled
        if self.hr_file is not None:
            try:
                tmp = self.hr_file.with_suffix('.tmp')
                tmp.write_text(json.dumps({'use_in_takes': enabled}, indent=2) + '\n', encoding='utf-8')
                os.replace(tmp, self.hr_file)
            except OSError as e:
                log(f'hr: could not save the Use in takes choice: {e!r}')
        log(f'hr: {"used" if enabled else "not used"} in takes')
        return True, f'Heart rate {"used" if enabled else "not used"} in takes'

    def _load_link(self):
        if self.link_file is None or self.demo:
            return 'usb', None
        try:
            data = json.loads(self.link_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return 'usb', None
        link = data.get('link') if data.get('link') in self.LINKS else 'usb'
        name = data.get('ble_name')
        return link, (str(name)[:40] if name else None)

    def set_link(self, link):
        """Switch between reading the board over USB and over Bluetooth. Not during a take."""
        if link not in self.LINKS:
            return False, f'unknown link {link!r} (usb or ble)'
        with self.lock:
            if self.demo:
                return False, 'The demo mat has no USB or Bluetooth link'
            if self._take is not None:
                return False, 'Stop the take first: switching the mat link would leave a gap in it'
            if link == self.link:
                return True, f'Already on {"Bluetooth" if link == "ble" else "USB"}'
            self.link = link
            self.latest = None           # the dashboard shows "waiting" until the new link delivers
            self.latest_mono = None
            self.serial_error = 'switching to ' + ('Bluetooth' if link == 'ble' else 'USB')
            self.connected_port = None
            self._rx_mono.clear()
        if self.link_file is not None:
            try:
                tmp = self.link_file.with_suffix('.tmp')
                tmp.write_text(json.dumps({'link': link, 'ble_name': self.ble_name}, indent=2) + '\n',
                               encoding='utf-8')
                os.replace(tmp, self.link_file)
            except OSError as e:
                log(f'mat: could not save the link choice: {e!r}')
        log(f'mat: link set to {link}')
        if link == 'ble':
            return True, ('Bluetooth: the board starts advertising about 2 s after nothing reads its USB port; '
                          'connecting takes a few seconds')
        return True, 'USB'

    def _ble_worker(self):
        """One Bluetooth session (scan, connect, stream) in this thread's own asyncio loop."""
        import mat_ble

        def on_state(state, detail):
            with self.lock:
                self._ble_state = (state, detail)
                if state == 'connected':
                    self.connected_port = f'Bluetooth {detail}'
                    self.serial_error = None
                elif state in ('scanning', 'connecting'):
                    self.connected_port = None
                    self.serial_error = f'Bluetooth: {state} ({detail})'
            if state in ('connected', 'connecting'):
                log(f'mat: Bluetooth {state} {detail}')

        session = mat_ble.BleSession(on_line=self._safe_handle, on_frame=self._accept_frame_safe,
                                     on_state=on_state, wanted_name=self.ble_name,
                                     keep_going=lambda: self.link == 'ble' and not self._stop_thread.is_set())
        loop = asyncio.new_event_loop()
        with self.lock:
            self._ble = session
            was_ok = self.serial_error is None
        reason = None
        try:
            reason = loop.run_until_complete(session.run())
        except Exception as e:
            reason = _short(e)
        finally:
            with self.lock:
                self._ble = None
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
        if self.link != 'ble' or self._stop_thread.is_set():
            return
        if reason == 'not_found':
            message = ('Bluetooth: no BedMat board found. It advertises only while nothing reads its USB port '
                       '(close other viewers), and only with Bluetooth firmware (mat18x64).')
        elif reason == 'lost':
            message = 'Bluetooth: link lost; reconnecting'
        else:
            message = f'Bluetooth: {reason}'
        with self.lock:
            self.serial_error = message
            self.connected_port = None
            if self._take is not None and reason == 'lost':
                self._take.link_losses['mat'] += 1
                self._take.event(time.monotonic_ns(), 'serial_disconnected', 'mat', message)
        if was_ok or reason == 'lost':
            log(f'mat: {message}')
        self._stop_thread.wait(1.0)

    def send_board(self, line):
        """Send one command line to the mat board (e.g. 'L,start'), if its port is open. Never raises:
        firmware without the command ignores it, and a failed write only gets logged once."""
        with self.lock:
            port, ble = self._serial, self._ble
        if self.demo and port is None and ble is None:
            if line.startswith('K,'):            # the demo board answers clock pings like the real one
                self._safe_handle(f'{line},{(time.monotonic_ns() - self._demo_boot_ns) // 1000}',
                                  time.monotonic_ns())
            return False
        if ble is not None:
            return ble.send(line)
        if port is None:
            return False
        try:
            port.write(line.encode('ascii') + b'\n')
            return True
        except Exception as e:
            if not self._board_error_logged:
                self._board_error_logged = True
                log(f'mat: could not send {line!r} to the board: {e!r}')
            return False

    def _read_lines(self, reader):
        """Read whatever has arrived and hand complete lines to handle_line.
        Lines that complete in the same read share its receipt time."""
        pending = bytearray()
        while not self._stop_thread.is_set() and self.link == 'usb':
            chunk = reader.read(reader.in_waiting or 1)   # blocks up to the 0.25 s timeout
            if not chunk:
                continue
            mono = time.monotonic_ns()
            pending += chunk
            start = 0
            while True:
                end = pending.find(b'\n', start)
                if end < 0:
                    break
                self._safe_handle(pending[start:end].decode('ascii', errors='replace'), mono)
                start = end + 1
            if start:
                del pending[:start]
            if len(pending) > MAX_PENDING_BYTES:
                pending.clear()
                with self.lock:
                    self.rejected_lines += 1

    def _safe_handle(self, line, mono):
        try:
            self.handle_line(line, mono)
        except Exception:
            # A bug in line handling must not look like a serial failure (which reopens the port).
            log('mat: error handling a line:\n' + traceback.format_exc(limit=3))

    def _demo_loop(self):
        """Software validation only; NOT genuine bed pressure. Sends the same lines as the firmware."""
        with self.lock:
            self.connected_port = 'demo'
            self.serial_error = None
        i = 0
        next_status = next_env = time.monotonic_ns()
        while not self._stop_thread.wait(0.07):
            values = [0] * (18 * 64)
            k = (i // 20) % 64
            for row in range(6, 12):
                values[row * 64 + k] = 800
            scan_us = 66_000
            start_us = (time.monotonic_ns() - self._demo_boot_ns) // 1000 - scan_us
            self.handle_line('M,18,64,3200,' + ','.join(map(str, values))
                             + f',seq={i + 1},t_us={start_us},scan_us={scan_us}')
            mono = time.monotonic_ns()
            if mono >= next_status:
                next_status += 1_000_000_000
                self.handle_line('C,3.30,4700,270')
                self.handle_line('I,scan_ms=66.0,fps=14.3,dropped=0,sensor=BME280@0x76,ble=off,'
                                 'ble_fps=0.0,ble_dropped=0,ble_kBps=0.0,mtu=23,ble_dbm=-12,demo=1')
            if mono >= next_env:
                next_env += 2_000_000_000
                self.handle_line(f'T,{22.5 + 0.2 * math.sin(i / 60):.2f}')
                self.handle_line(f'H,{41.0 + 0.5 * math.sin(i / 90):.1f}')
            i += 1

    def handle_line(self, line, mono_ns=None):
        """One text line from the mat, without its newline. Called by the serial thread (and tests)."""
        if mono_ns is None:
            mono_ns = time.monotonic_ns()
        line = line.strip()
        if not line:
            return
        tag = line[:2]
        if tag in ('M,', 'F,'):
            frame = parse_frame(line)
            if frame is None:
                with self.lock:
                    self.rejected_lines += 1
                    if self._take is not None:
                        self._take.rejected_lines += 1
                return
            self.accept_frame(frame, mono_ns)
            return
        with self.lock:
            if tag in ('T,', 'H,'):
                try:
                    value = float(line[2:])
                except ValueError:
                    value = None
                if value is not None and math.isfinite(value):
                    if tag == 'T,':
                        self.last_temp_c = value
                    else:
                        self.last_humidity_pct = value
                    if self._take is not None:
                        self._take.row('env', mono_ns, *((value, '') if tag == 'T,' else ('', value)))
                    return
            if len(line) > MAX_TEXT_LINE:
                self.rejected_lines += 1
                if self._take is not None:
                    self._take.rejected_lines += 1
                return
            if tag == 'C,':
                self.last_circuit = line
            elif tag == 'I,':
                self.last_info = line
            if self._take is not None:
                self._take.row('mat_status', mono_ns, _clean(line, MAX_TEXT_LINE))

    def accept_frame(self, frame, mono_ns=None):
        """One parsed frame, from a USB M/F line or a Bluetooth 'Z' message (mat_ble.decode_frame)."""
        if mono_ns is None:
            mono_ns = time.monotonic_ns()
        with self.lock:
            self.serial_error = None
            self.latest = frame
            self.latest_mono = mono_ns
            self.last_serial_line_ns = time.time_ns()
            self._rx_mono.append(mono_ns)
            if self._take is not None:
                self._record_frame(self._take, frame, mono_ns)
        for listener in self.frame_listeners:
            try:
                listener(frame, mono_ns)
            except Exception:
                log('mat: a frame listener failed:\n' + traceback.format_exc(limit=3))

    def _accept_frame_safe(self, frame, mono_ns):
        try:
            self.accept_frame(frame, mono_ns)
        except Exception:
            log('mat: error handling a frame:\n' + traceback.format_exc(limit=3))

    def _rx_fps_locked(self, mono):
        recent = [t for t in self._rx_mono if mono - t < 2_000_000_000]
        if len(recent) < 2 or mono - recent[-1] > 1_000_000_000:
            return None
        return round((len(recent) - 1) / ((recent[-1] - recent[0]) / 1e9), 1) if recent[-1] > recent[0] else None

    def _record_frame(self, take, frame, mono_ns):
        if (frame['rows'], frame['cols'], frame['units']) != (take.rows, take.cols, take.units):
            take.shape_mismatch += 1
            if take.shape_mismatch == 1:
                take.event(mono_ns, 'pressure_shape_changed', 'mat',
                           f"{frame['rows']}x{frame['cols']} {frame['units']}: these frames are not recorded")
            return
        take.pressure(mono_ns, frame['values'], frame.get('board'))

    # -- heart rate: called by the HR source's thread --

    def hr_link(self, state, detail=''):
        """HR source state: scanning, not_found, connecting, connected, disconnected or error."""
        mono = time.monotonic_ns()
        with self.lock:
            prev = self.hr_state
            self.hr_state = state
            if state in ('error', 'not_found'):
                self.hr_error = detail or state
            elif state == 'connected':
                self.hr_error = None
                if prev != 'connected':
                    self.hr_connected_mono = mono
            take = self._take
            if take is not None and 'hr' in take.streams and prev != state:
                if state == 'connected':
                    take.event(mono, 'hr_connected', 'hr', detail)
                elif prev == 'connected':
                    take.link_losses['hr'] += 1
                    take.event(mono, 'hr_disconnected', 'hr', f'{state}: {detail}' if detail else state)
        if state != 'scanning' and (state, detail) != self._hr_logged:
            self._hr_logged = (state, detail)
            log(f'hr: {state}' + (f' ({detail})' if detail else ''))

    def hr_info(self, info):
        with self.lock:
            self.hr_device.update({k: v for k, v in info.items() if v not in (None, '')})

    def hr_battery(self, pct):
        mono = time.monotonic_ns()
        with self.lock:
            changed = pct != self.hr_battery_pct
            self.hr_battery_pct = pct
            if changed and self._take is not None and 'hr' in self._take.streams:
                self._take.event(mono, 'hr_battery', 'hr', str(pct))

    def hr_notification(self, data, mono_ns=None):
        """One Heart Rate Measurement notification (raw bytes), stamped on arrival."""
        if mono_ns is None:
            mono_ns = time.monotonic_ns()
        try:
            m = parse_hrm(data)
        except ValueError:
            with self.lock:
                self.hr_bad_payloads += 1
            return
        with self.lock:
            self.hr_last = m
            self.hr_last_mono = mono_ns
            self.hr_seq += 1
            self.hr_history.append((self.hr_seq, mono_ns, m['bpm'], m['rr_ms'], m['rr_rejected']))
            take = self._take
            if take is not None and 'hr' in take.counts:
                take.row('hr', mono_ns, m['bpm'],
                         ';'.join(f'{v:.1f}' for v in m['rr_ms']),
                         ';'.join('1' if r else '0' for r in m['rr_rejected']),
                         f"0x{m['flags']:02x}", m['contact'] or '',
                         '' if m['energy_kj'] is None else m['energy_kj'], m['raw_hex'])

    def hr_history_since(self, since=0):
        """HR notifications after `since` (all of them if the caller is ahead, e.g. after a restart).
        Times are seconds on this process's monotonic clock; now_s is the same clock now."""
        with self.lock:
            items = list(self.hr_history)
            seq = self.hr_seq
        if since > seq:
            since = 0
        return {'seq': seq, 'now_s': time.monotonic_ns() / 1e9,
                'items': [{'seq': n, 't_s': t / 1e9, 'bpm': bpm, 'rr_ms': [round(v, 1) for v in rr],
                           'rr_rejected': [bool(x) for x in rej]}
                          for n, t, bpm, rr, rej in items if n > since]}

    def _hr_live_locked(self, mono=None):
        mono = time.monotonic_ns() if mono is None else mono
        return (bool(self.hr_name) and self.hr_state == 'connected' and self.hr_last_mono is not None
                and mono - self.hr_last_mono < HR_LIVE_NS)

    # -- takes --

    def _next_take_id(self, unix_ns):
        """Generate a stable experiment ID such as T0001_20261124_131113."""
        self.output.mkdir(parents=True, exist_ok=True)
        highest = 0
        for child in self.output.iterdir():
            match = re.match(r'^T(\d{4})_', child.name)
            if child.is_dir() and match:
                highest = max(highest, int(match.group(1)))
        stamp = datetime.fromtimestamp(unix_ns / 1e9).astimezone().strftime('%Y%m%d_%H%M%S')
        return f'T{highest + 1:04d}_{stamp}'

    def _devices_locked(self, at):
        info = parse_info_line(self.last_info) if self.last_info else {}
        mat = {
            'kind': 'ESP32-S3 18x64 mat scanner (firmware/mat18x64)',
            'demo': self.demo,
            'link': 'demo' if self.demo else self.link,
            'serial_port': self.connected_port, 'requested_port': self.port or ('demo' if self.demo else None),
            'baud': self.baud,
            'protocol': 'M,<rows>,<cols>,<sat_mV>,<row-major mV>; C,<V>,<pulldown ohm>,<row ohm>; '
                        'I,key=value,...; T,<degC>; H,<%RH>; legacy F,<rows>,<cols>,<raw counts>',
            'info_line': self.last_info, 'circuit_line': self.last_circuit,
            'circuit': parse_circuit_line(self.last_circuit) if self.last_circuit else None,
            'sensor': info.get('sensor'),
        }
        hr = None
        if self.hr_name:
            hr = {
                'requested_name': self.hr_name, 'match': 'exact advertised name',
                'simulated': self.hr_simulated,
                'gatt': 'Heart Rate 0x180D / Heart Rate Measurement 0x2A37 (notify)',
                **{k: v for k, v in self.hr_device.items()},
                f'state_at_{at}': self.hr_state, f'live_at_{at}': self._hr_live_locked(),
                f'battery_pct_at_{at}': self.hr_battery_pct,
            }
        return mat, hr

    def _host_info(self):
        def version(dist):
            try:
                from importlib.metadata import version as v
                return v(dist)
            except Exception:
                return None
        return {'recorder': 'tools/cineremote_sync/session_server.py', 'platform': platform.platform(),
                'python': platform.python_version(), 'pyserial': version('pyserial'),
                'bleak': version('bleak') if self.hr_name and not self.demo else None}

    def start(self, source='manual', take_id=None, cameras=None, camera_control=None, subject=None):
        """Start a take. `cameras` (slot -> dict) and `camera_control` fill take.json's camera slots when
        the recorder itself drives the phones (Orchestrator.record_all). `subject`: who is on the mat."""
        with self.lock:
            if self._take is not None:
                return False, 'Already recording; no second session started'
            if self.serial_error:
                return False, f'Pressure serial error: {self.serial_error}'
            if self.latest is None:
                return False, 'No pressure frames received yet; check USB and firmware'
            if time.monotonic_ns() - self.latest_mono > PRESSURE_LIVE_NS:
                return False, 'No recent pressure frames (last frame older than 3 seconds)'
            if take_id:
                take_id = str(take_id).strip()[:80]
                if not re.fullmatch(r'[A-Za-z0-9_.-]+', take_id) or take_id in ('.', '..'):
                    return False, 'Invalid take_id: use letters, numbers, underscore, dash or period only'
            anchor_unix = time.time_ns()
            anchor_mono = time.monotonic_ns()
            if not take_id:
                take_id = self._next_take_id(anchor_unix)
            folder = self.output / take_id
            if folder.exists():
                return False, f'Take folder already exists: {folder}'
            frame = self.latest
            try:
                folder.mkdir(parents=True)
                use_hr = bool(self.hr_name and self.hr_use)
                take = TakeWriter(folder, anchor_mono, frame['rows'], frame['cols'], frame['units'],
                                  with_hr=use_hr)
            except OSError as e:
                return False, f'Could not create take files in {folder}: {e}'
            take.saturation_mv = frame['saturation_mv']
            take.event(anchor_mono, 'start', source, take_id)
            if use_hr and not self._hr_live_locked(anchor_mono):
                if self.hr_state == 'connected':
                    if self.hr_last_mono is None or self.hr_last_mono < (self.hr_connected_mono or 0):
                        why = 'connected, no heart-rate update yet'
                    else:
                        why = 'connected, but no heart-rate update in the last 5 s'
                else:
                    why = self.hr_state + (f': {self.hr_error}' if self.hr_error else '')
                take.warnings.append(f'Heart rate not live at start ({self.hr_name}: {why}). '
                                     'Pressure is recording; HR rows are added if the strap connects.')
                take.event(anchor_mono, 'hr_not_live', 'hr', why)
            mat, hr = self._devices_locked('start')
            if self.hr_name and not use_hr:     # the strap was there, but "Use in takes" was off
                hr = {'requested_name': self.hr_name, 'used_in_take': False}
            manifest = {
                'format': FORMAT, 'schema_version': SCHEMA_VERSION,
                'take_id': take_id,
                'record_source': source, 'stop_source': None,
                'subject': clean_subject(subject),
                'started_at': iso_local(anchor_unix), 'stopped_at': None, 'duration_s': None,
                'tags': current_tag_settings(),
                'clock': {
                    'column': 't_ns', 'type': 'int64', 'units': 'ns',
                    'definition': 'host receipt time: time.monotonic_ns() on the recording computer '
                                  'minus anchor_monotonic_ns, i.e. ns since take start',
                    'anchor_unix_ns': anchor_unix, 'anchor_monotonic_ns': anchor_mono,
                    'monotonic_clock': time.get_clock_info('monotonic').implementation,
                    'to_unix_ns': 'anchor_unix_ns + t_ns',
                    'stop_t_ns': None,
                    'caveat': 'Times are when each line or notification reached this computer, not when '
                              'the sensor sampled it: mat frames are about one USB transfer late (over '
                              'Bluetooth, up to a few hundred ms and uneven), HR updates one Bluetooth '
                              'connection interval or more. For when each mat frame was scanned, use '
                              'pressure_time.csv (see mat_time). The monotonic clock does not jump with clock '
                              'changes, and does not run while the Mac sleeps.',
                },
                'host': self._host_info(),
                'devices': {'mat': mat, 'hr': hr},
                'streams': stream_entries(take),
                'cameras': camera_slots(take_id, cameras, camera_control),
                'warnings': list(take.warnings),
            }
            try:
                take.write_manifest(manifest)
            except OSError as e:
                take.close()
                return False, f'Could not write {FILES["manifest"]} in {folder}: {e}'
            self._take, self._manifest = take, manifest
            self.folder, self.take_id = folder, take_id
            log(f'take {take_id} started by {source}' + (f' WARNING: {take.warnings}' if take.warnings else ''))
            self.send_board('L,start')   # the PCB flashes its LED once
            message = str(folder)
            if take.warnings:
                message += ' | WARNING: ' + ' '.join(take.warnings)
            return True, message

    def stop(self, source='manual'):
        with self.lock:
            take = self._take
            if take is None:
                return False, 'No active session'
            mono = time.monotonic_ns()
            take.event(mono, 'stop', source, '')
            self._take = None
            take.close()
            self.send_board('L,stop')    # the PCB flashes its LED twice
            m = self._manifest
            stop_t = take.t(mono)
            m['stop_source'] = source
            m['clock']['stop_t_ns'] = stop_t
            m['stopped_at'] = iso_local(m['clock']['anchor_unix_ns'] + stop_t)
            m['duration_s'] = round(stop_t / 1e9, 6)
            mat, hr = self._devices_locked('stop')
            for key, value in mat.items():   # keep the start snapshot; fill what was unknown then
                if m['devices']['mat'].get(key) is None:
                    m['devices']['mat'][key] = value
            if hr is not None and 'hr' in take.streams:
                m['devices']['hr'] = {**m['devices']['hr'], **hr}
            for entry in m['streams']:
                entry['count'] = take.counts[entry['name']]
                if entry['name'] == 'pressure':
                    entry['rejected_lines'] = take.rejected_lines
                    entry['shape_mismatch'] = take.shape_mismatch
                if entry['name'] in ('pressure', 'hr') and stop_t > 0:
                    entry['mean_rate_hz'] = round(entry['count'] / (stop_t / 1e9), 3)
            warnings = list(take.warnings)
            if take.link_losses['mat']:
                warnings.append(f"Mat serial link lost {take.link_losses['mat']} time(s) during the take "
                                '(see events.csv).')
            if take.link_losses['hr']:
                warnings.append(f"Heart-rate link lost {take.link_losses['hr']} time(s) during the take "
                                '(see events.csv).')
            if take.counts.get('hr') == 0:
                warnings.append('No heart-rate notifications were recorded in this take.')
            if take.shape_mismatch:
                warnings.append(f'{take.shape_mismatch} frame(s) with a different shape were not recorded.')
            for stream, error in take.errors.items():
                warnings.append(f'Write error in {FILES[stream]}: {error}')
            m['warnings'] = warnings
            self._last_counts = dict(take.counts)
            message = str(take.folder)
            try:
                take.write_manifest(m)
            except OSError as e:
                message += f' | WARNING: {FILES["manifest"]} was not updated at stop: {e}'
            else:
                self._schedule_mat_time(take.folder)
            log(f"take {m['take_id']} stopped by {source}: {take.counts}")
            return True, message

    def _schedule_mat_time(self, folder):
        """After stop, in the background: mat frame sample times (pressure_time.csv, take.json mat_time)."""
        def run():
            try:
                import mat_time
                from transfers import update_manifest     # the lock the clip copier and 3D pose use too
                block = mat_time.compute_and_write(folder, update_manifest=update_manifest)
                log(f'mat timing for {Path(folder).name}: {block["quality"]}: {block["summary"]}')
            except Exception as e:
                log(f'mat timing for {Path(folder).name} failed: {e!r}')
        if MAT_TIME_IN_BACKGROUND:
            threading.Thread(target=run, name='mat-time', daemon=True).start()
        else:
            run()

    def set_subject(self, folder, subject):
        """Set take.json's subject for the take in `folder`. The running take's manifest is rewritten at stop,
        so its in-memory copy is changed too. Returns the cleaned subject."""
        subject = clean_subject(subject)
        with self.lock:
            take = self._take
            if take is not None and Path(take.folder) == Path(folder):
                self._manifest['subject'] = subject
                take.write_manifest(self._manifest)
                return subject
        from transfers import update_manifest      # the lock the clip copier and 3D pose use too
        update_manifest(folder, lambda m: m.__setitem__('subject', subject))
        return subject

    def log_event(self, event, source='', label=''):
        """One events.csv row now, if a take is active (camera commands and state changes)."""
        with self.lock:
            take = self._take
            if take is None:
                return False
            return take.event(time.monotonic_ns(), event, source, label)

    def _ble_status_locked(self):
        ble = self._ble
        if self.link != 'ble' or self.demo:
            return None
        state, detail = self._ble_state or ('starting', '')
        out = {'state': state, 'detail': detail}
        if ble is not None:
            out.update(name=ble.name, rssi_at_connect=ble.rssi, mtu=ble.mtu, commands=ble.has_command,
                       dropped_messages=ble.reassembler.dropped, bad_frames=ble.bad_frames)
        return out

    def take_t_ns(self, mono_ns):
        """A monotonic_ns time as the current take's t_ns (None without a take)."""
        with self.lock:
            return None if self._take is None or mono_ns is None else mono_ns - self._take.anchor_mono_ns

    def update_take(self, cameras=None, warnings=()):
        """Merge camera-slot details into the active take's take.json and add warnings; rewrites the
        manifest (atomically) so it is current even if the recorder dies mid-take."""
        with self.lock:
            take, m = self._take, self._manifest
            if take is None:
                return False
            for slot, info in (cameras or {}).items():
                _merge(m['cameras'].setdefault(slot, {}), info)
            for w in warnings or ():
                if w not in take.warnings:
                    take.warnings.append(w)
            m['warnings'] = list(take.warnings)
            try:
                take.write_manifest(m)
            except OSError as e:
                take.errors.setdefault('manifest', _short(e))
                return False
            return True

    def mark(self, label='tap', source='api'):
        with self.lock:
            take = self._take
            if take is None:
                return False, 'Start recording first'
            mono = time.monotonic_ns()
            take.event(mono, 'marker', source, label)
            return True, f'Marker "{_clean(label)}" at {take.t(mono) / 1e9:.3f} s'

    def status(self, include_frame=False):
        with self.lock:
            mono = time.monotonic_ns()
            age_ms = (mono - self.latest_mono) / 1e6 if self.latest_mono is not None else None
            live = age_ms is not None and age_ms < PRESSURE_LIVE_NS / 1e6 and self.serial_error is None
            take = self._take
            counts = dict(take.counts) if take is not None else self._last_counts
            hr_age_ms = (mono - self.hr_last_mono) / 1e6 if self.hr_last_mono is not None else None
            obj = {
                'active': take is not None,
                'frame_count': counts['pressure'] if counts else 0,
                'pressure_live': live, 'last_pressure_age_ms': age_ms,
                'connected_port': self.connected_port,
                'serial_error': self.serial_error, 'serial_port': self.port or 'demo',
                'mat_link': 'demo' if self.demo else self.link,
                'mat_ble': self._ble_status_locked(),
                'mat_rx_fps': self._rx_fps_locked(mono),
                'received_pressure': self.latest is not None,
                'latest_received_ns': self.last_serial_line_ns,
                'session_folder': str(self.folder) if self.folder else None,
                'take_id': self.take_id,
                'take_elapsed_s': take.t(mono) / 1e9 if take is not None else None,
                'take_counts': counts,
                'take_warnings': list(take.warnings) if take is not None else [],
                'write_errors': dict(take.errors) if take is not None else {},
                'rejected_lines': self.rejected_lines,
                'matrix_shape': [self.latest['rows'], self.latest['cols']] if self.latest else None,
                'last_info': self.last_info, 'last_circuit': self.last_circuit,
                'last_temp_c': self.last_temp_c, 'last_humidity_pct': self.last_humidity_pct,
                'hr_enabled': bool(self.hr_name),
                'hr_use': self.hr_use,
                'hr_live': self._hr_live_locked(mono),
                'hr_state': self.hr_state,
                'hr_bpm': self.hr_last['bpm'] if self.hr_last else None,
                'hr_age_ms': hr_age_ms,
                'hr_name': self.hr_name,
                'hr_address': self.hr_device.get('address'),
                'hr_battery_pct': self.hr_battery_pct,
                'hr_model': self.hr_device.get('model'),
                'hr_firmware': self.hr_device.get('firmware'),
                'hr_simulated': self.hr_simulated,
                'hr_error': self.hr_error,
                'hr_count': counts.get('hr', 0) if counts else 0,
            }
            if include_frame:
                obj['latest_frame'] = self.latest
            return obj


# ---- Heart-rate sources ---------------------------------------------------------------

class BleakHRSource:
    """Real strap over Bluetooth LE (bleak), in its own thread and asyncio loop.

    Scans for the EXACT advertised name, connects, subscribes to 0x2A37, reads Device
    Information and battery, and starts over whenever the link drops. Reports through the
    sink's hr_link / hr_info / hr_battery / hr_notification; every error is caught here.
    """
    SCAN_TIMEOUT_S = 10.0
    RETRY_S = 2.0
    ERROR_RETRY_S = 10.0
    BATTERY_POLL_S = 60.0

    def __init__(self, sink, name):
        self.sink, self.name = sink, name
        self._stopping = threading.Event()
        self._thread = self._loop = self._task = None

    def start(self):
        self._thread = threading.Thread(target=self._thread_main, name='hr-bleak', daemon=True)
        self._thread.start()

    def stop(self, timeout=3.0):
        self._stopping.set()
        loop, task = self._loop, self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass   # loop already closed
        if self._thread is not None:
            self._thread.join(timeout)

    def _thread_main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            self._task = loop.create_task(self._run())
            if self._stopping.is_set():
                self._task.cancel()
            loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass
        except BaseException as e:   # never let the HR thread die silently
            self._sink('hr_link', 'error', f'HR thread stopped: {_short(e)}')
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    def _sink(self, method, *args):
        try:
            getattr(self.sink, method)(*args)
        except Exception:
            log(f'hr: error in {method}:\n' + traceback.format_exc(limit=3))

    async def _run(self):
        try:
            from bleak import BleakClient, BleakScanner
        except ImportError:
            self._sink('hr_link', 'error', 'bleak is not installed (pip install -r requirements.txt)')
            return
        while not self._stopping.is_set():
            try:
                delay = await self._session(BleakScanner, BleakClient)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._sink('hr_link', 'error', _short(e))
                delay = self.ERROR_RETRY_S
            if not self._stopping.is_set():
                await asyncio.sleep(delay)

    async def _session(self, BleakScanner, BleakClient):
        self._sink('hr_link', 'scanning', f'looking for "{self.name}"')
        prefix = self.name.split(' ')[0]
        others = set()

        def match(device, adv):
            if hr_name_matches(self.name, adv.local_name, device.name):
                return True
            seen = adv.local_name or device.name or ''
            if prefix and seen.startswith(prefix):
                others.add(device.address)
            return False

        device = await BleakScanner.find_device_by_filter(match, timeout=self.SCAN_TIMEOUT_S)
        if device is None:
            extra = f'; {len(others)} other "{prefix} ..." device(s) nearby' if others else ''
            self._sink('hr_link', 'not_found', f'"{self.name}" not seen in a {self.SCAN_TIMEOUT_S:.0f} s scan'
                                               f'{extra}. Is Broadcast Heart Rate on?')
            return self.RETRY_S

        self._sink('hr_link', 'connecting', device.address)
        loop = asyncio.get_running_loop()
        lost = asyncio.Event()

        def on_hrm(_char, data):
            self._sink('hr_notification', bytes(data), time.monotonic_ns())

        connected = False
        try:
            async with BleakClient(device, disconnected_callback=lambda _c: loop.call_soon_threadsafe(lost.set),
                                   timeout=20.0) as client:
                connected = True
                self._sink('hr_info', {'name': self.name, 'address': device.address})
                await client.start_notify(HRM_UUID, on_hrm)
                self._sink('hr_link', 'connected', device.address)
                self._sink('hr_info', await self._read_info(client))
                battery = await self._battery(client)
                next_poll = loop.time() + self.BATTERY_POLL_S
                while not self._stopping.is_set() and not lost.is_set() and client.is_connected:
                    try:
                        await asyncio.wait_for(lost.wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        pass
                    if battery == 'poll' and loop.time() >= next_poll and client.is_connected:
                        next_poll = loop.time() + self.BATTERY_POLL_S
                        await self._read_battery(client)
        finally:
            if connected:
                self._sink('hr_link', 'disconnected', 'link lost' if lost.is_set() else 'closed')
        return self.RETRY_S

    async def _read_info(self, client):
        info = {}
        for key, uuid in DIS_UUIDS.items():
            try:
                raw = await client.read_gatt_char(uuid)
                info[key] = bytes(raw).decode('utf-8', errors='replace').rstrip('\x00').strip()
            except Exception:
                pass   # not offered
        return info

    async def _read_battery(self, client):
        try:
            raw = await client.read_gatt_char(BATTERY_UUID)
        except Exception:
            return False
        if raw:
            self._sink('hr_battery', int(raw[0]))
        return True

    async def _battery(self, client):
        """'notify', 'poll' (every BATTERY_POLL_S) or 'none'."""
        if not await self._read_battery(client):
            return 'none'
        try:
            await client.start_notify(BATTERY_UUID, lambda _c, d: d and self._sink('hr_battery', int(d[0])))
            return 'notify'
        except Exception:
            return 'poll'


class SimulatedHRSource:
    """Fake strap for --demo and tests: the same sink calls as BleakHRSource, no Bluetooth.
    Sends 0x2A37 payloads like tools/hr_monitor's ?sim (RR intervals come and go, rare artefacts)."""

    def __init__(self, sink, name='SIM HR', period_s=1.0, connect_delay_s=0.2, battery_pct=77, seed=None):
        self.sink, self.name = sink, name
        self.period_s, self.connect_delay_s, self.battery_pct = period_s, connect_delay_s, battery_pct
        self._rng = random.Random(seed)
        self._stopping = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name='hr-sim', daemon=True)
        self._thread.start()

    def stop(self, timeout=2.0):
        self._stopping.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def payload(self, t):
        rng = self._rng
        self._hr = getattr(self, '_hr', 66.0)
        self._hr += (64 + 6 * math.sin(t / 45) - self._hr) * 0.25
        bpm = max(30, min(220, round(self._hr + rng.uniform(-0.5, 0.5))))
        rr = []
        if math.sin(t / 11) + math.sin(t / 4.3) > -0.4:
            for k in range(2 if rng.random() < 0.15 else 1):
                ms = 60000 / bpm + 45 * math.sin(2 * math.pi * (t - k) / 4.6) + rng.uniform(-10, 10)
                rr.append(round(ms * 1024 / 1000))
            if rng.random() < 0.04:
                rr.append(round(330 * 1024 / 1000))   # an artefact, rejected by the rule
        return bytes([0x10 if rr else 0x00, bpm]) + b''.join(v.to_bytes(2, 'little') for v in rr)

    def _run(self):
        self.sink.hr_link('scanning', f'looking for "{self.name}" (simulated)')
        if self._stopping.wait(self.connect_delay_s):
            return
        self.sink.hr_link('connected', 'SIMULATED')
        self.sink.hr_info({'name': self.name, 'address': 'SIMULATED', 'manufacturer': 'simulated',
                           'model': 'sim', 'firmware': '--'})
        self.sink.hr_battery(self.battery_pct)
        t0 = time.monotonic()
        while not self._stopping.wait(self.period_s):
            self.sink.hr_notification(self.payload(time.monotonic() - t0))
        self.sink.hr_link('disconnected', 'stopped')


# ---- Record all / Stop all ------------------------------------------------------------

SLOT_NAMES = ('camA', 'camB')
TAKE_ID_RE = re.compile(r'[A-Za-z0-9_.-]{1,80}')
DISK_WARN_BYTES = 5e9


def open_in_finder(path):
    """Show a folder in Finder (xdg-open elsewhere). Doesn't wait for it."""
    cmd = ['open', path] if sys.platform == 'darwin' else ['xdg-open', path]
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True)
DISK_ERROR_BYTES = 1e9


class Orchestrator:
    """One take across the mat (+ HR) and the phones.

    Record all: refuse unless the mat is live and every enabled slot's phone is connected and idle
    (fail closed); start the take; set each phone's slate (scene = take id); start the phones at once;
    log every command's result and latency, and the phones' recording-state changes, to events.csv;
    record the phones in take.json's camera slots. HR never blocks a take (Capture.start warns).
    Stop all: stop the phones, then the take about stop_delay_s later.
    """

    def __init__(self, capture, cameras=None, stop_delay_s=1.0, cameras_off_reason=None, opener=None,
                 transfers=None, poses=None):
        self.capture, self.cameras = capture, cameras
        self.transfers = transfers                 # transfers.TransferManager: clips over Wi-Fi after Stop all
        self.poses = poses                         # processing.PoseManager: 2D pose, calibration, 3D
        # Extensions (live.py, playback.py): objects with name, prefixes, start(), close(), status() -> dict|None
        # (merged into /api/latest under `name`) and handle(handler, method, path, query, body) -> bool.
        self.extensions = []
        self.calibration = None                  # calibration folder (None: calibration/ next to this file)
        self.opener = opener or open_in_finder
        self.stop_delay_s = stop_delay_s
        self.cameras_off_reason = cameras_off_reason or 'Camera control is off (--no-cameras)'
        self.stopping = threading.Event()        # set at exit: preview streams end
        self._op_lock = threading.Lock()
        self.op = None
        self.last_op = None
        self._take_slots = {}       # slot -> camera key, for the take this orchestrator started
        self._seen_recording = set()
        self._phone_start = {}      # slot -> camera_recording extra (system_timecode...)
        self._start_sent_unix = {}  # slot -> host unix ns when the start command was sent
        self._starting = False
        self._disk = (0.0, None, None)
        if cameras is not None:
            cameras.listener = self.on_camera_event

    # -- camera events (camera thread)
    def on_camera_event(self, slot, key, event, label, extra):
        if slot is None:
            return
        self.capture.log_event(event, slot, label)
        if event == 'camera_recording' and extra.get('recording') and slot in self._take_slots \
                and self.capture.active:
            self._seen_recording.add(slot)
            if slot not in self._phone_start and 'system_timecode' in extra:
                self._phone_start[slot] = extra
                if not self._starting:
                    self._write_phone_start(slot)

    def _write_phone_start(self, slot):
        e = self._phone_start.get(slot)
        if not e:
            return
        info = {'system_timecode': e['system_timecode'], 'unix_s': e.get('phone_start_unix_s')}
        if e.get('phone_start_unix_s'):
            info['local'] = datetime.fromtimestamp(e['phone_start_unix_s']).astimezone().isoformat(
                timespec='milliseconds')
            sent = self._start_sent_unix.get(slot)
            if sent:
                info['minus_start_command_s'] = round(e['phone_start_unix_s'] - sent / 1e9, 3)
        self.capture.update_take(cameras={slot: {'phone_start': info}})

    # -- readiness and warnings
    def readiness(self, status=None):
        st = status or self.capture.status()
        reasons = []
        if not st['pressure_live']:
            reasons.append('Mat offline: ' + (st['serial_error'] or 'no recent frames'))
        if self.cameras is not None:
            reasons += [why for ok, why in self.cameras.readiness().values() if not ok]
        return {'ok': not reasons, 'reasons': reasons}

    def disk(self):
        now = time.monotonic()
        if now - self._disk[0] > 2.0:
            path = self.capture.output
            while not path.exists() and path != path.parent:
                path = path.parent
            try:
                usage = shutil.disk_usage(path)
                self._disk = (now, usage.free, usage.total)
            except OSError:
                self._disk = (now, None, None)
        return self._disk[1], self._disk[2]

    def camera_snapshot(self):
        if self.cameras is not None:
            return self.cameras.snapshot()
        return {'available': False, 'off': True, 'loading': False, 'error': self.cameras_off_reason,
                'demo': False, 'discovery': {'state': 'off', 'error': None, 'found': 0, 'since_s': 0},
                'slots': {s: {'slot': s, 'enabled': False, 'assigned_name': None, 'assigned_key': None,
                              'key': None} for s in SLOT_NAMES},
                'list': []}

    def live_warnings(self, st, snap):
        out = []
        if not st['pressure_live']:
            out.append({'level': 'error', 'code': 'mat_offline', 'slot': None,
                        'text': 'Mat offline: ' + (st['serial_error'] or 'no recent frames')})
        if st['hr_enabled'] and st.get('hr_use', True) and not st['hr_live']:
            why = st['hr_state'] + (f": {st['hr_error']}" if st['hr_error'] else '')
            out.append({'level': 'warn', 'code': 'hr_not_live', 'slot': None, 'text': f'Heart rate not live ({why})'})
        for stream, err in (st.get('write_errors') or {}).items():
            out.append({'level': 'error', 'code': 'write_error', 'slot': None, 'text': f'Write error ({stream}): {err}'})
        if self.cameras is None:
            out.append({'level': 'info', 'code': 'cameras_off', 'slot': None, 'text': self.cameras_off_reason})
        else:
            import cameras as cameras_mod
            out += cameras_mod.camera_warnings(snap, st['active'], tuple(self._take_slots))
        if self.transfers is not None:
            for j in self.transfers.failures():
                out.append({'level': 'warn', 'code': 'transfer_failed', 'slot': j['slot'],
                            'text': f"{j['slot']} clip of {j['take_id']} not copied: {j['detail'] or j['error']}"})
            for cam in snap.get('list') or []:
                w = cam.get('wifi') or {}
                if cam.get('slot') and w.get('state') == 'needs_pairing' \
                        and (snap['slots'].get(cam['slot']) or {}).get('enabled'):
                    out.append({'level': 'info', 'code': 'wifi_pairing', 'slot': cam['slot'],
                                'text': f"{cam['slot']} ({cam['name']}): Wi-Fi transfer needs one-time pairing"})
        free, _ = self.disk()
        if free is not None and free < DISK_WARN_BYTES:
            out.append({'level': 'error' if free < DISK_ERROR_BYTES else 'warn', 'code': 'disk_low', 'slot': None,
                        'text': f'Mac disk almost full: {free / 1e9:.1f} GB free'})
        return out

    def status(self, include_frame=False):
        """Capture.status plus the dashboard's view of the cameras, warnings and readiness."""
        st = self.capture.status(include_frame)
        snap = self.camera_snapshot()
        tr = self.transfers
        if tr is not None:
            for cam in snap.get('list') or []:
                cam['wifi'] = tr.wifi_status(cam)
        free, total = self.disk()
        op = self.op
        st.update({
            'server': {'demo': self.capture.demo, 'time_unix_ms': time.time_ns() // 1_000_000,
                       'mono_s': time.monotonic_ns() / 1e9, 'output': str(self.capture.output),
                       'disk_free_bytes': free, 'disk_total_bytes': total},
            'op': None if op is None else {'kind': op['kind'], 'since_s': round(time.monotonic() - op['since'], 2)},
            'last_op': self.last_op,
            'warnings': self.live_warnings(st, snap),
            'ready': self.readiness(st),
            'hr_seq': self.capture.hr_seq,
            'cameras': snap,
            'transfers': ({k: v for k, v in tr.snapshot().items() if k != 'jobs'} if tr is not None
                          else {'available': False, 'error': 'off', 'active': 0}),
            'pipeline': self.pipeline_summary(),
        })
        for x in self.extensions:
            try:
                st[x.name] = x.status()
            except Exception as e:
                st[x.name] = {'error': _short(e)}
        return st

    def pipeline_summary(self):
        import processing
        out = processing.pipeline_summary(self.transfers, self.poses)
        out['pose_available'] = self.poses is not None and self.poses.available
        out['pose_error'] = None if self.poses is None else self.poses.error
        return out

    def pipeline(self):
        """Per take, every stage (copies, 2D pose, calibration, 3D) for the takes the queues know about."""
        import processing
        ids = set(self.pipeline_summary()['takes'])
        if self.poses is not None:
            ids |= set(self.poses.jobs)
        if self.transfers is not None:
            ids |= {k[0] for k in self.transfers.jobs}
        takes = []
        for take_id in ids:
            folder = self.capture.output / take_id
            try:
                m = json.loads((folder / FILES['manifest']).read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            takes.append({'take_id': take_id, 'started_at': m.get('started_at'),
                          'anchor': m['clock']['anchor_unix_ns'],
                          'stages': processing.take_stages(m, folder, self.transfers, self.poses, self.cameras)})
        takes.sort(key=lambda t: t.pop('anchor'), reverse=True)
        return {'summary': self.pipeline_summary(), 'takes': takes[:30]}

    # -- Record all
    def record_all(self, source='dashboard', subject=None):
        """(http code, reply)."""
        return self._exclusive('starting', 'record_all', lambda: self._record_all(source, subject))

    def stop_all(self, source='dashboard'):
        return self._exclusive('stopping', 'stop_all', lambda: self._stop_all(source))

    def _exclusive(self, kind, name, fn):
        if not self._op_lock.acquire(blocking=False):
            busy = self.op['kind'] if self.op else 'busy'
            return 409, {'ok': False, 'message': f'Busy ({busy}); try again in a moment'}
        try:
            self.op = {'kind': kind, 'since': time.monotonic()}
            try:
                code, reply = fn()
            except Exception as e:
                log(f'{name} failed:\n' + traceback.format_exc(limit=5))
                code, reply = 500, {'ok': False, 'message': f'{name} failed: {_short(e)}'}
            self.last_op = {'kind': name, 'ok': bool(reply.get('ok')), 'message': reply.get('message', ''),
                            'at_unix_ms': time.time_ns() // 1_000_000}
            return code, reply
        finally:
            self.op = None
            self._op_lock.release()

    def _record_all(self, source, subject=None):
        cap, cams = self.capture, self.cameras
        if cap.active:
            return 409, {'ok': False, 'message': f'Already recording {cap.take_id}; press Stop all first',
                         'reasons': []}
        ready = self.readiness()
        if not ready['ok']:
            message = 'Not started: ' + '; '.join(ready['reasons'])
            log(message)
            return 409, {'ok': False, 'message': message, 'reasons': ready['reasons']}
        slots = cams.enabled_slots() if cams is not None else []
        initial = {}
        if cams is not None:
            for slot in SLOT_NAMES:
                if slot in slots:
                    d = cams.slot_details(slot) or {}
                    initial[slot] = {'enabled': True, 'status': 'starting', 'device': d.get('device'),
                                     'recording_format': d.get('recording_format'),
                                     'frame_rate': d.get('frame_rate'),
                                     'lens': d.get('lens'), 'zoom': d.get('zoom'),
                                     'battery_pct_at_start': d.get('battery_pct'),
                                     'storage_free_bytes_at_start': d.get('storage_free_bytes'),
                                     'storage_runtime_s_at_start': d.get('storage_runtime_s')}
                else:
                    cfg = cams.config.slots[slot]
                    initial[slot] = {'enabled': False, 'status': 'disabled',
                                     'device': {'name': cfg['name']} if cfg['name'] else None}
        self._take_slots = {s: getattr(cams._resolve(s), 'key', None) for s in slots} if cams is not None else {}
        self._seen_recording, self._phone_start, self._start_sent_unix = set(), {}, {}
        self._starting = True
        try:
            ok, message = cap.start(source, cameras=initial or None,
                                    camera_control='session_server.py' if cams is not None else None,
                                    subject=subject)
            if not ok:
                self._take_slots = {}
                return 409, {'ok': False, 'message': message, 'reasons': [message]}
            take_id = cap.take_id
            warnings = list(cap.status()['take_warnings'])
            results = {}
            if slots:
                try:
                    results = cams.start_recording(slots, take_id, source)
                except Exception as e:
                    results = {s: {'error': f'start failed: {_short(e)}'} for s in slots}
                updates, warn = self._start_updates(results)
                cap.update_take(cameras=updates, warnings=warn)
                warnings += warn
        finally:
            self._starting = False
        for slot in list(self._phone_start):
            self._write_phone_start(slot)
        started = [s for s in slots if results.get(s, {}).get('confirmed')]
        message = f'Recording {take_id}' + (f" with {', '.join(started)}" if started else ' (mat only)' if not slots
                                            else ' (no phone confirmed recording)')
        log(message + (f" | WARNING: {' '.join(warnings)}" if warnings else ''))
        return 200, {'ok': True, 'take_id': take_id, 'folder': str(cap.folder), 'message': message,
                     'warnings': warnings, 'cameras': _plain(results)}

    def _start_updates(self, results):
        updates, warnings = {}, []
        anchor_unix = self.capture._manifest['clock']['anchor_unix_ns']
        for slot, r in results.items():
            upd = {}
            sl = r.get('slate')
            if sl:
                upd['slate'] = {'scene_sent': sl['scene'], 'status': sl['status'], 'latency_ms': sl['latency_ms']}
                if not sl['status'].endswith('_OK'):
                    warnings.append(f"{slot}: slate not set ({sl['status']}), so the clip doesn't carry the take id")
            st = r.get('start')
            if st:
                sent_t = self.capture.take_t_ns(st['sent_mono_ns'])
                upd['start'] = {'status': st['status'], 'sent_t_ns': sent_t,
                                'answered_t_ns': self.capture.take_t_ns(st['answered_mono_ns']),
                                'latency_ms': st['latency_ms'], 'confirmed': bool(r.get('confirmed'))}
                if sent_t is not None:
                    self._start_sent_unix[slot] = anchor_unix + sent_t
            if r.get('confirmed'):
                upd['status'] = 'recording'
                self._seen_recording.add(slot)
            else:
                upd['status'] = 'start_failed'
                why = st['status'] if st else r.get('error', 'no answer')
                warnings.append(f'{slot} did not start recording ({why}). The take goes on without it; '
                                'press Stop all to end the take.')
            updates[slot] = upd
        return updates, warnings

    # -- Stop all
    def _stop_all(self, source, stop_delay_s=None):
        cap, cams = self.capture, self.cameras
        delay = self.stop_delay_s if stop_delay_s is None else stop_delay_s
        take_active = cap.active
        slots = set(cams.recording_slots()) if cams is not None else set()
        if take_active:
            slots |= set(self._take_slots)
        slots = sorted(slots)
        if not take_active and not slots:
            return 409, {'ok': False, 'message': 'Nothing is recording'}
        results = {}
        t_sent = time.monotonic()
        if slots:
            try:
                results = cams.stop_recording(slots, source, confirm_s=delay)
            except Exception as e:
                results = {s: {'error': f'stop failed: {_short(e)}'} for s in slots}
        remaining = delay - (time.monotonic() - t_sent)
        if remaining > 0:
            time.sleep(remaining)      # the take outlasts the phones' clips by about this much
        warnings = []
        still = [s for s in slots if (cams.slot_details(s) or {}).get('recording')] if cams is not None else []
        for s in still:
            warnings.append(f'{s} still reports recording after Stop all: stop it on the phone')
        if not take_active:
            message = f"Stopped {', '.join(slots)} (no take was running)"
            return 200, {'ok': True, 'message': message, 'take_id': None, 'folder': None, 'warnings': warnings,
                         'cameras': _plain(results)}
        if cams is not None and self._take_slots:
            updates = {}
            for slot in self._take_slots:
                d = cams.slot_details(slot) or {}
                r = results.get(slot, {})
                upd = {'battery_pct_at_stop': d.get('battery_pct'),
                       'storage_free_bytes_at_stop': d.get('storage_free_bytes'),
                       'storage_runtime_s_at_stop': d.get('storage_runtime_s'),
                       'slate_scene_at_stop': d.get('slate_scene')}
                if r.get('stop'):
                    st = r['stop']
                    upd['stop'] = {'status': st['status'], 'sent_t_ns': cap.take_t_ns(st['sent_mono_ns']),
                                   'answered_t_ns': cap.take_t_ns(st['answered_mono_ns']),
                                   'latency_ms': st['latency_ms'], 'confirmed': bool(r.get('confirmed'))}
                elif r.get('error'):
                    upd['stop'] = {'status': r['error']}
                if slot in still:
                    upd['status'] = 'still_recording'
                elif slot in self._seen_recording:
                    upd['status'] = 'recorded'
                    upd['recorded_duration_s'] = d.get('recorded_duration_s')
                else:
                    upd['status'] = 'not_recorded'
                updates[slot] = upd
            cap.update_take(cameras=updates, warnings=warnings)
        elif warnings:
            cap.update_take(warnings=warnings)
        ok, message = cap.stop(source)
        take_id = cap.take_id
        self._take_slots = {}
        if ok:
            message = f'Saved {take_id}' + (' (with warnings)' if warnings else '') + f' in {message}'
            if self.transfers is not None and source != 'server_exit':
                try:
                    n = self.transfers.queue_take(take_id)
                except Exception as e:
                    n = 0
                    log(f'transfer: could not queue {take_id}: {_short(e)}')
                if n:
                    message += f'; copying {n} clip(s) over Wi-Fi'
        log(message)
        return (200 if ok else 409), {'ok': ok, 'message': message, 'take_id': take_id,
                                      'folder': str(cap.folder) if cap.folder else None,
                                      'warnings': warnings, 'cameras': _plain(results)}

    # -- pose settings (calibration/pose_settings.json): the offline pipeline reads them per take, live at once
    def calibration_dir(self):
        return self.calibration if self.calibration is not None else HERE / 'calibration'

    def current_pose_settings(self):
        import pose_settings
        return pose_settings.load(self.calibration_dir())

    def pose_settings(self):
        import pose_settings
        path = pose_settings.path_for(self.calibration_dir())
        return {'settings': pose_settings.load(self.calibration_dir()), 'defaults': dict(pose_settings.DEFAULTS),
                'schema': pose_settings.schema(), 'saved': path.exists(),
                'pose_available': self.poses is not None and self.poses.available}

    def save_pose_settings(self, values, reset=False):
        import pose_settings
        try:
            saved = pose_settings.save(self.calibration_dir(), {} if reset else values)
        except OSError as e:
            return 500, {'ok': False, 'message': f'Could not save the pose settings: {_short(e)}'}
        self.apply_live_settings(saved)
        log('pose settings ' + ('reset to defaults' if reset else 'saved'))
        return 200, {'ok': True, 'settings': saved,
                     'message': ('Pose settings reset to defaults' if reset else 'Pose settings saved')
                     + ': live 3D uses them now; takes use them when (re)processed'}

    def apply_live_settings(self, values=None):
        import pose_settings
        values = values if values is not None else pose_settings.load(self.calibration_dir())
        for x in self.extensions:
            apply = getattr(x, 'apply_settings', None)
            if apply is not None:
                try:
                    apply(dict(values))
                except Exception:
                    log(f'{getattr(x, "name", x)}: applying the pose settings failed:\n' + traceback.format_exc(limit=3))

    def reprocess_all(self):
        if self.poses is None:
            return 409, {'ok': False, 'message': '3D pose is off'}
        if not self.poses.available:
            return 409, {'ok': False, 'message': self.poses.error}
        n = self.poses.reprocess_all()
        return 200, {'ok': True, 'queued': n,
                     'message': f'{n} take(s) queued to reprocess with the current settings' if n
                     else 'No takes to reprocess'}

    # -- Finder
    def reveal(self, take_id=None):
        """Open a take folder (or, without take_id, the sessions folder) in Finder. Only folders directly
        inside the output folder, named like a take id: no paths, no '..', no symlinks out. (code, reply)"""
        root = self.capture.output
        if take_id is None:
            target = root
            if not target.is_dir():
                return 404, {'ok': False, 'message': f'No sessions folder yet ({root})'}
        else:
            if not TAKE_ID_RE.fullmatch(take_id) or take_id in ('.', '..'):
                return 400, {'ok': False, 'message': 'Invalid take id'}
            target = root / take_id
            try:
                real = target.resolve(strict=True)
            except (OSError, RuntimeError):
                return 404, {'ok': False, 'message': f'No take folder {take_id}'}
            if real.parent != root or not real.is_dir() or target.is_symlink():
                return 404, {'ok': False, 'message': f'No take folder {take_id}'}
        try:
            self.opener(str(target))
        except Exception as e:
            return 500, {'ok': False, 'message': f'Could not open {target}: {_short(e)}'}
        return 200, {'ok': True, 'message': f'Opened {target}'}

    def set_subject(self, take_id, subject):
        """Who was on the mat in a take (take.json subject), e.g. for takes recorded before there was a field.
        (code, reply)"""
        root = self.capture.output
        if not TAKE_ID_RE.fullmatch(take_id or '') or take_id in ('.', '..'):
            return 400, {'ok': False, 'message': 'Invalid take id'}
        folder = root / take_id
        if folder.is_symlink() or not (folder / FILES['manifest']).is_file():
            return 404, {'ok': False, 'message': f'No take {take_id}'}
        try:
            value = self.capture.set_subject(folder, subject)
        except (OSError, ValueError) as e:
            return 500, {'ok': False, 'message': f'Could not update {take_id}: {_short(e)}'}
        log(f'take {take_id}: subject set')
        return 200, {'ok': True, 'subject': value, 'message': f'{take_id}: subject ' + (value or 'cleared')}

    # -- exit
    def shutdown(self):
        """Stop the phones of a running take, close the take, then close every phone session cleanly."""
        self.stopping.set()
        got = self._op_lock.acquire(timeout=20)
        try:
            if self.cameras is not None and self.capture.active and self._take_slots:
                try:
                    self._stop_all('server_exit', stop_delay_s=0.5)
                except Exception:
                    log('exit: stopping the phones failed:\n' + traceback.format_exc(limit=3))
            for x in self.extensions:
                try:
                    x.close()
                except Exception:
                    log(f'exit: closing {getattr(x, "name", x)} failed:\n' + traceback.format_exc(limit=3))
            self.capture.close()
            if self.poses is not None:
                self.poses.close()               # an unfinished take is processed again next time
            if self.transfers is not None:
                self.transfers.close()           # a copy in progress resumes from its .part next time
            if self.cameras is not None:
                self.cameras.close()
        finally:
            if got:
                self._op_lock.release()


def _plain(results):
    """Command results without the monotonic stamps (for HTTP replies)."""
    out = {}
    for slot, r in (results or {}).items():
        out[slot] = {k: ({kk: vv for kk, vv in v.items() if not kk.endswith('_mono_ns')} if isinstance(v, dict) else v)
                     for k, v in r.items()}
    return out


def list_takes(output, limit=12, capture=None, transfers=None, poses=None, cameras=None, current_settings=None):
    """The newest take folders (by take id: T0001, T0002, ...), summarised for the dashboard. Not by take.json time:
    reprocessing a take or setting its subject rewrites take.json and would move an old take to the top."""
    import processing
    root = Path(output)
    try:
        folders = [p for p in root.iterdir() if p.is_dir() and (p / FILES['manifest']).is_file()]
    except OSError:
        return []
    folders.sort(key=lambda p: p.name, reverse=True)
    live = capture.status() if capture is not None else None
    out = []
    for folder in folders[:max(1, min(limit, 5000))]:
        try:
            m = json.loads((folder / FILES['manifest']).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            out.append({'take_id': folder.name, 'folder': str(folder), 'error': 'unreadable take.json'})
            continue
        take_id = m.get('take_id') or folder.name
        active = bool(live and live['active'] and live['take_id'] == take_id
                      and live['session_folder'] == str(folder))
        counts = {s.get('name'): s.get('count') for s in m.get('streams') or []}
        if active:
            counts.update(live['take_counts'] or {})
        cams = {}
        live_tr = transfers.take_overlay(take_id) if transfers is not None else {}
        for slot in SLOT_NAMES:
            c = (m.get('cameras') or {}).get(slot) or {}
            f = c.get('file') or f'{take_id}_{slot}.mov'
            t = c.get('transfer') or {}
            clips = t.get('clips') or []
            tr = {'status': t.get('status'), 'error': t.get('error'), 'clips': len(clips),
                  'bytes': sum(e.get('size_bytes') or 0 for e in clips),
                  'mb_per_s': next((e.get('mb_per_s') for e in clips if e.get('mb_per_s')), None)} if t else None
            if slot in live_tr and live_tr[slot]['status'] not in ('done',):
                v = live_tr[slot]
                tr = {**(tr or {}), 'status': v['status'], 'detail': v['detail'], 'pct': v['pct'],
                      'mb_per_s': v['mb_per_s'], 'retry_in_s': v['retry_in_s'], 'error': v['error'],
                      'clip_index': v['clip_index'], 'clip_count': v['clip_count'], 'link': v.get('link')}
            cams[slot] = {'enabled': c.get('enabled'), 'device_name': (c.get('device') or {}).get('name'),
                          'status': c.get('status'), 'file': f, 'file_present': (folder / f).exists(),
                          'original_name': c.get('original_name'), 'transfer': tr}
        out.append({'take_id': take_id, 'folder': str(folder), 'started_at': m.get('started_at'),
                    'stopped_at': m.get('stopped_at'),
                    'duration_s': live['take_elapsed_s'] if active else m.get('duration_s'),
                    'active': active, 'complete': m.get('stopped_at') is not None,
                    'record_source': m.get('record_source'), 'subject': m.get('subject'),
                    'counts': {k: counts.get(k) for k in ('pressure', 'hr', 'env', 'events')},
                    'warnings': list(m.get('warnings') or []), 'cameras': cams,
                    'stages': [] if active else processing.take_stages(m, folder, transfers, poses, cameras),
                    'pose': dict({k: (m.get('pose') or {}).get(k) for k in ('status', 'error', 'finished_at')},
                                 quality=processing.pose_readout(m['pose'], current_settings))
                    if m.get('pose') else None})
    return out


# ---- HTTP -----------------------------------------------------------------------------

PAGE = r'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Pressure session (simple)</title>
<style>body{max-width:1000px;margin:32px auto;padding:0 22px;background:#111823;color:#e9f1f5;font:15px system-ui}header{display:flex;justify-content:space-between;flex-wrap:wrap}button{border:0;border-radius:8px;padding:10px 16px;background:#6ca9a3;color:#071b20;font-size:15px;cursor:pointer}button.red{background:#e19b97}button:disabled{opacity:.4}#heat{width:100%;border:1px solid #4b6070;background:#091017;image-rendering:pixelated}pre{white-space:pre-wrap;background:#1a2532;padding:14px;border-radius:8px;font-size:12px}p{line-height:1.5;color:#bac8cf}strong{color:#f3fafb}</style>
<header><div><h1>Pressure mat</h1><p>Simple fallback page: mat + heart rate only</p></div><div><button id="start">Start pressure session</button> <button id="mark">Mark event</button> <button class="red" id="stop">Stop</button></div></header>
<p><strong>Camera recording:</strong> use <b>Record all</b> / <b>Stop all</b> on the <a href="/" style="color:#6ca9a3">dashboard</a>, which also starts both iPhones. These buttons record the mat (and heart rate) only. Videos remain on the iPhones until transferred.</p><canvas id="heat" width="640" height="180"></canvas><pre id="status">Connecting…</pre>
<p><strong>Sync event:</strong> physically tap/press the mat in sight of BOTH cameras near the beginning and end of the take. Later match the pressure spike to a camera frame in each original clip. A computer button alone is not a shared physical sync event.</p>
<script>async function post(route,body={}){const r=await fetch('/api/'+route,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const j=await r.json();if(!j.ok)alert(j.message||'Operation failed');refresh()}
start.onclick=()=>post('start',{source:'web'});stop.onclick=()=>post('stop',{source:'web'});mark.onclick=()=>post('mark',{source:'web',label:prompt('Event label','mat_tap')||'mat_tap'});
async function refresh(){try{const j=await (await fetch('/api/latest')).json();status.textContent=JSON.stringify({...j,latest_frame:j.latest_frame?{rows:j.latest_frame.rows,cols:j.latest_frame.cols,units:j.latest_frame.units}:null},null,2);start.disabled=j.active;stop.disabled=!j.active;mark.disabled=!j.active;const f=j.latest_frame;if(f){const c=document.querySelector('#heat');c.width=f.cols;c.height=f.rows;const x=c.getContext('2d');const data=x.createImageData(f.cols,f.rows);const hi=Math.max(300,Math.min(f.saturation_mv||3000,3300));for(let i=0;i<f.values.length;i++){let v=Math.min(1,f.values[i]/hi);let k=4*i;data.data[k]=Math.round(20+220*v);data.data[k+1]=Math.round(35+175*v);data.data[k+2]=Math.round(52+110*v);data.data[k+3]=255;}x.putImageData(data,0,0)}}catch(e){status.textContent=String(e)}}setInterval(refresh,300);refresh()</script></html>'''


HERE = Path(__file__).resolve().parent
LOCAL_HOSTS = ('127.0.0.1', 'localhost', '::1')
QUIET_PATHS = ('/api/latest', '/api/status', '/api/hr_history', '/api/takes', '/api/cameras', '/api/pipeline',
               '/api/transfers', '/preview/', '/static/', '/api/live', '/api/playback/')
MJPEG_BOUNDARY = b'mdeframe'
MJPEG_IDLE_S = 15.0       # end a preview stream after this long without a picture; the page reconnects


def make_handler(capture, orch=None):
    """HTTP handler class. `orch` (Orchestrator) adds the dashboard, cameras and Record all / Stop all;
    without it the recorder serves the mat API only (tests, and the CineRemote patch path)."""
    if orch is None:
        orch = Orchestrator(capture, None)

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code, obj, content_type='application/json'):
            blob = (obj if isinstance(obj, str) else json.dumps(obj)).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', content_type + '; charset=utf-8')
            self.send_header('Content-Length', str(len(blob)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(blob)

        def _redirect(self, location):
            self.send_response(302)
            self.send_header('Location', location)
            self.send_header('Content-Length', '0')
            self.end_headers()

        def _host_ok(self):
            """Only pages served from this machine may talk to the recorder (DNS rebinding, CSRF)."""
            host = self.headers.get('Host')
            if host:
                name = host[1:].split(']')[0] if host.startswith('[') else host.rsplit(':', 1)[0]
                if name not in LOCAL_HOSTS:
                    return False
            origin = self.headers.get('Origin')
            if origin is not None and self.command == 'POST':
                try:
                    return urlparse(origin).hostname in LOCAL_HOSTS
                except ValueError:
                    return False
            return True

        def _file(self, name):
            path = HERE / name
            if not path.exists():
                return None
            return path.read_text(encoding='utf-8')

        def _extension(self, path):
            return next((x for x in orch.extensions if path.startswith(tuple(x.prefixes))), None)

        def do_GET(self):
            if not self._host_ok():
                return self._reply(403, {'ok': False, 'message': 'forbidden'})
            url = urlparse(self.path)
            query = parse_qs(url.query)
            m = re.fullmatch(r'/static/([a-z0-9_-]{1,40}\.(js|css))', url.path)
            if m:
                f = HERE / 'static' / m.group(1)
                if not f.is_file():
                    return self._reply(404, '/* missing */', 'text/javascript' if m.group(2) == 'js' else 'text/css')
                return self._reply(200, f.read_text(encoding='utf-8'),
                                   'text/javascript' if m.group(2) == 'js' else 'text/css')
            ext = self._extension(url.path)
            if ext is not None:
                try:
                    if ext.handle(self, 'GET', url.path, query, None):
                        return
                except (BrokenPipeError, ConnectionResetError):
                    return
                return self._reply(404, {'error': 'not_found'})
            if url.path in ('/', '/dashboard'):
                if 'bridge=1' in url.query:            # old bookmarks of the mat viewer
                    return self._redirect('/viewer?bridge=1')
                page = self._file('dashboard.html')
                return self._reply(200, page if page is not None else PAGE, 'text/html')
            if url.path == '/viewer':
                # The original viewer uses the recorder only when opened with ?bridge=1.
                if 'bridge=1' not in url.query:
                    return self._redirect('/viewer?bridge=1')
                page = self._file('original_viewer.html')
                return self._reply(200, page if page is not None else PAGE, 'text/html')
            if url.path == '/simple':
                return self._reply(200, PAGE, 'text/html')
            if url.path == '/api/status':
                return self._reply(200, orch.status())
            if url.path == '/api/latest':
                return self._reply(200, orch.status(include_frame=True))
            if url.path == '/api/cameras':
                return self._reply(200, orch.camera_snapshot())
            if url.path == '/api/pipeline':
                return self._reply(200, orch.pipeline())
            if url.path == '/api/pose_settings':
                return self._reply(200, orch.pose_settings())
            if url.path == '/api/transfers':
                tr = orch.transfers
                return self._reply(200, tr.snapshot() if tr is not None else {'available': False, 'error': 'off',
                                                                               'jobs': []})
            if url.path == '/api/hr_history':
                try:
                    since = int(query.get('since', ['0'])[0])
                except ValueError:
                    since = 0
                return self._reply(200, capture.hr_history_since(since))
            if url.path == '/api/takes':
                try:
                    limit = int(query.get('limit', ['12'])[0])
                except ValueError:
                    limit = 12
                return self._reply(200, {'takes': list_takes(capture.output, limit, capture, orch.transfers,
                                                             orch.poses, orch.cameras, orch.current_pose_settings())})
            m = re.fullmatch(r'/preview/(camA|camB)\.(mjpg|jpg)', url.path)
            if m:
                return self._preview(m.group(1), m.group(2) == 'mjpg')
            return self._reply(404, {'error': 'not_found'})

        def _preview(self, slot, stream):
            cams = orch.cameras
            if not stream:
                enc = cams.preview(slot) if cams is not None else None
                jpeg = enc.latest()[1] if enc is not None else None
                if jpeg is None:
                    self.send_response(204)
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'image/jpeg')
                self.send_header('Content-Length', str(len(jpeg)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(jpeg)
                return
            self.close_connection = True
            self.send_response(200)
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=' + MJPEG_BOUNDARY.decode())
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            enc_seen, seq, last_sent = None, None, time.monotonic()
            try:
                while not orch.stopping.is_set():
                    enc = cams.preview(slot) if cams is not None else None   # follows slot reassignment
                    if enc is None:
                        if time.monotonic() - last_sent > MJPEG_IDLE_S:
                            return
                        orch.stopping.wait(0.5)
                        continue
                    if enc is not enc_seen:
                        enc_seen, seq = enc, None
                    new_seq, jpeg = enc.wait_newer(seq, 1.0) if seq is not None else enc.latest()
                    if new_seq == seq or jpeg is None:
                        seq = new_seq
                        if time.monotonic() - last_sent > MJPEG_IDLE_S:
                            return
                        if jpeg is None:
                            orch.stopping.wait(0.2)
                        continue
                    seq = new_seq
                    self.wfile.write(b'--' + MJPEG_BOUNDARY + b'\r\nContent-Type: image/jpeg\r\nContent-Length: '
                                     + str(len(jpeg)).encode() + b'\r\n\r\n' + jpeg + b'\r\n')
                    self.wfile.flush()
                    last_sent = time.monotonic()
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                return

        def do_POST(self):
            if not self._host_ok():
                return self._reply(403, {'ok': False, 'message': 'forbidden'})
            path = urlparse(self.path).path
            known = ('/api/start', '/api/stop', '/api/mark', '/api/record_all', '/api/stop_all',
                     '/api/sessions/reveal', '/api/transfers/retry', '/api/transfers/scan',
                     '/api/transfers/find_pairing', '/api/pose/reprocess', '/api/pose/reprocess_all',
                     '/api/pose_settings', '/api/pose_settings/reset', '/api/mat/link', '/api/hr/use')
            reveal = re.fullmatch(r'/api/takes/([^/]+)/reveal', path)
            subject = re.fullmatch(r'/api/takes/([^/]+)/subject', path)
            ext = self._extension(path)
            if path not in known and not reveal and not subject and not ext and not path.startswith('/api/cameras/'):
                return self._reply(404, {'ok': False, 'message': 'unknown_route'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length > 4096:
                    return self._reply(413, {'ok': False, 'message': 'request too large'})
                body = json.loads(self.rfile.read(length) or b'{}')
                if not isinstance(body, dict):
                    raise ValueError('Expected JSON object')
            except (ValueError, UnicodeDecodeError) as e:
                return self._reply(400, {'ok': False, 'message': str(e)})
            source = str(body.get('source', 'api'))[:60]
            if ext is not None:
                if ext.handle(self, 'POST', path, {}, body):
                    return
                return self._reply(404, {'ok': False, 'message': 'unknown_route'})
            if reveal or path == '/api/sessions/reveal':
                code, reply = orch.reveal(unquote(reveal.group(1)) if reveal else None)
                return self._reply(code, reply)
            if subject:
                code, reply = orch.set_subject(unquote(subject.group(1)), body.get('subject'))
                return self._reply(code, reply)
            if path == '/api/record_all':
                code, reply = orch.record_all(source, body.get('subject'))
                return self._reply(code, reply)
            if path == '/api/stop_all':
                code, reply = orch.stop_all(source)
                return self._reply(code, reply)
            if path.startswith('/api/cameras/'):
                return self._camera_command(path.rsplit('/', 1)[1], body)
            if path in ('/api/pose_settings', '/api/pose_settings/reset'):
                values = body.get('settings')
                if path == '/api/pose_settings' and not isinstance(values, dict):
                    return self._reply(400, {'ok': False, 'message': 'expected {"settings": {...}}'})
                code, reply = orch.save_pose_settings(values or {}, reset=path.endswith('/reset'))
                return self._reply(code, reply)
            if path == '/api/pose/reprocess_all':
                code, reply = orch.reprocess_all()
                return self._reply(code, reply)
            if path == '/api/pose/reprocess':
                if orch.poses is None:
                    return self._reply(409, {'ok': False, 'message': '3D pose is off'})
                ok, msg = orch.poses.reprocess(str(body.get('take_id', ''))[:80])
                return self._reply(200 if ok else 409, {'ok': ok, 'message': msg})
            if path.startswith('/api/transfers/'):
                tr = orch.transfers
                if tr is None:
                    return self._reply(409, {'ok': False, 'message': 'Wi-Fi transfer is off'})
                action = path.rsplit('/', 1)[1]
                if action == 'retry':
                    ok, msg = tr.retry(str(body.get('take_id', ''))[:80], body.get('slot'))
                elif action == 'scan':
                    ok, msg = tr.scan()
                else:
                    key = body.get('key')
                    ok, msg = tr.find_pairing(str(key)[:200] if key else None, log_scan=bool(body.get('log', True)))
                return self._reply(200 if ok else 409, {'ok': ok, 'message': msg})
            if path == '/api/hr/use':
                ok, msg = capture.set_hr_use(body.get('enabled'))
                return self._reply(200 if ok else 409, {'ok': ok, 'message': msg, 'status': capture.status()})
            if path == '/api/mat/link':
                ok, msg = capture.set_link(str(body.get('link', '')))
                return self._reply(200 if ok else 409, {'ok': ok, 'message': msg, 'status': capture.status()})
            if path == '/api/start':
                ok, msg = capture.start(source, body.get('take_id'), subject=body.get('subject'))
            elif path == '/api/stop':
                ok, msg = capture.stop(source)
            else:
                ok, msg = capture.mark(str(body.get('label', 'mat_tap'))[:80], source)
            status = capture.status()
            warnings = status['take_warnings'] if path == '/api/start' and ok else []
            return self._reply(200 if ok else 409, {
                'ok': ok, 'message': msg, 'take_id': status.get('take_id'),
                'folder': status.get('session_folder'), 'warnings': warnings, 'status': status})

        def _camera_command(self, action, body):
            cams = orch.cameras
            if cams is None:
                return self._reply(409, {'ok': False, 'message': orch.cameras_off_reason})
            key = body.get('key')
            key = str(key)[:200] if key not in (None, '') else None
            extra = {}
            try:
                if action == 'connect':
                    password = body.get('password')
                    password = str(password) if password not in (None, '') else None
                    ok, msg, needs = cams.connect(key, password, bool(body.get('remember', True)))
                    extra['needs_password'] = needs
                elif action == 'disconnect':
                    ok, msg = cams.disconnect(key)
                elif action == 'identify':
                    ok, msg = cams.identify(key)
                elif action == 'forget':
                    ok, msg = cams.forget_password(key)
                elif action == 'add':
                    ok, msg, extra['key'] = cams.add_manual(str(body.get('host', ''))[:100])
                elif action == 'remove':
                    ok, msg = cams.remove(key)
                elif action == 'assign':
                    ok, msg = cams.assign(str(body.get('slot')), key)
                elif action == 'enable':
                    ok, msg = cams.set_enabled(str(body.get('slot')), bool(body.get('enabled')))
                else:
                    return self._reply(404, {'ok': False, 'message': 'unknown camera action'})
            except Exception as e:
                ok, msg = False, f'{action} failed: {_short(e) if str(e) else type(e).__name__}'
            return self._reply(200 if ok else 409, {'ok': ok, 'message': msg, **extra})

        def log_message(self, fmt, *args):
            # Keep repetitive dashboard polling out of the log (request lines only: bodies are never logged).
            if not self.path.startswith(QUIET_PATHS):
                super().log_message(fmt, *args)
    return Handler


def current_tag_settings():
    """The AprilTags in use, stamped into each take at Record all so the 3D pipeline uses the size the take was
    filmed with even after calibration/tags.json changes. size_m is the black square's edge (an online generator's
    "N mm" usually includes the white border: for tag25h9 the black square is 7/9 of it)."""
    out = {'family': 'tag25h9', 'size_m': None, 'source': None}
    path = Path(__file__).resolve().parent / 'calibration' / 'tags.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        v = float(data['size_m'])
        if 0.01 < v < 1.0:
            out.update(size_m=v, source='calibration/tags.json')
            if data.get('family'):
                out['family'] = str(data['family'])[:40]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return out


def read_local_config(path):
    """KEY="value" lines from capture.local.sh (a shell file; only simple assignments are understood).
    A missing file gives {}; an unreadable one is reported and gives {}."""
    settings = {}
    try:
        text = Path(path).read_text(encoding='utf-8')
    except FileNotFoundError:
        return settings
    except OSError as e:
        log(f'config: cannot read {path}: {e}')
        return settings
    for line in text.splitlines():
        m = re.fullmatch(r'\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)=(.*?)\s*', line)
        if not m or line.lstrip().startswith('#'):
            continue
        value = m.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        settings[m.group(1)] = value
    return settings


def setup_logging():
    """Library logs (CineRemote's 'record: ...' lines, cameras.py) to stdout next to log()'s lines."""
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s: %(message)s', datefmt='%H:%M:%S',
                        stream=sys.stdout)
    # cineremote.signaling logs 'connecting ws://...' on every retry; cameras.py logs connect problems
    # when they change instead.
    for noisy in ('aiortc', 'aioice', 'websockets', 'zeroconf', 'cineremote.signaling'):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main(argv=None):
    p = argparse.ArgumentParser(description='MDE Capture: record the 18x64 pressure mat, a Bluetooth heart-rate '
                                            'strap and two Blackmagic Camera iPhones from one dashboard')
    p.add_argument('--serial', help='auto to find the ESP32-S3 /dev/cu.usbmodem* port, or an exact device path')
    p.add_argument('--baud', type=int, default=115200)
    p.add_argument('--output', default='sessions', help='folder holding the take folders (default: sessions)')
    p.add_argument('--http-port', type=int, default=8765)
    p.add_argument('--demo', action='store_true',
                   help='simulated mat, simulated phones (and, with --hr-name, a simulated strap): opens no serial '
                        'port, no Bluetooth and no network connection')
    p.add_argument('--hr-name', metavar='NAME',
                   help='record the heart-rate strap advertising EXACTLY this Bluetooth name, '
                        'e.g. "WHOOP 5C00012342". Omit (or pass "") to record without heart rate.')
    p.add_argument('--config', type=Path, metavar='FILE',
                   help='capture.local.sh: HR_NAME and SERIAL_PORT used when --hr-name / --serial are not given '
                        '(read here, not by the launcher\'s shell, because macOS may block the shell from '
                        'reading files in Downloads/Documents)')
    cam = p.add_argument_group('cameras')
    cam.add_argument('--no-cameras', action='store_true',
                     help="don't control the phones (mat + HR only; e.g. when CineRemote's own window controls "
                          'them through patch_cineremote_onebutton.py)')
    cam.add_argument('--cineremote-root', type=Path, default=HERE / 'cineremote_onebutton_source',
                     help='the CineRemote clone setup.sh made (default: cineremote_onebutton_source next to this file)')
    cam.add_argument('--cameras-config', type=Path, metavar='FILE',
                     help='slot assignments and phones added by IP (default: cameras.local.json next to this file; '
                          'in --demo nothing is saved unless this is given)')
    cam.add_argument('--preview-fps', type=float, default=12.0, help='dashboard preview frame rate (default 12)')
    cam.add_argument('--preview-size', type=int, default=640, help='preview long side in pixels (default 640)')
    cam.add_argument('--camera-debug', action='store_true',
                     help="log what the phones send that the session doesn't handle (message kinds, extra data "
                          'channels, undecodable messages) to logs/camera_<phone>.log')
    cam.add_argument('--no-transfer', action='store_true',
                     help="don't copy clips from the phones over Wi-Fi after Stop all")
    cam.add_argument('--ios-python', type=Path, default=HERE / '.venv-ios' / 'bin' / 'python',
                     help='Python of the Wi-Fi transfer environment (default: .venv-ios, made by setup.sh)')
    cam.add_argument('--transfer-while-recording', action='store_true',
                     help='keep copying clips while a take records (default: copies pause during a take)')
    pose = p.add_argument_group('3D pose (after the clips are copied)')
    pose.add_argument('--no-pose', action='store_true', help="don't run 2D pose / calibration / 3D on the clips")
    pose.add_argument('--pose-model', choices=('full', 'heavy'), default=None,
                      help='MediaPipe pose model after a take, overriding the Pose settings panel (full: about '
                           '6x real time per camera; heavy: about 3x, finds arms and legs more reliably)')
    pose.add_argument('--pose-overlay', action='store_true', help='also write low-res overlay videos for checking')
    pose.add_argument('--pose-jobs', type=int, default=None, metavar='N',
                      help='takes processed at once (default 2; each runs its two cameras at once)')
    pose.add_argument('--pose-python', type=Path, default=HERE / '.venv-pose' / 'bin' / 'python',
                      help='Python of the pose environment (default: .venv-pose, made by setup.sh)')
    extension_modules = []
    for name in ('live', 'playback', 'live_infer'):   # optional dashboard features, each in its own module
        try:
            mod = __import__(name)
        except ImportError as e:
            print(f'{name}.py not loaded: {e}', flush=True)
            continue
        mod.add_arguments(p)
        extension_modules.append(mod)
    args = p.parse_args(argv)
    if args.config is not None:
        settings = read_local_config(args.config)
        if args.hr_name is None:
            args.hr_name = settings.get('HR_NAME') or None
        if args.serial is None and not args.demo:
            args.serial = settings.get('SERIAL_PORT') or 'auto'
    if not args.serial and not args.demo:
        p.error('Specify --serial or --demo')
    setup_logging()
    cap = Capture(output=args.output, port=args.serial, baud=args.baud, demo=args.demo, hr_name=args.hr_name,
                  link_file=None if args.demo else HERE / 'mat_link.local.json',
                  hr_file=None if args.demo else HERE / 'hr.local.json')
    cams = None
    if not args.no_cameras:
        import cameras as cameras_mod
        config = args.cameras_config or (None if args.demo else HERE / 'cameras.local.json')
        cams = cameras_mod.CameraManager(
            demo=args.demo, cineremote_root=args.cineremote_root, config_path=config,
            preview_fps=args.preview_fps, preview_size=args.preview_size,
            debug_dir=(HERE / 'logs') if args.camera_debug else None)
    transfers = None
    if cams is not None and not args.no_transfer:
        import transfers as transfers_mod
        if args.demo:
            backend = transfers_mod.FakeBackend(rate=3e6)
            for key, udid in (('demo-a', '00000000-0000000000000DA1'), ('demo-b', '00000000-0000000000000DB2'),
                              ('demo-c', '00000000-0000000000000DC3')):
                backend.add_phone(udid, key, clips=cameras_mod.FAKE_PHONE_CLIPS.setdefault(key, {}),
                                  name=f'Demo phone {key[-1].upper()}')
            backend.usb = ['00000000-0000000000000DA1']          # as if phone A were plugged in
            scanner = lambda: ['00000000-0000000000000DB2', '00000000-0000000000000DC3']   # noqa: E731
        else:
            backend = transfers_mod.WorkerBackend(args.ios_python, HERE / 'ios_transfer_worker.py')
            scanner = transfers_mod.scan_system_log
        transfers = transfers_mod.TransferManager(cap, cams, backend, demo=args.demo, log_scanner=scanner,
                                                  pause_while_recording=not args.transfer_while_recording)
    poses = None
    if transfers is not None and not args.no_pose:
        import processing
        runner = processing.simulated_runner() if args.demo else processing.WorkerRunner(
            args.pose_python, HERE / 'pose_worker.py', model=args.pose_model, overlay=args.pose_overlay)
        poses = processing.PoseManager(cap, transfers, runner, demo=args.demo,
                                       max_parallel=args.pose_jobs or processing.POSE_JOBS)
    orch = Orchestrator(cap, cams, transfers=transfers, poses=poses)
    for mod in extension_modules:
        try:
            x = mod.create(args, cap, cams, orch, HERE)
        except Exception as e:
            log(f'{mod.__name__}: not started: {_short(e)}')
            continue
        if x is not None:
            orch.extensions.append(x)
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.http_port), make_handler(cap, orch))
    except OSError as e:
        print(f'Cannot listen on 127.0.0.1:{args.http_port}: {e}. Is MDE Capture already running?', flush=True)
        return 1
    cap.run_serial()
    cap.run_hr()
    if cams is not None:
        cams.start()
    if transfers is not None:
        transfers.start()
        if not transfers.available:
            log(f'Wi-Fi transfer off: {transfers.backend.error}')
    if poses is not None:
        poses.start()
        if not poses.available:
            log(f'3D pose off: {poses.error}')
    for x in orch.extensions:
        x.start()
    orch.apply_live_settings()

    def on_term(signum, frame):
        raise KeyboardInterrupt   # Stop MDE Capture sends SIGTERM: close the take and the phones cleanly
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGHUP, on_term)
    print(f'Open http://127.0.0.1:{args.http_port}  (MDE Capture dashboard; mat viewer at /viewer?bridge=1)',
          flush=True)
    if cap.hr_name:
        print(f'Heart rate: {"simulated" if args.demo else "Bluetooth"} strap named exactly "{cap.hr_name}"', flush=True)
    print('Cameras: ' + ('off (--no-cameras)' if cams is None else 'simulated phones' if args.demo
                         else 'controlled from the dashboard; keep CineRemote closed'), flush=True)
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)   # let the take and the phone sessions close even if signalled again
        orch.stopping.set()
        server.server_close()
        orch.shutdown()
        log('stopped')
    return 0


if __name__ == '__main__':
    sys.exit(main())
