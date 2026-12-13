"""Heart-rate path: parsing, exact-name matching, recording, warnings, and isolation from pressure.

No real Bluetooth: the bleak source runs against fake scanner/client classes, and the
simulated source stands in for a strap.
"""
import asyncio
import csv
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import session_server
from session_server import (BATTERY_UUID, DIS_UUIDS, HRM_UUID, BleakHRSource, Capture, SimulatedHRSource,
                            hr_name_matches, parse_hrm, rr_rejected)

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder
NAME = 'WHOOP 5C00012342'


def m_line():
    return 'M,18,64,3174,' + ','.join(['0'] * 1152)


def hrm(bpm, *rr_ticks, flags=None):
    """A Heart Rate Measurement payload: 8-bit bpm, optional RR in 1/1024 s ticks."""
    f = flags if flags is not None else (0x10 if rr_ticks else 0x00)
    return bytes([f, bpm]) + b''.join(v.to_bytes(2, 'little') for v in rr_ticks)


def rows(path):
    with open(path, newline='') as f:
        return list(csv.DictReader(f))


class UseInTakes(unittest.TestCase):
    """"Use in takes" off: the strap stays connected and shown live, but takes don't record it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hr_file = Path(self.tmp.name) / 'hr.local.json'
        self.cap = Capture(Path(self.tmp.name) / 'sessions', demo=True, hr_name=NAME, hr_file=self.hr_file)
        self.cap.handle_line(m_line())

    def tearDown(self):
        if self.cap.active:
            self.cap.stop('teardown')
        self.tmp.cleanup()

    def test_off_records_nothing_of_the_strap(self):
        cap = self.cap
        self.assertTrue(cap.hr_use)                           # on by default
        self.assertTrue(cap.set_hr_use(False)[0])
        self.assertEqual(json.loads(self.hr_file.read_text()), {'use_in_takes': False})
        self.assertFalse(Capture(Path(self.tmp.name) / 's2', demo=True, hr_name=NAME, hr_file=self.hr_file).hr_use)
        ok, msg = cap.start('dashboard')                     # strap not live: no warning, it isn't used
        self.assertTrue(ok, msg)
        self.assertNotIn('WARNING', msg)
        self.assertFalse(cap.set_hr_use(True)[0])             # not during a take
        cap.hr_link('connected', 'AA-BB')
        cap.hr_battery(55)
        cap.hr_notification(hrm(70))
        self.assertEqual(cap.status()['hr_bpm'], 70)           # still shown live
        folder = cap.folder
        self.assertTrue(cap.stop('dashboard')[0])
        self.assertFalse((folder / 'hr.csv').exists())
        m = json.loads((folder / 'take.json').read_text())
        self.assertEqual(m['devices']['hr'], {'requested_name': NAME, 'used_in_take': False})
        self.assertNotIn('hr', [st['name'] for st in m['streams']])
        self.assertEqual(m['warnings'], [])
        events = (folder / 'events.csv').read_text()
        self.assertNotIn('hr_', events)
        status = cap.status()
        self.assertFalse(status['hr_use'])
        self.assertTrue(cap.set_hr_use(True)[0])


class Parsing(unittest.TestCase):
    def test_parse_variants(self):
        m = parse_hrm(hrm(64))
        self.assertEqual((m['bpm'], m['rr_ms'], m['contact'], m['energy_kj']), (64, [], None, None))
        m = parse_hrm(hrm(64, 1024, 512))
        self.assertEqual(m['rr_ms'], [1000.0, 500.0])
        self.assertEqual(m['rr_rejected'], [False, True])            # 500 ms = 120 bpm, far from 64
        self.assertEqual(m['raw_hex'], '1040000400' + '02')
        m = parse_hrm(bytes([0x01, 0x2c, 0x01]))                     # 16-bit value
        self.assertEqual(m['bpm'], 300)
        m = parse_hrm(bytes([0x1e, 70, 0x10, 0x00, 0x00, 0x04]))     # contact + energy + RR
        self.assertEqual((m['contact'], m['energy_kj'], m['rr_ms']), ('yes', 16, [1000.0]))
        self.assertEqual(parse_hrm(bytes([0x04, 70]))['contact'], 'no')
        with self.assertRaises(ValueError):
            parse_hrm(b'\x00')
        with self.assertRaises(ValueError):
            parse_hrm(b'\x01\x40')

    def test_rejection_rule_matches_hr_monitor(self):
        self.assertTrue(rr_rejected(250, 60))      # too short
        self.assertTrue(rr_rejected(2100, 60))     # too long
        self.assertFalse(rr_rejected(1000, 60))
        self.assertFalse(rr_rejected(800, 60))     # 75 bpm: 25% off, accepted
        self.assertTrue(rr_rejected(700, 60))      # 86 bpm: 43% off
        self.assertFalse(rr_rejected(700, 0))      # no strap value to compare with

    def test_exact_name_only(self):
        self.assertTrue(hr_name_matches(NAME, NAME, None))
        self.assertTrue(hr_name_matches(NAME, None, NAME))
        for other in ('WHOOP 5C0001234', 'WHOOP 5C000123421', 'whoop 5c00012342', 'WHOOP', ' ' + NAME, NAME + ' '):
            self.assertFalse(hr_name_matches(NAME, other, None), other)
        self.assertFalse(hr_name_matches(NAME, 'WHOOP 4A00000000', NAME))   # the advert's name wins


class Recording(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cap = Capture(self.tmp.name, demo=True, hr_name=NAME)
        self.cap.handle_line(m_line())

    def tearDown(self):
        if self.cap.active:
            self.cap.stop('teardown')
        self.tmp.cleanup()

    def connect(self):
        self.cap.hr_link('connecting', 'AA-BB')
        self.cap.hr_info({'name': NAME, 'address': 'AA-BB', 'model': '5.0', 'firmware': '50.43.2.0'})
        self.cap.hr_link('connected', 'AA-BB')
        self.cap.hr_battery(80)
        self.cap.hr_notification(hrm(62))

    def test_written_only_during_take(self):
        cap = self.cap
        self.connect()
        ok, msg = cap.start('CineRemote one-button')
        self.assertTrue(ok, msg)
        self.assertNotIn('WARNING', msg)
        anchor = cap._take.anchor_mono_ns
        cap.hr_notification(hrm(64, 1024, 330), anchor + 1_000_000_000)
        cap.hr_notification(hrm(65), anchor + 2_000_000_000)
        ok, folder = cap.stop('CineRemote one-button')
        cap.hr_notification(hrm(66))
        folder = Path(folder)
        hr = rows(folder / 'hr.csv')
        self.assertEqual(len(hr), 2)
        self.assertEqual(hr[0], {'t_ns': '1000000000', 'bpm': '64', 'rr_ms': '1000.0;322.3', 'rr_rejected': '0;1',
                                 'flags': '0x10', 'contact': '', 'energy_kj': '', 'raw_hex': '104000044a01'})
        self.assertEqual(hr[1]['rr_ms'], '')
        m = json.loads((folder / 'take.json').read_text())
        dev = m['devices']['hr']
        self.assertEqual((dev['requested_name'], dev['address'], dev['model'], dev['firmware']),
                         (NAME, 'AA-BB', '5.0', '50.43.2.0'))
        self.assertTrue(dev['live_at_start'])
        self.assertEqual(dev['battery_pct_at_start'], 80)
        streams = {s['name']: s for s in m['streams']}
        self.assertEqual(streams['hr']['count'], 2)
        self.assertEqual(m['warnings'], [])

    def test_not_live_at_start_still_starts_with_warning(self):
        cap = self.cap
        cap.hr_link('scanning', 'looking')
        cap.hr_link('not_found', 'not seen in a 10 s scan')
        ok, msg = cap.start('CineRemote one-button')
        self.assertTrue(ok, msg)
        self.assertIn('WARNING', msg)
        self.assertIn('not_found', msg)
        self.assertTrue(cap.status()['take_warnings'])
        cap.handle_line(m_line())                        # pressure still records
        ok, folder = cap.stop('test')
        folder = Path(folder)
        m = json.loads((folder / 'take.json').read_text())
        self.assertFalse(m['devices']['hr']['live_at_start'])
        self.assertTrue(any('not live at start' in w for w in m['warnings']))
        self.assertTrue(any('No heart-rate notifications' in w for w in m['warnings']))
        self.assertEqual([e['event'] for e in rows(folder / 'events.csv')], ['start', 'hr_not_live', 'stop'])
        self.assertEqual(m['streams'][0]['count'], 1)

    def test_connected_but_silent_counts_as_not_live(self):
        cap = self.cap
        cap.hr_link('connected', 'AA-BB')
        cap.hr_notification(hrm(60), time.monotonic_ns() - 6_000_000_000)
        self.assertFalse(cap.status()['hr_live'])
        ok, msg = cap.start('test')
        self.assertTrue(ok)
        self.assertIn('no heart-rate update', msg)

    def test_link_changes_are_events(self):
        cap = self.cap
        self.connect()
        self.assertTrue(cap.start('test')[0])
        cap.hr_link('disconnected', 'link lost')
        cap.hr_link('scanning', '')
        cap.hr_link('connecting', 'AA-BB')
        cap.hr_link('connected', 'AA-BB')
        cap.hr_battery(79)
        ok, folder = cap.stop('test')
        events = [(e['event'], e['source'], e['label']) for e in rows(Path(folder) / 'events.csv')]
        self.assertIn(('hr_disconnected', 'hr', 'disconnected: link lost'), events)
        self.assertIn(('hr_connected', 'hr', 'AA-BB'), events)
        self.assertIn(('hr_battery', 'hr', '79'), events)
        m = json.loads((Path(folder) / 'take.json').read_text())
        self.assertTrue(any('Heart-rate link lost 1 time' in w for w in m['warnings']))

    def test_bad_payloads_are_ignored(self):
        cap = self.cap
        self.connect()
        self.assertTrue(cap.start('test')[0])
        cap.hr_notification(b'\x10')
        cap.handle_line(m_line())
        ok, folder = cap.stop('test')
        self.assertEqual(cap.hr_bad_payloads, 1)
        self.assertEqual(rows(Path(folder) / 'hr.csv'), [])
        self.assertEqual(cap.status()['frame_count'], 1)

    def test_status_fields(self):
        cap = self.cap
        s = cap.status()
        self.assertEqual((s['hr_enabled'], s['hr_live'], s['hr_bpm'], s['hr_name']), (True, False, None, NAME))
        self.connect()
        s = cap.status()
        self.assertEqual((s['hr_live'], s['hr_state'], s['hr_bpm'], s['hr_battery_pct']), (True, 'connected', 62, 80))
        self.assertLess(s['hr_age_ms'], 5000)
        self.assertEqual((s['hr_model'], s['hr_firmware'], s['hr_address']), ('5.0', '50.43.2.0', 'AA-BB'))

    def test_without_hr_name_nothing_changes(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True)
            cap.run_hr()                                     # no-op without a name
            self.assertIsNone(cap._hr_source)
            cap.handle_line(m_line())
            s = cap.status()
            self.assertEqual((s['hr_enabled'], s['hr_state'], s['hr_live']), (False, 'off', False))
            ok, msg = cap.start('test')
            self.assertEqual(msg, str(Path(td).resolve() / cap.take_id))
            ok, folder = cap.stop('test')
            self.assertFalse((Path(folder) / 'hr.csv').exists())
            self.assertIsNone(json.loads((Path(folder) / 'take.json').read_text())['devices']['hr'])


class FakeDevice:
    def __init__(self, name, address):
        self.name, self.address = name, address


class FakeAdv:
    def __init__(self, local_name):
        self.local_name = local_name


def fake_scanner(adverts):
    class Scanner:
        @staticmethod
        async def find_device_by_filter(match, timeout):
            for device, adv in adverts:
                if match(device, adv):
                    return device
            return None
    return Scanner


class FakeClient:
    """Connects instantly, sends three notifications, then drops the link."""
    connected_to = []
    reads = {DIS_UUIDS['model']: b'5.0', DIS_UUIDS['firmware']: b'50.43.2.0\x00', BATTERY_UUID: bytes([88])}

    def __init__(self, device, disconnected_callback=None, timeout=None):
        self.device, self.on_disconnect, self.is_connected = device, disconnected_callback, False

    async def __aenter__(self):
        FakeClient.connected_to.append(self.device.address)
        self.is_connected = True
        return self

    async def __aexit__(self, *exc):
        self.is_connected = False

    async def start_notify(self, uuid, callback):
        if uuid == BATTERY_UUID:
            raise RuntimeError('battery notify not supported')   # -> polled instead
        assert uuid == HRM_UUID
        loop = asyncio.get_running_loop()
        for k, payload in enumerate((hrm(61, 1000), hrm(62), hrm(63, 990, 1010))):
            loop.call_later(0.01 * (k + 1), callback, None, bytearray(payload))
        loop.call_later(0.05, self.drop)

    def drop(self):
        self.is_connected = False
        self.on_disconnect(self)

    async def read_gatt_char(self, uuid):
        if uuid not in self.reads:
            raise KeyError(uuid)
        return bytearray(self.reads[uuid])


class BleakSourceWithFakes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cap = Capture(self.tmp.name, hr_name=NAME)       # real-strap mode, but no thread started
        self.cap.handle_line(m_line())
        FakeClient.connected_to = []

    def tearDown(self):
        if self.cap.active:
            self.cap.stop('teardown')
        self.tmp.cleanup()

    def test_connects_only_to_exact_name_and_records(self):
        others = [(FakeDevice('WHOOP 4A00000001', 'other-1'), FakeAdv('WHOOP 4A00000001')),
                  (FakeDevice(None, 'other-2'), FakeAdv('WHOOP 5C000123420')),
                  (FakeDevice(NAME, 'cached-name-only'), FakeAdv('WHOOP 4A00000002')),
                  (FakeDevice(None, 'mine'), FakeAdv(NAME))]
        source = BleakHRSource(self.cap, NAME)
        self.assertTrue(self.cap.start('test')[0])
        delay = asyncio.run(source._session(fake_scanner(others), FakeClient))
        self.assertEqual(delay, source.RETRY_S)
        self.assertEqual(FakeClient.connected_to, ['mine'])
        ok, folder = self.cap.stop('test')
        hr = rows(Path(folder) / 'hr.csv')
        self.assertEqual([r['bpm'] for r in hr], ['61', '62', '63'])
        self.assertEqual(self.cap.hr_state, 'disconnected')
        self.assertEqual((self.cap.hr_device['model'], self.cap.hr_device['firmware']), ('5.0', '50.43.2.0'))
        self.assertEqual(self.cap.hr_battery_pct, 88)
        events = [e['event'] for e in rows(Path(folder) / 'events.csv')]
        self.assertEqual(events[:2], ['start', 'hr_not_live'])
        self.assertIn('hr_connected', events)
        self.assertIn('hr_disconnected', events)

    def test_not_found_reports_without_connecting(self):
        source = BleakHRSource(self.cap, NAME)
        scanner = fake_scanner([(FakeDevice('WHOOP 4A00000001', 'x'), FakeAdv('WHOOP 4A00000001'))])
        asyncio.run(source._session(scanner, FakeClient))
        self.assertEqual(FakeClient.connected_to, [])
        self.assertEqual(self.cap.hr_state, 'not_found')
        self.assertIn('1 other "WHOOP ..." device', self.cap.hr_error)

    def test_missing_bleak_is_reported_not_raised(self):
        source = BleakHRSource(self.cap, NAME)
        with mock.patch.dict(sys.modules, {'bleak': None}):    # import fails before any Bluetooth use
            source.start()
            source._thread.join(5)
            self.assertFalse(source._thread.is_alive())
        self.assertEqual(self.cap.hr_state, 'error')
        self.assertIn('bleak is not installed', self.cap.hr_error)
        self.assertTrue(self.cap.start('test')[0])               # pressure unaffected

    def test_sink_errors_stay_in_the_hr_thread(self):
        class Broken:
            def hr_notification(self, *a):
                raise RuntimeError('boom')
        source = BleakHRSource(Broken(), NAME)
        source._sink('hr_notification', b'\x00\x40')               # logged, not raised


class SimulatedSource(unittest.TestCase):
    def test_demo_uses_simulated_strap_and_records(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True, hr_name=NAME)
            cap.run_serial()
            cap.run_hr()
            self.assertIsInstance(cap._hr_source, SimulatedHRSource)   # never real Bluetooth in demo
            cap._hr_source.stop()
            cap.run_hr(SimulatedHRSource(cap, NAME, period_s=0.02, connect_delay_s=0, seed=3))
            try:
                deadline = time.monotonic() + 3
                while not (cap.status()['hr_live'] and cap.status()['pressure_live']) and time.monotonic() < deadline:
                    time.sleep(0.02)
                ok, msg = cap.start('test')
                self.assertTrue(ok, msg)
                self.assertNotIn('WARNING', msg)
                time.sleep(0.4)
                ok, folder = cap.stop('test')
                hr = rows(Path(folder) / 'hr.csv')
                self.assertGreater(len(hr), 5)
                self.assertTrue(all(int(r['t_ns']) >= 0 for r in hr))
                m = json.loads((Path(folder) / 'take.json').read_text())
                self.assertTrue(m['devices']['hr']['simulated'])
            finally:
                cap.close()


if __name__ == '__main__':
    unittest.main()
