import json, tempfile, time, unittest
from pathlib import Path
from session_server import Capture

class TestTakeID(unittest.TestCase):
    def wait(self,c):
        for _ in range(200):
            if c.latest: return
            time.sleep(.01)
        self.fail('no demo frame')
    def test_shared_take_ids_increment_and_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            c=Capture(td,demo=True); c.run_serial(); self.wait(c)
            ok,p1=c.start('CineRemote one-button'); self.assertTrue(ok,p1)
            tid1=Path(p1).name; self.assertRegex(tid1,r'^T0001_\d{8}_\d{6}$')
            time.sleep(.08); self.assertTrue(c.stop()[0])
            meta=json.loads((Path(p1)/'session.json').read_text())
            self.assertEqual(meta['take_id'],tid1)
            self.assertEqual((Path(p1)/'TAKE_ID.txt').read_text().strip(),tid1)
            self.assertEqual(meta['camera_pairing']['camera_A_paired_name'],tid1+'_camA.mov')
            ok,p2=c.start('CineRemote one-button'); self.assertTrue(ok,p2)
            self.assertTrue(Path(p2).name.startswith('T0002_'))
            self.assertTrue(c.stop()[0])
            c._stop_thread.set(); c._thread.join(timeout=1)
    def test_custom_take_id(self):
        with tempfile.TemporaryDirectory() as td:
            c=Capture(td,demo=True); c.run_serial(); self.wait(c)
            ok,p=c.start('test','PILOT_007'); self.assertTrue(ok,p)
            self.assertEqual(Path(p).name,'PILOT_007')
            self.assertTrue(c.stop()[0]); c._stop_thread.set(); c._thread.join(timeout=1)
if __name__=='__main__': unittest.main()
