"""Clip transfer over Wi-Fi and USB (transfers.py, ios_transfer_worker.py) with fake phones: no real phones, no
pymobiledevice3 needed. Covers clip matching, .part / link / no-overwrite, resume and retries, take.json and
transfer_log.csv, pausing while a take records, pairing discovery, catch-up, and the worker's protocol."""
import csv
import json
from datetime import datetime
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

import cameras
import load_take
import session_server
import transfers
from cameras import SlotConfig
from session_server import Capture, Orchestrator
from transfers import FakeBackend, TransferManager, clip_window, dest_name, fake_bytes, match_clips

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder
HERE = Path(__file__).resolve().parent.parent
UDID_A = '00000000-0000000000000001'
UDID_B = '00000000-0000000000000002'
UDID_X = '00000000-00000000000000FF'
PHONE_A = {'key': 'manual-192.0.2.10:2222', 'name': 'Phone A', 'host': '192.0.2.10'}
PHONE_B = {'key': 'manual-192.0.2.11:2222', 'name': 'Phone B', 'host': '192.0.2.11'}


def wait_for(pred, timeout=6.0, step=0.02):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if pred():
            return True
        time.sleep(step)
    return pred()


class StubCapture:
    def __init__(self, output):
        self.output = Path(output)
        self.active = False
        self.folder = None


class StubCameras:
    def __init__(self, phones, config_path=None):
        self.config = SlotConfig(config_path)
        self.phones = phones

    def find(self, key=None, name=None):
        for p in self.phones:
            if p['key'] == key:
                return SimpleNamespace(**p)
        for p in self.phones:
            if p['name'] == name:
                return SimpleNamespace(**p)
        return None

    def snapshot(self):
        return {'list': [dict(p, demo=False) for p in self.phones],
                'slots': {s: {'key': p['key'], 'enabled': True} for s, p in zip(('camA', 'camB'), self.phones)}}


def make_take(root, take_id, start, dur, phones=(PHONE_A,), phone_start=True, control='session_server.py'):
    """A stopped take's take.json with recorder-controlled camera slots (camA = phones[0], ...)."""
    folder = Path(root) / take_id
    folder.mkdir(parents=True)
    cams = {'note': '', 'control': control}
    for slot, phone in zip(('camA', 'camB'), list(phones) + [None, None]):
        c = {'file': f'{take_id}_{slot}.mov', 'original_name': None}
        if phone is None:
            c.update(enabled=False, status='disabled', device=None)
        else:
            c.update(enabled=True, status='recorded', device=dict(phone, port=2222, model=None, simulated=False),
                     phone_start={'unix_s': start + 0.2} if phone_start else None, recorded_duration_s=dur,
                     start={'sent_t_ns': 50_000_000}, stop={'answered_t_ns': int((dur + 0.3) * 1e9)})
        cams[slot] = c
    m = {'format': 'mde-take', 'schema_version': 1, 'take_id': take_id, 'started_at': transfers.iso(start),
         'stopped_at': transfers.iso(start + dur + 1.2), 'duration_s': dur + 1.2,
         'clock': {'anchor_unix_ns': int(start * 1e9), 'stop_t_ns': int((dur + 1.2) * 1e9)},
         'streams': [], 'cameras': cams, 'warnings': []}
    (folder / 'take.json').write_text(json.dumps(m, indent=2))
    return folder


def clip(start, dur, size):
    """A phone clip recorded from start for dur seconds (file finalized at the end)."""
    return {'size': size, 'mtime': start + 0.2 + dur + 0.4, 'birth': start + 0.2}


class Rig:
    def __init__(self, td, phones=(PHONE_A,), rate=0.0, chunk=64 * 1024, identities=True, config_path=None, **kw):
        self.capture = StubCapture(td)
        self.cams = StubCameras(list(phones), config_path)
        self.backend = FakeBackend(rate=rate, chunk=chunk)
        self.clips = {}
        for phone, udid in zip(phones, (UDID_A, UDID_B)):
            self.clips[phone['name']] = self.backend.add_phone(udid, phone['host'], name=phone['name'])['clips']
            if identities:
                self.cams.config.set_phone(phone['key'], phone['name'], udid=udid)
        opts = dict(auto=False, backoff=(0.1, 0.2, 0.3), no_clip_retry_s=0.05)
        opts.update(kw)
        self.tm = TransferManager(self.capture, self.cams, self.backend, **opts)
        self.tm.start()

    def job(self, take_id, slot='camA'):
        return self.tm.jobs.get((take_id, slot))

    def status(self, take_id, slot='camA'):
        j = self.job(take_id, slot)
        return j.status if j else None

    def close(self):
        self.tm.close()


class TestClipChoice(unittest.TestCase):
    def test_window_from_phone_clock_and_mac_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            folder = make_take(td, 'T0001_X', 1000.0, 30.0)
            m = json.loads((folder / 'take.json').read_text())
            lo, hi, basis = clip_window(m, 'camA')
            self.assertEqual(basis, 'phone')
            self.assertLessEqual(lo, 1000.2)
            self.assertGreaterEqual(hi, 1030.2)
            m['cameras']['camA']['phone_start'] = None
            m['cameras']['camA']['recorded_duration_s'] = None
            lo2, hi2, basis2 = clip_window(m, 'camA')
            self.assertEqual(basis2, 'mac')
            self.assertLess(lo2, lo)            # wider without the phone's own clock
            self.assertGreater(hi2, 1030.3)

    def test_match_and_names(self):
        clips = [{'name': 'A001_C001.mov', 'mtime': 900.0}, {'name': 'A001_C003.mov', 'mtime': 1031.0},
                 {'name': 'A001_C002.mov', 'mtime': 1012.0}, {'name': 'A001_C004.mov', 'mtime': 1200.0},
                 {'name': 'A001_C005.mov', 'mtime': 1020.0}]
        got = match_clips(clips, (997.0, 1050.0), claimed={'A001_C005.mov'})
        self.assertEqual([c['name'] for c in got], ['A001_C002.mov', 'A001_C003.mov'])
        self.assertEqual(dest_name('T1', 'camA', 0, 'x.MOV'), 'T1_camA.mov')
        self.assertEqual(dest_name('T1', 'camB', 1, 'x.mov'), 'T1_camB_2.mov')


class TestTransferManager(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.rig = None

    def tearDown(self):
        if self.rig:
            self.rig.close()
        self.td.cleanup()

    def test_copies_the_take_clip_and_records_it(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0001_X', start, 30.0)
        rig.clips['Phone A'].update({'A001_11241729_C001.mov': clip(start - 300, 10, 1000),
                                     'A001_11241729_C002.mov': clip(start, 30.0, 300_000),
                                     'A001_11241729_C003.mov': clip(start + 200, 10, 2000)})
        self.assertEqual(rig.tm.queue_take('T0001_X'), 1)
        self.assertTrue(wait_for(lambda: rig.status('T0001_X') == 'done'))
        dst = folder / 'T0001_X_camA.mov'
        self.assertEqual(dst.read_bytes(), fake_bytes('A001_11241729_C002.mov', 0, 300_000))
        self.assertFalse(list(folder.glob('*.part')))
        self.assertEqual(int(dst.stat().st_mtime), int(rig.clips['Phone A']['A001_11241729_C002.mov']['mtime']))
        c = json.loads((folder / 'take.json').read_text())['cameras']['camA']
        self.assertEqual(c['original_name'], 'A001_11241729_C002.mov')
        t = c['transfer']
        self.assertEqual(t['status'], 'done')
        self.assertEqual(len(t['clips']), 1)
        e = t['clips'][0]
        for key in ('file', 'original_name', 'size_bytes', 'started_at', 'finished_at', 'seconds', 'mb_per_s',
                    'phone_mtime'):
            self.assertIn(key, e)
        self.assertEqual((e['size_bytes'], e['status']), (300_000, 'copied'))
        with open(folder / 'transfer_log.csv', newline='') as f:
            events = [r['event'] for r in csv.DictReader(f)]
        self.assertEqual(events[0], 'queued')
        self.assertIn('copied', events)
        self.assertEqual(events[-1], 'done')
        pulls = [c for c in rig.backend.calls if c[0] == 'pull']
        self.assertEqual(len(pulls), 1)
        self.assertEqual(pulls[0][1]['src'], '/Documents/Media/A001_11241729_C002.mov')

    def test_several_clips_get_numbered_names(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0002_X', start, 30.0)
        rig.clips['Phone A'].update({'B001_C001.mov': clip(start, 8, 1000), 'B001_C002.mov': clip(start + 12, 15, 2000)})
        rig.tm.queue_take('T0002_X')
        self.assertTrue(wait_for(lambda: rig.status('T0002_X') == 'done'))
        self.assertEqual((folder / 'T0002_X_camA.mov').stat().st_size, 1000)
        self.assertEqual((folder / 'T0002_X_camA_2.mov').stat().st_size, 2000)
        t = json.loads((folder / 'take.json').read_text())['cameras']['camA']['transfer']
        self.assertEqual([e['original_name'] for e in t['clips']], ['B001_C001.mov', 'B001_C002.mov'])

    def test_never_overwrites(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0003_X', start, 30.0)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 5000)
        (folder / 'T0003_X_camA.mov').write_bytes(b'mine' * 10)
        rig.tm.queue_take('T0003_X')
        self.assertTrue(wait_for(lambda: rig.status('T0003_X') == 'failed'))
        self.assertEqual((folder / 'T0003_X_camA.mov').read_bytes(), b'mine' * 10)
        t = json.loads((folder / 'take.json').read_text())['cameras']['camA']['transfer']
        self.assertEqual(t['status'], 'failed')
        self.assertIn('not overwritten', t['error'])
        self.assertFalse([c for c in rig.backend.calls if c[0] == 'pull'])

    def test_already_present_file_is_adopted_without_copying(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0004_X', start, 30.0)
        rig.clips['Phone A']['B001_C009.mov'] = clip(start, 30, 4096)
        (folder / 'T0004_X_camA.mov').write_bytes(fake_bytes('B001_C009.mov', 0, 4096))
        rig.tm.queue_take('T0004_X')
        self.assertTrue(wait_for(lambda: rig.status('T0004_X') == 'done'))
        c = json.loads((folder / 'take.json').read_text())['cameras']['camA']
        self.assertEqual(c['original_name'], 'B001_C009.mov')
        self.assertEqual(c['transfer']['clips'][0]['status'], 'already_present')
        self.assertFalse([x for x in rig.backend.calls if x[0] == 'pull'])

    def test_wifi_drop_resumes_from_the_part_file(self):
        self.rig = rig = Rig(self.td.name, chunk=10_000)
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0005_X', start, 30.0)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 100_000)
        rig.backend.phones[UDID_A]['drop_at'] = 40_000
        rig.tm.queue_take('T0005_X')
        self.assertTrue(wait_for(lambda: rig.status('T0005_X') == 'done'))
        pulls = [c[1] for c in rig.backend.calls if c[0] == 'pull']
        self.assertEqual([p['offset'] for p in pulls], [0, 40_000])
        self.assertEqual((folder / 'T0005_X_camA.mov').read_bytes(), fake_bytes('C1.mov', 0, 100_000))
        with open(folder / 'transfer_log.csv', newline='') as f:
            self.assertIn('waiting_for_phone', [r['event'] for r in csv.DictReader(f)])

    def test_an_empty_clip_beside_the_real_one_is_skipped(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 600
        folder = make_take(self.td.name, 'T0043_X', start, 293.0)
        empty = clip(start, 0, 0)
        empty['mtime'] = empty['birth']                                     # created and abandoned at the start
        rig.clips['Phone A'].update({'P001_C029.mov': empty, 'P001_C030.mov': clip(start, 293.0, 7000)})
        rig.tm.queue_take('T0043_X')
        self.assertTrue(wait_for(lambda: rig.status('T0043_X') == 'done'))
        self.assertEqual((folder / 'T0043_X_camA.mov').read_bytes(), fake_bytes('P001_C030.mov', 0, 7000))
        self.assertFalse((folder / 'T0043_X_camA_2.mov').exists())
        c = json.loads((folder / 'take.json').read_text())['cameras']['camA']
        self.assertEqual(c['original_name'], 'P001_C030.mov')
        self.assertEqual([e['original_name'] for e in c['transfer']['clips']], ['P001_C030.mov'])
        with open(folder / 'transfer_log.csv', newline='') as f:
            self.assertIn('empty_clip', [r['event'] for r in csv.DictReader(f)])

    def test_only_an_empty_clip_says_so(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 600
        make_take(self.td.name, 'T0044_X', start, 30.0)
        empty = clip(start, 0, 0)
        empty['mtime'] = empty['birth']
        rig.clips['Phone A']['P001_C031.mov'] = empty
        rig.tm.queue_take('T0044_X')
        self.assertTrue(wait_for(lambda: rig.status('T0044_X') == 'no_clip'))
        self.assertIn('empty', rig.job('T0044_X').detail)
        self.assertFalse([c for c in rig.backend.calls if c[0] == 'pull'])

    def test_plugging_in_mid_copy_continues_over_usb(self):
        self.rig = rig = Rig(self.td.name, rate=200_000, chunk=10_000, link_poll_s=0.05)
        rig.backend.usb_rate = 0                                    # no limit over the cable
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0040_X', start, 30.0)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 400_000)
        rig.tm.queue_take('T0040_X')
        self.assertTrue(wait_for(lambda: rig.job('T0040_X').bytes_done >= 50_000))
        self.assertEqual(rig.job('T0040_X').view()['link'], 'wifi')
        rig.backend.usb.append(UDID_A)                              # plugged in
        self.assertTrue(wait_for(lambda: rig.status('T0040_X') == 'done', 3))
        pulls = [c[1] for c in rig.backend.calls if c[0] == 'pull']
        self.assertEqual([p['link'] for p in pulls], ['wifi', 'usb'])
        self.assertEqual(pulls[0]['offset'], 0)
        self.assertGreaterEqual(pulls[1]['offset'], 50_000)          # resumed, not restarted
        self.assertEqual((folder / 'T0040_X_camA.mov').read_bytes(), fake_bytes('C1.mov', 0, 400_000))
        t = json.loads((folder / 'take.json').read_text())['cameras']['camA']['transfer']
        self.assertEqual(t['via'], transfers.VIA_USB)
        e = t['clips'][0]
        self.assertEqual((e['link'], e['resumed_at_bytes']), ('usb', pulls[1]['offset']))
        with open(folder / 'transfer_log.csv', newline='') as f:
            events = [r['event'] for r in csv.DictReader(f)]
        self.assertIn('switch_to_usb', events)
        self.assertNotIn('waiting_for_phone', events)

    def test_unplugging_mid_copy_carries_on_over_wifi(self):
        self.rig = rig = Rig(self.td.name, rate=200_000, chunk=10_000, link_poll_s=0.05)
        rig.backend.usb.append(UDID_A)
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0041_X', start, 30.0)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 300_000)
        rig.tm.queue_take('T0041_X')
        self.assertTrue(wait_for(lambda: rig.job('T0041_X').bytes_done >= 50_000))
        self.assertEqual(rig.job('T0041_X').view()['link'], 'usb')   # plugged in before it began: USB from the start
        rig.backend.usb.remove(UDID_A)
        self.assertTrue(wait_for(lambda: rig.status('T0041_X') == 'done', 5))
        pulls = [c[1] for c in rig.backend.calls if c[0] == 'pull']
        self.assertEqual(pulls[0]['link'], 'usb')
        self.assertEqual(pulls[-1]['link'], 'wifi')
        self.assertGreater(pulls[-1]['offset'], 0)
        self.assertEqual((folder / 'T0041_X_camA.mov').read_bytes(), fake_bytes('C1.mov', 0, 300_000))
        lists = [c[1] for c in rig.backend.calls if c[0] == 'list_clips']
        self.assertEqual(lists[0]['link'], 'usb')

    def test_plugged_in_phone_needs_no_address(self):
        self.rig = rig = Rig(self.td.name, link_poll_s=0.05)
        rig.backend.usb.append(UDID_A)
        rig.backend.phones[UDID_A]['ip'] = None                     # off Wi-Fi entirely
        rig.cams.phones = []                                        # and not on the dashboard
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0042_X', start, 30.0)
        m = json.loads((folder / 'take.json').read_text())
        m['cameras']['camA']['device']['host'] = None
        (folder / 'take.json').write_text(json.dumps(m))
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 5000)
        rig.tm.queue_take('T0042_X')
        self.assertTrue(wait_for(lambda: rig.status('T0042_X') == 'done'))
        self.assertEqual((folder / 'T0042_X_camA.mov').stat().st_size, 5000)

    def test_unreachable_phone_is_retried_with_backoff(self):
        self.rig = rig = Rig(self.td.name, backoff=(0.3, 0.3))
        start = time.time() - 120
        make_take(self.td.name, 'T0006_X', start, 30.0)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 1000)
        rig.backend.phones[UDID_A]['offline'] = 2
        rig.tm.queue_take('T0006_X')
        self.assertTrue(wait_for(lambda: rig.status('T0006_X') == 'waiting_for_phone', 2))
        self.assertTrue(wait_for(lambda: rig.status('T0006_X') == 'done'))
        lists = [t for op, _, t in rig.backend.calls if op == 'list_clips']
        self.assertEqual(len(lists), 3)
        self.assertGreaterEqual(lists[1] - lists[0], 0.25)

    def test_pauses_while_a_take_records(self):
        self.rig = rig = Rig(self.td.name, rate=400_000, chunk=20_000)
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0007_X', start, 30.0)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 600_000)          # 1.5 s at 400 kB/s
        rig.tm.queue_take('T0007_X')
        self.assertTrue(wait_for(lambda: rig.job('T0007_X') and rig.job('T0007_X').bytes_done > 100_000))
        rig.capture.active = True                                          # Record all
        self.assertTrue(wait_for(lambda: rig.status('T0007_X') == 'paused'))
        part = folder / 'T0007_X_camA.mov.part'
        self.assertTrue(part.exists())
        size_paused = part.stat().st_size
        time.sleep(0.6)
        self.assertEqual(part.stat().st_size, size_paused)                 # nothing copied while recording
        self.assertEqual(rig.status('T0007_X'), 'paused')
        rig.capture.active = False                                         # Stop all
        self.assertTrue(wait_for(lambda: rig.status('T0007_X') == 'done'))
        pulls = [c[1] for c in rig.backend.calls if c[0] == 'pull']
        self.assertEqual(pulls[-1]['offset'], size_paused)
        self.assertEqual((folder / 'T0007_X_camA.mov').read_bytes(), fake_bytes('C1.mov', 0, 600_000))

    def test_copies_continue_while_recording_when_allowed(self):
        self.rig = rig = Rig(self.td.name, rate=2_000_000, pause_while_recording=False)
        start = time.time() - 120
        make_take(self.td.name, 'T0008_X', start, 30.0)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 200_000)
        rig.capture.active = True
        rig.tm.queue_take('T0008_X')
        self.assertTrue(wait_for(lambda: rig.status('T0008_X') == 'done'))

    def test_no_clip_then_retry(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0009_X', start, 30.0)
        rig.tm.queue_take('T0009_X')
        self.assertTrue(wait_for(lambda: rig.status('T0009_X') == 'no_clip'))
        t = json.loads((folder / 'take.json').read_text())['cameras']['camA']['transfer']
        self.assertEqual(t['status'], 'no_clip')
        self.assertEqual(len([c for c in rig.backend.calls if c[0] == 'list_clips']), transfers.NO_CLIP_TRIES)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 1000)            # e.g. the phone came back with it
        ok, _ = rig.tm.retry('T0009_X', 'camA')
        self.assertTrue(ok)
        self.assertTrue(wait_for(lambda: rig.status('T0009_X') == 'done'))

    def test_a_clip_that_ended_late_is_matched_by_its_start(self):
        # the stop never reached the phone (Wi-Fi dropped): it kept recording ~18 s past the take
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 900
        folder = make_take(self.td.name, 'T0012_X', start, 600.0)
        m = json.loads((folder / 'take.json').read_text())
        m['cameras']['camA'].update(recorded_duration_s=None, stop={'status': 'ERROR SessionError: not connected',
                                                                    'answered_t_ns': int(600.5e9)})
        (folder / 'take.json').write_text(json.dumps(m))
        rig.clips['Phone A'].update({'A001_C010.mov': clip(start - 700, 60, 1000),           # an earlier take
                                     'A001_C011.mov': clip(start, 600.0 + 38.0, 5000),     # ours, ended late
                                     'A001_C012.mov': clip(start + 700, 30, 2000)})       # a later one
        rig.tm.queue_take('T0012_X')
        self.assertTrue(wait_for(lambda: rig.status('T0012_X') == 'done'))
        self.assertEqual((folder / 'T0012_X_camA.mov').stat().st_size, 5000)
        e = json.loads((folder / 'take.json').read_text())['cameras']['camA']['transfer']['clips'][0]
        self.assertEqual(e['original_name'], 'A001_C011.mov')
        self.assertAlmostEqual(e['ended_after_take_s'], 38.0, delta=2.0)
        with open(folder / 'transfer_log.csv', newline='') as f:
            self.assertIn('late_clip', [r['event'] for r in csv.DictReader(f)])

    def test_late_clip_needs_a_matching_start(self):
        m = json.loads((make_take(self.td.name, 'T0013_X', 10_000.0, 60.0) / 'take.json').read_text())
        hi = transfers.clip_window(m, 'camA')[1]
        late_other = {'name': 'A001_C1.mov', 'mtime': hi + 30, 'birth': 10_000.2 + 40}   # began 40 s in
        late_ours = {'name': 'A001_C2.mov', 'mtime': hi + 30, 'birth': 10_000.2 + 1}
        self.assertEqual(transfers.match_late_clip([late_other], m, 'camA'), [])
        self.assertEqual(transfers.match_late_clip([late_other, late_ours], m, 'camA'), [late_ours])
        self.assertEqual(transfers.match_late_clip([late_ours], m, 'camA', claimed={'A001_C2.mov'}), [])
        in_window = dict(late_ours, mtime=hi - 5)                       # match_clips' business, not this one's
        self.assertEqual(transfers.match_late_clip([in_window], m, 'camA'), [])
        # no creation time from the phone: Blackmagic Camera's name gives the start minute
        t = datetime.fromtimestamp(10_000.2)
        named = {'name': f'Cam001_{t.month:02d}{t.day:02d}{t.hour:02d}{t.minute:02d}_C7.mov', 'mtime': hi + 30}
        self.assertEqual(transfers.match_late_clip([named], m, 'camA'), [named])
        wrong = dict(named, name=f'Cam001_{t.month:02d}{t.day:02d}{(t.hour + 1) % 24:02d}{t.minute:02d}_C8.mov')
        self.assertEqual(transfers.match_late_clip([wrong], m, 'camA'), [])

    def test_a_clip_is_never_given_to_two_takes(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 300
        make_take(self.td.name, 'T0010_X', start, 30.0)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 1000)
        rig.tm.queue_take('T0010_X')
        self.assertTrue(wait_for(lambda: rig.status('T0010_X') == 'done'))
        make_take(self.td.name, 'T0011_X', start + 5, 30.0)              # a window that also covers C1
        rig.tm.queue_take('T0011_X')
        self.assertTrue(wait_for(lambda: rig.status('T0011_X') == 'no_clip'))

    def test_find_pairing_learns_the_udid(self):
        with tempfile.TemporaryDirectory() as cfgdir:
            cfg = Path(cfgdir) / 'cameras.local.json'
            self.rig = rig = Rig(self.td.name, phones=(PHONE_A, PHONE_B), identities=False, config_path=cfg,
                                 log_scanner=lambda: [UDID_X, UDID_B, UDID_A])
            start = time.time() - 120
            make_take(self.td.name, 'T0012_X', start, 30.0, phones=(PHONE_A, PHONE_B))
            rig.clips['Phone A']['A.mov'] = clip(start, 30, 1000)
            rig.clips['Phone B']['B.mov'] = clip(start, 30, 2000)
            rig.tm.queue_take('T0012_X')
            self.assertTrue(wait_for(lambda: rig.status('T0012_X', 'camB') == 'needs_pairing'))
            self.assertEqual(rig.tm.wifi_status(dict(PHONE_A))['state'], 'needs_pairing')
            ok, _ = rig.tm.find_pairing()
            self.assertTrue(ok)
            self.assertTrue(wait_for(lambda: rig.status('T0012_X', 'camA') == 'done'
                                     and rig.status('T0012_X', 'camB') == 'done'))
            self.assertEqual(rig.cams.config.phone_entry(PHONE_A['key'], None)['udid'], UDID_A)
            self.assertEqual(rig.cams.config.phone_entry(None, 'Phone B')['udid'], UDID_B)
            self.assertEqual(rig.tm.wifi_status(dict(PHONE_B))['state'], 'ready')
            saved = json.loads(cfg.read_text())
            self.assertEqual({p['udid'] for p in saved['phones']}, {UDID_A, UDID_B})
            self.assertNotIn('pair_record', cfg.read_text())
            self.assertEqual(SlotConfig(cfg).phone_entry(PHONE_B['key'], None)['udid'], UDID_B)

    def test_catch_up_scan(self):
        self.rig = rig = Rig(self.td.name, phones=(PHONE_A, PHONE_B))
        t0 = time.time() - 3600
        present = make_take(self.td.name, 'T0001_C', t0, 20.0, phones=(PHONE_A, PHONE_B))
        missing = make_take(self.td.name, 'T0002_C', t0 + 100, 20.0)
        make_take(self.td.name, 'T0003_C', t0 + 200, 20.0, control=None)                 # CineRemote path
        rig.clips['Phone A'].update({'A1.mov': clip(t0, 20, 3000), 'A2.mov': clip(t0 + 100, 20, 4000),
                                     'A3.mov': clip(t0 + 200, 20, 5000)})
        rig.clips['Phone B']['B1.mov'] = clip(t0, 20, 6000)
        (present / 'T0001_C_camA.mov').write_bytes(fake_bytes('A1.mov', 0, 3000))
        (present / 'T0001_C_camB.mov').write_bytes(fake_bytes('B1.mov', 0, 6000))
        self.assertEqual(rig.tm._scan(None, 'catch_up'), 3)
        c = json.loads((present / 'take.json').read_text())['cameras']['camA']
        self.assertIn(c['transfer']['status'], ('present', 'done'))
        self.assertTrue(wait_for(lambda: all(rig.status(t, s) == 'done' for t, s in
                                             (('T0001_C', 'camA'), ('T0001_C', 'camB'), ('T0002_C', 'camA')))))
        self.assertIsNone(rig.job('T0003_C'))
        self.assertEqual((missing / 'T0002_C_camA.mov').stat().st_size, 4000)
        m = json.loads((present / 'take.json').read_text())
        self.assertEqual(m['cameras']['camB']['original_name'], 'B1.mov')
        self.assertEqual(m['cameras']['camA']['transfer']['clips'][0]['status'], 'already_present')
        self.assertEqual(rig.tm._scan(None, 'catch_up'), 0)                              # all final now


class TestEdgeCases(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.rig = None

    def tearDown(self):
        if self.rig:
            self.rig.close()
        self.td.cleanup()

    def test_present_file_without_a_phone_clip_is_checked_once(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 3600
        folder = make_take(self.td.name, 'T0020_X', start, 20.0)
        (folder / 'T0020_X_camA.mov').write_bytes(b'copied by hand')
        self.assertEqual(rig.tm._scan(None, 'catch_up'), 1)
        self.assertTrue(wait_for(lambda: rig.status('T0020_X') == 'present'))
        time.sleep(0.5)
        self.assertEqual(rig.status('T0020_X'), 'present')               # finished, not retried in a loop
        t = json.loads((folder / 'take.json').read_text())['cameras']['camA']['transfer']
        self.assertEqual(t['status'], 'present')
        self.assertTrue(t['checked_at'])
        self.assertEqual(t['clips'][0]['size_bytes'], len(b'copied by hand'))
        self.assertEqual((folder / 'T0020_X_camA.mov').read_bytes(), b'copied by hand')
        self.assertEqual(rig.tm._scan(None, 'catch_up'), 0)

    def test_paused_jobs_show_queued_again_after_the_take(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 120
        make_take(self.td.name, 'T0021_X', start, 30.0)
        rig.clips['Phone A']['C1.mov'] = clip(start, 30, 1000)
        rig.capture.active = True
        rig.tm.queue_take('T0021_X')
        self.assertTrue(wait_for(lambda: rig.status('T0021_X') == 'paused'))
        self.assertFalse([c for c in rig.backend.calls if c[0] in ('list_clips', 'pull')])
        with self.assertNoLogs('mde.transfers', logging.ERROR):
            rig.capture.active = False
            self.assertTrue(wait_for(lambda: rig.status('T0021_X') in ('queued', 'looking', 'copying', 'done')))
            self.assertTrue(wait_for(lambda: rig.status('T0021_X') == 'done'))

    def test_pairs_automatically_without_the_button(self):
        self.rig = rig = Rig(self.td.name, phones=(PHONE_A, PHONE_B), identities=False, auto=True,
                             pairing_poll_s=0.05, usb_poll_s=0.05, log_scanner=lambda: [UDID_X, UDID_A, UDID_B])
        self.assertTrue(wait_for(lambda: rig.cams.config.phone_entry(PHONE_A['key'], None) is not None
                                 and rig.cams.config.phone_entry(PHONE_B['key'], None) is not None))
        self.assertEqual(rig.cams.config.phone_entry(PHONE_A['key'], None)['udid'], UDID_A)
        self.assertEqual(rig.cams.config.phone_entry(PHONE_B['key'], None)['udid'], UDID_B)
        self.assertEqual(rig.tm.wifi_status(dict(PHONE_A))['state'], 'ready')

    def test_two_pairing_requests_at_once_are_both_served(self):
        self.rig = rig = Rig(self.td.name, phones=(PHONE_A, PHONE_B), identities=False,
                             log_scanner=lambda: [UDID_A, UDID_B])
        rig.backend.probe_delay = 0.1
        self.assertTrue(rig.tm.find_pairing(PHONE_A['key'])[0])
        self.assertTrue(rig.tm.find_pairing(PHONE_B['key'])[0])     # while A is still being looked for
        self.assertTrue(wait_for(lambda: all(rig.cams.config.phone_entry(p['key'], None) for p in (PHONE_A, PHONE_B))))

    def test_one_copy_per_phone_at_a_time_newest_take_first(self):
        old_a = dict(PHONE_A, key='manual-198.51.100.7:2222')     # same phone, earlier address: another dashboard key
        self.rig = rig = Rig(self.td.name, phones=(PHONE_A, PHONE_B), rate=1_000_000, chunk=20_000, max_parallel=4)
        t0 = time.time() - 3600
        for i in range(3):
            make_take(self.td.name, f'T000{i + 1}_P', t0 + i * 100, 20.0, phones=(old_a if i == 0 else PHONE_A, PHONE_B))
            rig.clips['Phone A'][f'A{i}.mov'] = clip(t0 + i * 100, 20, 150_000)
            rig.clips['Phone B'][f'B{i}.mov'] = clip(t0 + i * 100, 20, 150_000)
        self.assertEqual(rig.tm._scan(None, 'catch_up'), 6)
        self.assertTrue(wait_for(lambda: all(rig.status(f'T000{i + 1}_P', s) == 'done'
                                             for i in range(3) for s in ('camA', 'camB')), 15))
        self.assertEqual(rig.backend.max_active, {UDID_A: 1, UDID_B: 1})
        pulls_a = [(t0_, t1) for u, t0_, t1 in rig.backend.pulls if u == UDID_A]
        pulls_b = [(t0_, t1) for u, t0_, t1 in rig.backend.pulls if u == UDID_B]
        self.assertTrue(any(a0 < b1 and b0 < a1 for a0, a1 in pulls_a for b0, b1 in pulls_b))   # phones in parallel
        order = [c[1]['src'] for c in rig.backend.calls if c[0] == 'pull' and c[1]['udid'] == UDID_A]
        self.assertEqual([o.rsplit('/', 1)[1] for o in order], ['A2.mov', 'A1.mov', 'A0.mov'])     # newest first

    def test_unknown_address_waits_for_the_phone(self):
        self.rig = rig = Rig(self.td.name)
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0022_X', start, 30.0)
        m = json.loads((folder / 'take.json').read_text())
        m['cameras']['camA']['device'].update(host=None, key='manual-gone', name='Gone phone')
        (folder / 'take.json').write_text(json.dumps(m))
        rig.cams.config.set_phone('manual-gone', 'Gone phone', udid=UDID_A)
        rig.tm.queue_take('T0022_X')
        self.assertTrue(wait_for(lambda: rig.status('T0022_X') == 'waiting_for_phone'))
        self.assertIn("address isn't known", rig.job('T0022_X').detail)


class TestWithRecorder(unittest.TestCase):
    """A real take folder (Capture) and the Orchestrator: Stop all queues the copies; load_take stays happy."""

    def test_stop_all_queues_transfers_and_take_still_loads(self):
        from tests.test_cameras import Rig as CamRig
        cameras.FAKE_PHONE_CLIPS.clear()
        with tempfile.TemporaryDirectory() as td:
            rig = CamRig(td)
            backend = FakeBackend(rate=0)
            for key, udid in (('demo-a', UDID_A), ('demo-b', UDID_B)):
                backend.add_phone(udid, key, clips=cameras.FAKE_PHONE_CLIPS.setdefault(key, {}))
                rig.cams.config.set_phone(key, None, udid=udid)
            tm = TransferManager(rig.cap, rig.cams, backend, auto=False, demo=True)
            rig.orch.transfers = tm
            tm.start()
            try:
                self.assertTrue(rig.wait_ready('camA', 'camB'))
                code, reply = rig.orch.record_all('dashboard')
                self.assertEqual(code, 200, reply)
                time.sleep(1.0)
                code, reply = rig.orch.stop_all('dashboard')
                self.assertEqual(code, 200, reply)
                self.assertIn('copying 2 clip(s)', reply['message'])
                take_id = reply['take_id']
                self.assertTrue(wait_for(lambda: all((tm.jobs.get((take_id, s)) or SimpleNamespace(status=None)).status
                                                     == 'done' for s in ('camA', 'camB'))))
                folder = Path(reply['folder'])
                for s in ('camA', 'camB'):
                    self.assertGreater((folder / f'{take_id}_{s}.mov').stat().st_size, 0)
                take = load_take.load_take(folder)
                self.assertEqual(take.warnings, [])
                self.assertEqual(take.manifest['cameras']['camA']['transfer']['status'], 'done')
                takes = session_server.list_takes(td, 5, rig.cap, tm)
                self.assertEqual(takes[0]['cameras']['camA']['transfer']['status'], 'done')
            finally:
                tm.close()
                rig.close()
                cameras.FAKE_PHONE_CLIPS.clear()


class TestWorkerProtocol(unittest.TestCase):
    """ios_transfer_worker.py as a real subprocess, in --fake mode (no pymobiledevice3)."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name) / 'phones'
        self.media = root / UDID_A / 'Documents' / 'Media'
        (self.media / 'Proxy').mkdir(parents=True)
        (root / UDID_A / 'ip').write_text('192.0.2.10')
        (self.media / 'A001_C001.mov').write_bytes(os.urandom(300_000))
        (self.media / 'Proxy' / 'A001_C001_proxy.mov').write_bytes(b'p')
        (self.media / 'notes.txt').write_text('x')
        self.root = root
        self.b = transfers.WorkerBackend(sys.executable, HERE / 'ios_transfer_worker.py',
                                         ['--fake', str(root), '--fake-rate', '1000000'])

    def tearDown(self):
        self.b.close()
        self.td.cleanup()

    def test_list_pull_resume_cancel_and_errors(self):
        b = self.b
        self.assertEqual(b.call('hello', timeout=20)['version'], 'fake')
        clips = b.call('list_clips', ip='192.0.2.10', udid=UDID_A, dir='/Documents/Media', timeout=20)['clips']
        self.assertEqual([c['name'] for c in clips], ['A001_C001.mov'])          # no Proxy dir, no .txt
        dst = Path(self.td.name) / 'out.mov.part'
        seen = []
        b.call('pull', ip='192.0.2.10', udid=UDID_A, src='/Documents/Media/A001_C001.mov', dst=str(dst),
               offset=0, size=300_000, timeout=20, progress=lambda d, t: seen.append(d))
        self.assertEqual(dst.read_bytes(), (self.media / 'A001_C001.mov').read_bytes())
        self.assertEqual(seen[-1], 300_000)
        dst.write_bytes(dst.read_bytes()[:123_456])                             # an interrupted copy
        b.call('pull', ip='192.0.2.10', udid=UDID_A, src='/Documents/Media/A001_C001.mov', dst=str(dst),
               offset=123_456, size=300_000, timeout=20)
        self.assertEqual(dst.read_bytes(), (self.media / 'A001_C001.mov').read_bytes())
        cancel = threading.Event()
        threading.Timer(0.1, cancel.set).start()
        with self.assertRaises(transfers.TransferError) as cm:
            b.call('pull', ip='192.0.2.10', udid=UDID_A, src='/Documents/Media/A001_C001.mov', dst=str(dst),
                   offset=0, size=300_000, timeout=20, cancel=cancel)
        self.assertEqual(cm.exception.kind, 'cancelled')
        self.assertFalse(b.call('probe', ip='192.0.2.10', udid=UDID_B, timeout=20)['paired'])
        self.assertTrue(b.call('probe', ip='192.0.2.10', udid=UDID_A, timeout=20)['paired'])
        with self.assertRaises(transfers.TransferError) as cm:
            b.call('list_clips', ip='192.0.2.99', udid=UDID_A, timeout=20)
        self.assertEqual(cm.exception.kind, 'unreachable')
        (self.root / UDID_A / 'offline').write_text('')
        with self.assertRaises(transfers.TransferError) as cm:
            b.call('list_clips', ip='192.0.2.10', udid=UDID_A, timeout=20)
        self.assertEqual(cm.exception.kind, 'unreachable')
        with self.assertRaises(transfers.TransferError) as cm:
            b.call('pull', ip='192.0.2.10', udid=UDID_A, src='/Documents/Media/missing.mov', dst=str(dst),
                   offset=0, size=1, timeout=20)
        self.assertIn(cm.exception.kind, ('unreachable', 'not_found'))

    def test_usb_link(self):
        b = self.b
        self.assertEqual(b.call('usb_udids', timeout=20)['udids'], [])
        with self.assertRaises(transfers.TransferError) as cm:
            b.call('list_clips', ip=None, udid=UDID_A, link='usb', timeout=20)
        self.assertEqual(cm.exception.kind, 'unreachable')                    # not plugged in
        (self.root / 'usb.json').write_text(json.dumps([{'udid': UDID_A.replace('-', '')}]))   # usbmuxd: no dash
        self.assertEqual(len(b.call('usb_udids', timeout=20)['udids']), 1)
        (self.root / UDID_A / 'offline').write_text('')                       # Wi-Fi down: USB still works
        clips = b.call('list_clips', ip=None, udid=UDID_A, link='usb', timeout=20)['clips']
        self.assertEqual([c['name'] for c in clips], ['A001_C001.mov'])
        dst = Path(self.td.name) / 'usb.mov.part'
        r = b.call('pull', ip=None, udid=UDID_A, src='/Documents/Media/A001_C001.mov', dst=str(dst),
                   offset=0, size=300_000, link='usb', timeout=20)
        self.assertEqual(r['link'], 'usb')
        self.assertEqual(dst.read_bytes(), (self.media / 'A001_C001.mov').read_bytes())

    def test_worker_restarts_after_it_dies(self):
        b = self.b
        self.assertEqual(b.call('hello', timeout=20)['version'], 'fake')
        b._proc.kill()
        b._proc.wait()
        with self.assertRaises(transfers.TransferError):
            b.call('hello', timeout=5)                   # within 5 s of the last start: refuses, no crash loop
        b._started -= 10
        self.assertEqual(b.call('hello', timeout=20)['version'], 'fake')

    def test_missing_environment_is_reported(self):
        b = transfers.WorkerBackend('/nonexistent/python', HERE / 'ios_transfer_worker.py')
        self.assertFalse(b.available)
        self.assertIn('setup.sh', b.error)
        with self.assertRaises(transfers.TransferError) as cm:
            b.call('hello')
        self.assertEqual(cm.exception.kind, 'unavailable')


if __name__ == '__main__':
    unittest.main()
