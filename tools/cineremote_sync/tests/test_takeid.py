import json
import tempfile
import unittest
from pathlib import Path

import session_server
from session_server import Capture

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder
M_LINE = 'M,18,64,3174,' + ','.join(['0'] * 1152)


class TestTakeID(unittest.TestCase):
    def capture(self, td):
        c = Capture(td, demo=True)
        c.handle_line(M_LINE)
        return c

    def test_take_ids_increment_and_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            c = self.capture(td)
            ok, p1 = c.start('CineRemote one-button')
            self.assertTrue(ok, p1)
            tid1 = Path(p1).name
            self.assertRegex(tid1, r'^T0001_\d{8}_\d{6}$')
            self.assertTrue(c.stop()[0])
            meta = json.loads((Path(p1) / 'take.json').read_text())
            self.assertEqual(meta['take_id'], tid1)
            self.assertEqual(meta['cameras']['camA']['file'], tid1 + '_camA.mov')
            self.assertEqual(meta['cameras']['camB']['file'], tid1 + '_camB.mov')
            self.assertFalse((Path(p1) / 'TAKE_ID.txt').exists())
            ok, p2 = c.start('CineRemote one-button')
            self.assertTrue(ok, p2)
            self.assertTrue(Path(p2).name.startswith('T0002_'))
            self.assertTrue(c.stop()[0])
            self.assertEqual(c.status()['take_id'], Path(p2).name)   # last take stays visible

    def test_custom_take_id(self):
        with tempfile.TemporaryDirectory() as td:
            c = self.capture(td)
            ok, p = c.start('test', 'PILOT_007')
            self.assertTrue(ok, p)
            self.assertEqual(Path(p).name, 'PILOT_007')
            self.assertTrue(c.stop()[0])
            ok, msg = c.start('test', 'PILOT_007')
            self.assertFalse(ok)
            self.assertIn('already exists', msg)
            for bad in ('../escape', 'a b', '..'):
                ok, msg = c.start('test', bad)
                self.assertFalse(ok, bad)
                self.assertIn('Invalid take_id', msg)


if __name__ == '__main__':
    unittest.main()
