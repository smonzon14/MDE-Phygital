import tempfile
import time
import unittest
from pathlib import Path
from session_server import Capture, parse_frame
from patch_cineremote import patch
from align_video import interpolate, nearest

class TestIntegration(unittest.TestCase):
    def test_m_18x64(self):
        vals=list(range(18*64))
        line='M,18,64,3174,'+','.join(map(str,vals))
        f=parse_frame(line)
        self.assertEqual(f['values'][0],0)
        self.assertEqual(f['values'][18*64-1],1151)
        self.assertEqual((f['rows'],f['cols'],f['units']),(18,64,'mV'))
        self.assertIsNone(parse_frame(line+',15'))
        self.assertIsNone(parse_frame('I,scan_ms=66.0,fps=14'))
    def test_demo_f_3x5(self):
        f=parse_frame('F,3,5,'+','.join(str(x) for x in range(15)))
        self.assertEqual(f['units'],'raw_adc')
    def test_session_demo_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            c=Capture(tmp,demo=True)
            c.run_serial()
            for _ in range(100):
                if c.latest:break
                time.sleep(.01)
            self.assertIsNotNone(c.latest)
            ok,msg=c.start('unittest')
            self.assertTrue(ok,msg)
            time.sleep(.24)
            ok,msg2=c.stop('unittest')
            self.assertTrue(ok,msg2)
            self.assertGreater(c.nframes,0)
            self.assertTrue((Path(msg)/'pressure_frames.jsonl').exists())
            self.assertTrue((Path(msg)/'pressure_summary.csv').exists())
            self.assertTrue((Path(msg)/'session.json').exists())
            self.assertFalse(c.active)
            c._stop_thread.set()
            c._thread.join(timeout=1)
    def test_interpolation(self):
        self.assertAlmostEqual(interpolate(5,[(0,1),(10,21)]),11)
        self.assertEqual(nearest([0.,.033,.066],.04),1)
    def test_source_guard(self):
        src='class TopBar(QWidget):\n\n'+('''        for k, h in cams:\n            self.backend.call(k, "start_recording" if start else "stop_recording", source=source)\n''')
        out=patch(src)
        self.assertIn('_pressure_sync_hook("start")',out)
        self.assertIn('_pressure_sync_hook("stop")',out)
        with self.assertRaises(ValueError):patch(out)

if __name__=='__main__':unittest.main()
