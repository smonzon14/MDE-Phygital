"""export_takes.py: processed take data out, pseudonymized, no video / heart rate / body measurements."""
import json
from pathlib import Path
import tempfile
import unittest

import export_takes


def take(root, take_id, subject):
    folder = Path(root) / take_id
    folder.mkdir(parents=True)
    m = {'take_id': take_id, 'subject': subject,
         'devices': {'mat': {'serial_port': 'Bluetooth BedMat-0000'},
                     'hr': {'requested_name': 'WHOOP 4A00000000', 'address': 'ABCDEF01-2345-4678-9ABC-DEF012345678'}},
         'streams': [{'name': 'pressure', 'file': 'pressure.bin'}, {'name': 'hr', 'file': 'hr.csv'}],
         'cameras': {'camA': {'file': f'{take_id}_camA.mov', 'original_name': 'AnaPhone001_11301413_C025.mov',
                              'device': {'name': "Ana's iPhone", 'host': '10.0.0.5', 'key': 'manual-10.0.0.5:2222',
                                         'model': None, 'simulated': False},
                              'transfer': {'clips': [{'original_name': 'AnaPhone001_11301413_C025.mov'}]}}},
         'warnings': ['Heart rate not live at start (WHOOP 4A00000000)', 'mat link lost once']}
    (folder / 'take.json').write_text(json.dumps(m))
    (folder / 'pressure.bin').write_bytes(b'\x00' * 64)
    (folder / 'pose3d.csv').write_text('t_ns,nose_x\n0,0.1\n')
    (folder / 'events.csv').write_text(f't_ns,event,source,label\n5,note,dashboard,{subject} sat up\n')
    for skip in ('hr.csv', 'transfer_log.csv', f'{take_id}_camA.mov'):
        (folder / skip).write_text('x')
    return folder


class TestExport(unittest.TestCase):
    def test_pseudonymized_and_nothing_extra(self):
        with tempfile.TemporaryDirectory() as td:
            sessions, out, runs = Path(td) / 'sessions', Path(td) / 'out', Path(td) / 'runs'
            take(sessions, 'T0001_A', 'Ana')
            take(sessions, 'T0002_B', 'Bea')
            take(sessions, 'T0003_C', 'ana ')                       # same person, typed differently
            (sessions / 'subjects.json').write_text(json.dumps({'Ana': {'height_cm': 180}}))
            (runs / 'r1' / 'fold_Ana').mkdir(parents=True)
            (runs / 'r1' / 'log.txt').write_text('2 take(s): T0001_A (Ana), T0002_B (Bea)\nsaved fold_Ana/model.pt\n')
            (runs / 'r1' / 'fold_Ana' / 'metrics.json').write_text('{"subject": "Ana"}')
            (runs / 'r1' / 'fold_Ana' / 'model.pt').write_bytes(b'w')
            export_takes.export(sessions, out, runs=runs, log=lambda m: None)

            files = {p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file()}
            self.assertIn('takes/T0001_A/pressure.bin', files)
            self.assertIn('takes/T0001_A/pose3d.csv', files)
            for left_out in ('hr.csv', 'transfer_log.csv', 'camA.mov', 'subjects.json', 'model.pt'):
                self.assertFalse([f for f in files if f.endswith(left_out)], left_out)
            m = json.loads((out / 'takes/T0001_A/take.json').read_text())
            self.assertEqual(m['subject'], 'S01')
            self.assertEqual(json.loads((out / 'takes/T0003_C/take.json').read_text())['subject'], 'S01')
            self.assertEqual(json.loads((out / 'takes/T0002_B/take.json').read_text())['subject'], 'S02')
            self.assertNotIn('hr', m['devices'])
            self.assertEqual([s['name'] for s in m['streams']], ['pressure'])
            self.assertEqual(m['warnings'], ['mat link lost once'])
            self.assertEqual(m['cameras']['camA']['device'], {'model': None, 'simulated': False})
            self.assertNotIn('original_name', m['cameras']['camA'])
            self.assertIn('S01 sat up', (out / 'takes/T0001_A/events.csv').read_text())
            self.assertTrue((out / 'ml_runs/r1/fold_S01/metrics.json').exists())
            self.assertIn('(S01)', (out / 'ml_runs/r1/log.txt').read_text())
            self.assertNotIn('Ana', (out / 'ml_runs/r1/log.txt').read_text())
            everything = ' '.join(p.read_text(errors='replace') for p in out.rglob('*') if p.is_file())
            for secret in ('Ana', 'Bea', 'WHOOP 4A', '10.0.0', 'ABCDEF01', 'AnaPhone'):
                self.assertNotIn(secret, everything)
            key = json.loads((sessions / 'pseudonyms.json').read_text())   # the key stays with the sessions
            self.assertEqual(key['subjects'], {'Ana': 'S01', 'Bea': 'S02'})
            # a later export keeps the same pseudonyms
            take(sessions, 'T0000_Z', 'Zed')
            export_takes.export(sessions, out, log=lambda m: None)
            self.assertEqual(json.loads((out / 'takes/T0001_A/take.json').read_text())['subject'], 'S01')
            self.assertEqual(json.loads((out / 'takes/T0000_Z/take.json').read_text())['subject'], 'S03')

    def test_refuses_to_finish_with_a_name_left(self):
        with tempfile.TemporaryDirectory() as td:
            sessions, out = Path(td) / 'sessions', Path(td) / 'out'
            take(sessions, 'T0001_A', 'Ana')
            sc = export_takes.Scrubber({'subjects': {'Ana': 'S01'}})
            (out / 'x').mkdir(parents=True)
            (out / 'x' / 'notes.txt').write_text('fold_Ana done; ping 10.0.0.5')
            problems = export_takes.verify(out, sc)
            self.assertTrue(any('Ana' in p for p in problems))
            self.assertTrue(any('IP' in p for p in problems))


if __name__ == '__main__':
    unittest.main()
