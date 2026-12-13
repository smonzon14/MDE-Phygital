"""Live inference (mat2pose/stream.py): the model's window over a frame stream (bridging skipped frames, starting
over after long gaps or a board restart, the contact gate), the engine around a small real model (same output as
calling the model on the encoded window; a "mat" model's output moved into the registration's frame), and the
posture and events it reports as a synthetic person moves, against posture.py on the whole recording."""
import tempfile
import unittest
from pathlib import Path

import numpy as np

from mat2pose import clean, contact, posture, stream, takes
try:                                          # python -m unittest tests.test_stream
    from tests.test_posture import JOINTS, take
except ImportError:                           # python -m unittest discover -s tests
    from test_posture import JOINTS, take

CFG = {'data': {'window': 13, 'target': 4, 'bridge_frames': 2,
                'contact': {'cell_mv': 100, 'min_cells': 20, 'floor_mv': 30, 'clip_mv': 1500, 'min_total_mv': 8000}},
       'clean': {}}
ON = np.zeros((18, 64), dtype=np.uint16)
ON[4:14, 20:44] = 600                         # 240 cells: someone on the mat
OFF = np.zeros((18, 64), dtype=np.uint16)
TOUCH = np.zeros((18, 64), dtype=np.uint16)
TOUCH[0:2, 20:52] = 400                       # 64 cells along the mat's edge: thighs against it, standing beside the bed
CORNERS = [[0, 0, 0], [1.6, 0, 0], [1.6, 0.45, 0], [0, 0.45, 0]]


def window(bridge=None):
    calls = []

    def predict(x, sat):
        calls.append(x)
        return np.full((17, 3), float(len(calls)))
    return stream.Window(CFG, predict, bridge), calls


class WindowStream(unittest.TestCase):
    def feed(self, w, seqs, frame=ON):
        out = []
        for s in seqs:
            out += w.push(s, s / 15, s, frame, 3165)
        return out

    def test_one_prediction_per_frame_once_the_window_is_full(self):
        w, calls = window()
        out = self.feed(w, range(1, 13))
        self.assertEqual(out, [])
        out = self.feed(w, [13, 14])
        self.assertEqual([t['key'] for t, _ in out], [9, 10])        # 8 frames before the target, 4 after
        self.assertEqual(calls[0].shape, (13, 18, 64))

    def test_short_skips_are_bridged_long_ones_start_over(self):
        w, _ = window()
        self.feed(w, range(1, 14))
        out = self.feed(w, [16])                                     # 14, 15 skipped: two stand-ins
        self.assertEqual(len(out), 3)
        self.assertEqual([t['filled'] for t, _ in out], [False, False, False])
        self.assertTrue(any(e['filled'] for e in w.buf))
        self.assertEqual(self.feed(w, [20]), [])                     # 3 skipped: more than bridge_frames
        self.assertEqual(len(w.buf), 1)

    def test_a_repeat_is_dropped_and_a_counter_going_back_starts_over(self):
        w, _ = window()
        self.feed(w, range(100, 113))
        self.assertEqual(self.feed(w, [112]), [])
        self.assertEqual(len(w.buf), 13)
        self.feed(w, [1])                                            # the board restarted
        self.assertEqual(len(w.buf), 1)
        self.assertEqual(len(self.feed(w, range(2, 14))), 1)         # and frames keep coming through

    def test_no_prediction_while_nobody_is_on_the_mat(self):
        w, calls = window()
        out = self.feed(w, range(1, 20), OFF)
        self.assertTrue(out)
        self.assertTrue(all(xyz is None for _, xyz in out))
        self.assertEqual(calls, [])
        out = self.feed(w, [20], ON)                                 # one frame with contact: the window counts
        self.assertIsNotNone(out[0][1])

    def test_a_touch_gets_a_skeleton_but_is_not_someone_on_the_mat(self):
        w, calls = window()
        out = self.feed(w, range(1, 40), TOUCH)                      # standing beside the bed, touching its edge
        self.assertTrue(out)
        self.assertTrue(all(xyz is not None and t['touch'] and not t['contact'] for t, xyz in out))
        self.feed(w, range(40, 60), ON)                              # sits down
        out = self.feed(w, range(60, 80), TOUCH)                     # lifting off: still on the mat until the touch ends
        self.assertTrue(all(t['contact'] for t, _ in out if t['key'] >= 60))
        self.feed(w, range(80, 82), OFF)
        out = self.feed(w, range(82, 120), TOUCH)                    # a touch after a break: a skeleton, not contact
        self.assertTrue(all(t['touch'] and not t['contact'] and xyz is not None for t, xyz in out if t['key'] >= 82))
        out = self.feed(w, range(120, 140), OFF)
        self.assertEqual([t['key'] for t, xyz in out if xyz is not None], list(range(116, 128)))  # 8 frames after


def tiny_model(path, frame='tag:1'):
    import torch
    from mat2pose import model as model_mod
    torch.manual_seed(0)
    mean = np.zeros((17, 3), dtype=np.float32)
    mean[:, 0] = np.linspace(0.2, 1.4, 17)
    mean[:, 2] = 0.15
    net = model_mod.build('cnn', in_channels=26, n_joints=17, rows=18, cols=64, width=4, hidden=16, dropout=0.0,
                          mean_pose=mean, scale=0.2)
    torch.save({'state_dict': net.state_dict(), 'config': dict(CFG, model={'name': 'cnn', 'width': 4, 'hidden': 16,
                                                                           'dropout': 0.0}),
                'joints': JOINTS, 'channels': 26, 'rows': 18, 'cols': 64, 'frame': frame, 'mean_pose': mean,
                'scale': 0.2, 'train_takes': [], 'body_features': [], 'model_kwargs': {}}, path)
    return net.eval()


class EngineWithAModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_frames(self, eng, n=14):
        rng = np.random.default_rng(1)
        frames = [(ON + rng.integers(0, 300, ON.shape)).astype('<u2') for _ in range(n)]
        out = []
        for k, f in enumerate(frames):
            out += eng.frame_in({'key': k, 't': k / 15, 'seq': k, 'sat': 3165, 'rows': 18, 'cols': 64}, f.tobytes())
        return frames, [m for m in out if m['op'] == 'pred']

    def expected(self, net, frames, end):
        import torch
        x = clean.encode(np.stack(frames[end - 13:end]).astype(np.float32), clean.settings(CFG), 3165.0,
                         dict(takes.DEFAULT_CIRCUIT))
        with torch.no_grad():
            return net(torch.from_numpy(x[None])).numpy()[0]

    def test_tag_frame_model_predicts_what_the_model_says(self):
        path = Path(self.tmp.name) / 'model.pt'
        net = tiny_model(path)
        eng = stream.Engine(path)
        self.assertFalse(eng.set_mat({'corners': CORNERS, 'rows': 18, 'cols': 64, 'tag_id': 2})['ok'])
        reply = eng.set_mat({'corners': CORNERS, 'rows': 18, 'cols': 64, 'tag_id': 1})
        self.assertTrue(reply['ok'])
        self.assertEqual(reply['up'], [0.0, 0.0, 1.0])                # the training skeletons were above the mat
        frames, preds = self.run_frames(eng)
        self.assertEqual([p['key'] for p in preds], [8, 9])
        np.testing.assert_allclose(preds[0]['xyz'], self.expected(net, frames, 13), atol=1e-4)

    def test_mat_frame_model_output_is_moved_into_the_registration(self):
        path = Path(self.tmp.name) / 'model.pt'
        net = tiny_model(path, frame='mat')
        eng = stream.Engine(path)
        shifted = [[x + 0.5, y - 0.2, z + 0.1] for x, y, z in CORNERS]
        self.assertTrue(eng.set_mat({'corners': shifted, 'rows': 18, 'cols': 64, 'tag_id': 7})['ok'])
        frames, preds = self.run_frames(eng)
        np.testing.assert_allclose(preds[0]['xyz'], self.expected(net, frames, 13) + [0.5, -0.2, 0.1], atol=1e-4)

    def test_wrong_mat_size_is_reported(self):
        path = Path(self.tmp.name) / 'model.pt'
        tiny_model(path)
        eng = stream.Engine(path)
        eng.set_mat({'corners': CORNERS, 'rows': 18, 'cols': 64, 'tag_id': 1})
        out = eng.frame_in({'key': 0, 't': 0, 'seq': 0, 'rows': 16, 'cols': 64}, bytes(16 * 64 * 2))
        self.assertEqual(out[0]['op'], 'error')


class LivePosture(unittest.TestCase):
    """The synthetic person of test_posture as a live stream: what a skeleton-perfect model would report."""

    @classmethod
    def setUpClass(cls):
        t, xyz, frames, mat = take()
        w = stream.Window(CFG, lambda x, sat: None)
        track = stream.PostureTrack(JOINTS, mat, events=True)
        by_t = {round(float(x), 4): k for k, x in enumerate(t)}
        cls.live, cls.events, used = {}, [], []
        w.predict = lambda x, sat: xyz[by_t[round(float(w.buf[w.back]['t']), 4)]]
        for k in range(len(t)):
            for target, p in w.push(k, t[k], k, frames[k], 3165):
                i = by_t[round(target['t'], 4)]
                if p is not None:
                    track.add(target['t'], p, target['contact'], target['load'])
                    cls.live[i] = track.current()[0]
                    used.append(i)
                else:
                    cls.live[i] = stream.OFF_MAT
                cls.events += track.events(target['t'], target['t'])
        cls.events += track.events(1e9, float(t[-1]))
        cls.track = track
        # offline: posture.py over the same frames (those with someone on the mat), as for a model's predictions
        used = np.array(used)
        con = contact.frame_contact(frames, contact.DEFAULTS)[used]           # contact runs along all the frames
        _, cls.offline, _, _ = posture.analyse(t[used], xyz[used], None, mat, JOINTS, frames[used], con,
                                               t_end=float(t[-1]))
        cls.t = t

    def at(self, s):
        return self.live[int(np.argmin(np.abs(self.t - s)))]

    def test_posture_now(self):
        self.assertEqual(self.at(5), 'back')
        self.assertEqual(self.at(15), 'left side')
        self.assertEqual(self.at(30), 'sitting at edge')
        self.assertEqual(self.at(48), stream.OFF_MAT)

    def test_events_match_posture_on_the_whole_recording(self):
        live = sorted(e['type'] for e in self.events)
        offline = sorted(e['type'] for e in self.offline)
        self.assertEqual(live, offline)
        for kind in ('turn', 'sit_up', 'stand_up', 'exit'):
            self.assertIn(kind, live)

    def test_trace_for_an_event_replay(self):
        eng = stream.Engine.__new__(stream.Engine)                   # the trace needs only the model's track
        eng.model_track = self.track
        tr = eng.trace({'id': 7, 't0': 22.0, 't1': 30.0})
        self.assertEqual((tr['op'], tr['id']), ('trace', 7))
        self.assertTrue(22.0 <= tr['t'][0] < 22.2 and 29.8 < tr['t'][-1] <= 30.0)
        n = len(tr['t'])
        self.assertTrue(all(len(tr[k]) == n for k in ('trunk_deg', 'hip_cm', 'load', 'hands', 'forearms')))
        self.assertLess(tr['trunk_deg'][0], 5)                       # lying, then the sit-up at 24.4 s
        self.assertGreater(tr['trunk_deg'][-1], 80)
        self.assertAlmostEqual(tr['hip_cm'][-1], 0, delta=1)
        self.assertEqual(set(tr['hands']), {0})                      # hands on the thighs
        self.assertEqual(eng.trace({'id': 8, 't0': 900, 't1': 901})['t'], [])



class LiveSitDown(unittest.TestCase):
    """A sit-down is found as soon as contact is back, before the person has settled: its measurements come in an
    update once they have, the same as posture.py gives over the whole recording."""

    def test_the_update_carries_the_settled_measurements(self):
        keys = [(0, 85, 0, 0.0, 'edge'), (8, 85, 0, 0.0, 'edge'), (8.6, 55, 0, 0.0, 'edge'), (9.4, 75, 0, 0.30, 'stand'),
                (10.0, 88, 0, 0.45, 'stand'), (12.5, 88, 0, 0.45, 'stand'), (13.3, 70, 0, 0.10, 'edge'),
                (13.8, 85, 0, 0.0, 'edge'), (24, 85, 0, 0.0, 'edge')]
        t, xyz, frames, mat = take(keys, seconds=24)
        w = stream.Window(CFG, lambda x, sat: None)
        track = stream.PostureTrack(JOINTS, mat, events=True)
        by_t = {round(float(x), 4): k for k, x in enumerate(t)}
        w.predict = lambda x, sat: xyz[by_t[round(float(w.buf[w.back]['t']), 4)]]
        first, final, used = {}, {}, []
        for k in range(len(t)):
            for target, p in w.push(k, t[k], k, frames[k], 3165):
                if p is not None:
                    track.add(target['t'], p, target['contact'], target['load'])
                    used.append(by_t[round(target['t'], 4)])
                for e in track.events(target['t'], target['t']):
                    first[e['type']] = final[e['type']] = e
                for e in track.pop_updates():
                    final[e['type']] = e
        self.assertIsNone(first['sit_down']['load_rise_s'])                  # found at touchdown
        used = np.array(used)
        con = contact.frame_contact(frames, contact.DEFAULTS)[used]           # contact runs along all the frames
        _, offline, _, _ = posture.analyse(t[used], xyz[used], None, mat, JOINTS, frames[used], con, t_end=float(t[-1]))
        off = [e for e in offline if e['type'] == 'sit_down'][0]
        for k in ('load_rise_s', 'lean_deg', 'stood_s', 'hands'):
            self.assertEqual(final['sit_down'][k], off[k], k)



class LongStretches(unittest.TestCase):
    """Longer than the history: sitting at the edge for over two minutes, then up and away for four and a half (no
    skeletons meanwhile), then back to sit down. Each movement is reported once (the history stops moving while
    nobody is on the mat; a long sit's start leaving the history is not a new one), and the sit-down still finds
    the stand-up 270 s before."""

    def test_each_movement_once(self):
        keys = [(0, 0, 0, 0.08, 'bed'), (5, 0, 0, 0.08, 'bed'), (7, 85, 0, 0.0, 'edge'), (140, 85, 0, 0.0, 'edge'),
                (140.6, 55, 0, 0.0, 'edge'), (141.4, 75, 0, 0.30, 'stand'), (142, 88, 0, 0.45, 'stand'),
                (410, 88, 0, 0.45, 'stand'), (410.8, 70, 0, 0.10, 'edge'), (411.3, 85, 0, 0.0, 'edge'),
                (440, 85, 0, 0.0, 'edge')]
        t, xyz, frames, mat = take(keys, seconds=440)
        con = contact.frame_contact(frames, contact.DEFAULTS)
        load = posture.mat_load(frames)
        track = stream.PostureTrack(JOINTS, mat, events=True)
        events = []
        for k in range(len(t)):
            if con[k]:
                track.add(t[k], xyz[k], True, load[k])
            events += track.events(t[k], t[k])
            track.pop_updates()
        kinds = sorted(e['type'] for e in events)
        self.assertEqual(kinds, ['edge_sit', 'edge_sit', 'exit', 'sit_down', 'sit_up', 'stand_up'], events)
        sd = [e for e in events if e['type'] == 'sit_down'][0]
        self.assertAlmostEqual(sd['stood_s'], 270.2, delta=0.5)        # contact off at 140.8 s, back at 411.0
        self.assertLess(len(track.t), 150 * 15)                       # the history stays bounded


if __name__ == '__main__':
    unittest.main()
