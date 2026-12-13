"""Frame parsing and pressure-to-video alignment. (The CineRemote patch is covered by test_patch.py.)"""
import tempfile
import unittest

import session_server
from align_video import align, interpolate, nearest
from load_take import pressure_times_ns
from session_server import Capture, parse_frame

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder


class TestParse(unittest.TestCase):
    def test_m_18x64(self):
        vals = list(range(18 * 64))
        line = 'M,18,64,3174,' + ','.join(map(str, vals))
        f = parse_frame(line)
        self.assertEqual(f['values'][0], 0)
        self.assertEqual(f['values'][18 * 64 - 1], 1151)
        self.assertEqual((f['rows'], f['cols'], f['units'], f['saturation_mv']), (18, 64, 'mV', 3174))
        self.assertIsNone(parse_frame(line + ',15'))
        self.assertIsNone(parse_frame('I,scan_ms=66.0,fps=14'))
        self.assertIsNone(parse_frame('M,1,2,3174,5,-1'))
        self.assertIsNone(parse_frame('M,1,2,3174,5,70000'))       # doesn't fit uint16

    def test_legacy_f_3x5(self):
        f = parse_frame('F,3,5,' + ','.join(str(x) for x in range(15)))
        self.assertEqual(f['units'], 'raw_adc')


class TestAlign(unittest.TestCase):
    def test_interpolation(self):
        self.assertAlmostEqual(interpolate(5, [(0, 1), (10, 21)]), 11)
        self.assertEqual(nearest([0., .033, .066], .04), 1)

    def test_align_take_times_to_video_frames(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Capture(td, demo=True)
            cap.handle_line('M,1,2,3174,0,0')
            self.assertTrue(cap.start('test')[0])
            anchor = cap._take.anchor_mono_ns
            for i in range(10):                                    # 10 frames, 100 ms apart
                cap.handle_line('M,1,2,3174,0,0', anchor + i * 100_000_000)
            ok, folder = cap.stop('test')
            times = pressure_times_ns(folder)
            self.assertEqual(times, [i * 100_000_000 for i in range(10)])
            video = [k / 30 for k in range(60)]                      # 30 fps clips
            # Frame 0 is seen at camera A frame 3 and camera B frame 0; frame 9 at A 30 and B 27.
            marks = [{'pressure_frame_index': 0, 'camera_a_frame': 3, 'camera_b_frame': 0},
                     {'pressure_frame_index': 9, 'camera_a_frame': 30, 'camera_b_frame': 27}]
            rows = align(times, marks, video, video)
            self.assertEqual(len(rows), 10)
            self.assertEqual(rows[0][:3], [0, 0, 3])
            self.assertEqual((rows[5][2], rows[5][5]), (18, 15))
            with self.assertRaises(ValueError):
                align(times, [{'pressure_frame_index': 10, 'camera_a_frame': 0, 'camera_b_frame': 0}], video, video)


if __name__ == '__main__':
    unittest.main()
