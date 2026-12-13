"""The mat board over Bluetooth LE: the same stream as its USB port (firmware/mat18x64, include/ble_link.h).

The board advertises as "BedMat-XXXX" with SERVICE_UUID, but only while nothing reads its USB port (USB
wins: advertising bursts disturb the scan). Notifications on STREAM_UUID are chunks of messages:

    [seq][index | 0x80 on the last chunk][payload...]

seq counts messages (mod 256), index counts chunks within one (mod 128); a missed chunk drops that message.
A message is 'L' + one text line (C, I, T, H, and command replies), or 'Z' rows cols satLo satHi + cells,
row-major, in mV: 0x00..0x7F is a run of 1..128 cells reading 0 (the board zeroes cells below 20 mV),
0x80|hi, lo is one cell of ((hi & 0x7F) << 8) | lo mV. Firmware from 2026-11-25 on sends 'S' instead: the
board's timing (little-endian uint32 seq, int64 t_us at scan start, uint32 scan_us) followed by a 'Z' message.

Writes to COMMAND_UUID are one command line each, as on USB (P, R, L, K); firmware from before 2026-11-25 has
no command characteristic.
"""
from __future__ import annotations

import asyncio
import time

SERVICE_UUID = '368f51f3-f23b-4a9c-988e-73f4248b1334'
STREAM_UUID = '7026fdfb-1429-4648-9998-fca6ddc347ae'
COMMAND_UUID = '3870747d-14af-4e9e-a336-a938e5f76dca'
NAME_PREFIX = 'BedMat-'


class Reassembler:
    """Chunks -> whole messages. A chunk out of order (lost notification) drops the message it belongs to."""

    def __init__(self):
        self.seq = None
        self.parts = []
        self.dropped = 0

    def feed(self, chunk):
        """One notification. Returns the message it completes (bytes), or None."""
        if len(chunk) < 2:
            self.dropped += 1
            return None
        seq, index, last = chunk[0], chunk[1] & 0x7F, bool(chunk[1] & 0x80)
        if index == 0 and not (seq == self.seq and len(self.parts) == 128):   # (index wraps after 128 chunks)
            if self.parts:                      # the previous message never finished
                self.dropped += 1
            self.seq, self.parts = seq, [chunk[2:]]
        elif seq == self.seq and index == (len(self.parts) & 0x7F):
            self.parts.append(chunk[2:])
        else:                                   # a gap: this message is lost
            if self.parts:
                self.dropped += 1
            self.seq, self.parts = None, []
            return None
        if not last:
            return None
        msg = b''.join(self.parts)
        self.seq, self.parts = None, []
        return msg


def decode_frame(msg):
    """'Z' message -> the same dict as session_server.parse_frame (tag 'Z'), or None if malformed."""
    if len(msg) < 5 or msg[0] != 0x5A:
        return None
    rows, cols = msg[1], msg[2]
    if not (1 <= rows <= 128 and 1 <= cols <= 128):
        return None
    n = rows * cols
    values = []
    i = 5
    while i < len(msg) and len(values) < n:
        b = msg[i]
        if b < 0x80:
            values.extend([0] * (b + 1))
            i += 1
        else:
            if i + 1 >= len(msg):
                return None
            values.append(((b & 0x7F) << 8) | msg[i + 1])
            i += 2
    if len(values) != n or i != len(msg):
        return None
    return {'rows': rows, 'cols': cols, 'values': values, 'saturation_mv': msg[3] | (msg[4] << 8),
            'units': 'mV', 'tag': 'Z', 'board': None}


STAMP_BYTES = 17     # 'S' + seq (4) + t_us (8) + scan_us (4)


def decode_stamped_frame(msg):
    """'S' message -> decode_frame's dict with 'board': (seq, t_us, scan_us), or None if malformed."""
    if len(msg) < STAMP_BYTES + 5 or msg[0] != 0x53:
        return None
    frame = decode_frame(msg[STAMP_BYTES:])
    if frame is None:
        return None
    frame['board'] = (int.from_bytes(msg[1:5], 'little'), int.from_bytes(msg[5:13], 'little', signed=True),
                      int.from_bytes(msg[13:17], 'little'))
    frame['tag'] = 'S'
    return frame


def is_board(name, service_uuids, wanted_name=None):
    """An advertisement from a mat board (optionally: the one with this exact name)."""
    name = name or ''
    if wanted_name:
        return name == wanted_name
    return SERVICE_UUID in [u.lower() for u in (service_uuids or [])] or name.startswith(NAME_PREFIX)


class BleSession:
    """One connection to the board, run inside the caller's asyncio loop (session_server's mat thread).

    on_line(text, mono_ns) and on_frame(frame, mono_ns) get the stream; keep_going() is polled to end the
    session (link switched back to USB, recorder stopping); on_state(state, detail) reports progress.
    """
    SCAN_TIMEOUT_S = 6.0

    def __init__(self, on_line, on_frame, on_state, keep_going, wanted_name=None):
        self.on_line, self.on_frame, self.on_state, self.keep_going = on_line, on_frame, on_state, keep_going
        self.wanted_name = wanted_name
        self.loop = None
        self.client = None
        self.has_command = False
        self.name = None
        self.rssi = None
        self.mtu = None
        self.reassembler = Reassembler()
        self.bad_frames = 0

    def send(self, line):
        """Write one command line (thread-safe, fire and forget). False if not connected or no command
        characteristic (older firmware)."""
        loop, client = self.loop, self.client
        if loop is None or client is None or not self.has_command:
            return False
        fut = asyncio.run_coroutine_threadsafe(
            client.write_gatt_char(COMMAND_UUID, line.encode('ascii'), response=False), loop)
        fut.add_done_callback(lambda f: f.cancelled() or f.exception())   # consume errors; the caller logs
        return True

    async def run(self):
        """Scan, connect, stream until the link drops or keep_going() turns false. Returns a short reason."""
        from bleak import BleakClient, BleakScanner
        self.loop = asyncio.get_running_loop()
        self.on_state('scanning', f'looking for {self.wanted_name or NAME_PREFIX + "…"}')
        found = {}

        def match(device, adv):
            if is_board(adv.local_name or device.name, adv.service_uuids, self.wanted_name):
                found['rssi'] = adv.rssi
                found['name'] = adv.local_name or device.name
                return True
            return False

        device = await BleakScanner.find_device_by_filter(match, timeout=self.SCAN_TIMEOUT_S)
        if device is None:
            return 'not_found'
        if not self.keep_going():
            return 'stopped'
        self.name, self.rssi = found.get('name') or device.name or device.address, found.get('rssi')
        self.on_state('connecting', self.name)
        lost = asyncio.Event()

        def on_notify(_char, data):
            mono = time.monotonic_ns()
            msg = self.reassembler.feed(bytes(data))
            if not msg:
                return
            if msg[:1] == b'L':
                self.on_line(msg[1:].decode('ascii', errors='replace'), mono)
            elif msg[:1] in (b'Z', b'S'):
                frame = decode_frame(msg) if msg[:1] == b'Z' else decode_stamped_frame(msg)
                if frame is None:
                    self.bad_frames += 1
                else:
                    self.on_frame(frame, mono)

        try:
            async with BleakClient(device, timeout=15.0,
                                   disconnected_callback=lambda _c: self.loop.call_soon_threadsafe(lost.set)) as client:
                self.mtu = getattr(client, 'mtu_size', None)
                self.has_command = client.services.get_characteristic(COMMAND_UUID) is not None
                await client.start_notify(STREAM_UUID, on_notify)
                self.client = client
                self.on_state('connected', self.name)
                while self.keep_going() and not lost.is_set() and client.is_connected:
                    try:
                        await asyncio.wait_for(lost.wait(), timeout=0.25)
                    except asyncio.TimeoutError:
                        pass
                return 'lost' if lost.is_set() else 'stopped'
        finally:
            self.client = None
