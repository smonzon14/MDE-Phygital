"""Posture labels and movement events from a synthetic person: back, a roll onto the left side and back, a sit-up,
sitting at the edge, one failed attempt to rise, then standing up and leaving the mat."""
import unittest

import numpy as np

from mat2pose import contact, posture, takes

JOINTS = ['nose', 'left_shoulder', 'right_shoulder', 'left_elbow', 'right_elbow', 'left_wrist', 'right_wrist',
          'left_hip', 'right_hip', 'left_knee', 'right_knee', 'left_ankle', 'right_ankle', 'left_heel', 'right_heel',
          'left_foot_index', 'right_foot_index']
FPS = 15.0
# keyframes: time s -> trunk elevation deg, roll deg (0 back, 90 left side down), hip height m, legs ('bed' along the
# mattress, 'edge' over the side, 'stand' under the hips)
KEYS = [(0, 0, 0, 0.08, 'bed'), (10, 0, 0, 0.08, 'bed'), (11.5, 0, 90, 0.08, 'bed'), (18, 0, 90, 0.08, 'bed'),
        (19.5, 0, 0, 0.08, 'bed'), (24, 0, 0, 0.08, 'bed'), (26, 85, 0, 0.0, 'edge'), (32, 85, 0, 0.0, 'edge'),
        (32.6, 60, 0, 0.0, 'edge'), (33.2, 58, 0, 0.09, 'edge'), (33.8, 70, 0, 0.0, 'edge'), (34.6, 85, 0, 0.0, 'edge'),
        (40, 85, 0, 0.0, 'edge'), (40.6, 55, 0, 0.0, 'edge'), (41.4, 75, 0, 0.30, 'stand'), (42.0, 88, 0, 0.45, 'stand'),
        (50, 88, 0, 0.45, 'stand')]


def at(t, keys=None):
    """Trunk elevation, roll, hip height and legs at time t (linear between keyframes)."""
    keys = keys or KEYS
    for (t0, e0, r0, h0, l0), (t1, e1, r1, h1, l1) in zip(keys, keys[1:]):
        if t0 <= t <= t1:
            u = (t - t0) / (t1 - t0)
            return e0 + u * (e1 - e0), r0 + u * (r1 - r0), h0 + u * (h1 - h0), l1 if u > 0.5 else l0
    return keys[-1][1:]


def skeleton(elev, roll, hip_h, legs):
    """17 joints in mat axes (x along the bed, y across, z up), lying with the head towards +x."""
    e, r = np.radians(elev), np.radians(roll)
    hip = np.array([0.8, 0.22, hip_h])
    s = np.array([np.cos(e), 0, np.sin(e)])                       # headward
    a = np.cos(r) * np.array([0, -1.0, 0]) + np.sin(r) * np.array([0, 0, -1.0])   # towards the left; down when on it
    f = np.cross(a, s)                                             # chest
    sh = hip + 0.5 * s
    j = {'nose': hip + 0.68 * s + 0.09 * f, 'left_shoulder': sh + 0.18 * a, 'right_shoulder': sh - 0.18 * a,
         'left_hip': hip + 0.12 * a, 'right_hip': hip - 0.12 * a}
    for side, k in (('left', 1), ('right', -1)):
        j[f'{side}_elbow'] = sh + k * 0.2 * a - 0.25 * s
        j[f'{side}_wrist'] = hip + k * 0.25 * a + 0.12 * f + np.array([0, 0, 0.1])     # hands on the thighs
        base = hip + k * 0.1 * a
        if legs == 'bed':
            knee, ankle = base - 0.45 * s, base - 0.9 * s
        elif legs == 'edge':
            knee = base + np.array([0, -0.42, 0])
            ankle = knee + np.array([0, 0, -0.42])
        else:
            knee, ankle = base - np.array([0, 0, 0.45]), base - np.array([0, 0, 0.88])
        j[f'{side}_knee'], j[f'{side}_ankle'] = knee, ankle
        j[f'{side}_heel'] = ankle + np.array([-0.05, 0, -0.03])
        j[f'{side}_foot_index'] = ankle + np.array([0.12, 0, -0.05])
    return np.array([j[n] for n in JOINTS])


def take(keys=None, seconds=50):
    t = np.arange(0, seconds, 1 / FPS)
    xyz = np.stack([skeleton(*at(x, keys)) for x in t])
    # pressure: a body-sized patch while the hips are on the mattress, fading as they lift (gone by 8 cm up)
    frames = np.zeros((len(t), 18, 64), dtype=np.uint16)
    for i, x in enumerate(t):
        _, _, h, legs = at(x, keys)
        load = 1.0 if legs == 'bed' else np.clip(1 - h / 0.08, 0, 1)   # lying: the whole back is down
        frames[i, 4:14, 20:44] = int(600 * load)
    mat = takes.geometry_from_corners([[0, 0, 0], [1.6, 0, 0], [1.6, 0.45, 0], [0, 0.45, 0]], 18, 64)
    return t, xyz, frames, mat


class Posture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t, cls.xyz, cls.frames, cls.mat = take()
        cls.con = contact.frame_contact(cls.frames, contact.DEFAULTS)
        cls.codes, cls.ev, cls.summ, cls.feat = posture.analyse(cls.t, cls.xyz, None, cls.mat, JOINTS, cls.frames,
                                                                cls.con)

    def label(self, t):
        return posture.NAMES[self.codes[np.searchsorted(self.t, t)]]

    def events(self, kind):
        return [e for e in self.ev if e['type'] == kind]

    def test_postures(self):
        for t, name in ((5, 'back'), (15, 'left side'), (22, 'back'), (29, 'sitting at edge'), (37, 'sitting at edge'),
                        (45, 'standing')):
            self.assertEqual(self.label(t), name, t)

    def test_turns_sit_up_and_edge_sitting(self):
        self.assertEqual([(e['from'], e['to']) for e in self.events('turn')], [('back', 'left side'), ('left side', 'back')])
        su = self.events('sit_up')
        self.assertEqual(len(su), 1)
        self.assertAlmostEqual(su[0]['t'], 24.4, delta=0.3)              # the trunk leaves the lying band (20 deg)
        self.assertAlmostEqual(su[0]['duration_s'], 1.0, delta=0.3)      # ... and is upright (60 deg) ~1 s later
        self.assertFalse(su[0]['rolled_first'])
        self.assertGreaterEqual(len(self.events('edge_sit')), 1)

    def test_failed_attempt_then_stand_up(self):
        att = self.events('rise_attempt')
        self.assertEqual(len(att), 1, self.ev)
        self.assertAlmostEqual(att[0]['t'], 32.9, delta=0.5)
        self.assertEqual(att[0]['by'], 'skeleton+mat')
        self.assertFalse(att[0]['reached_standing_height'])
        st = self.events('stand_up')
        self.assertEqual(len(st), 1)
        self.assertEqual(st[0]['before'], 'sitting at edge')
        self.assertGreater(st[0]['lean_phase_s'], 0.2)                    # leaning forward before seat-off
        self.assertGreater(st[0]['peak_lean_deg'], 20)
        self.assertEqual((st[0]['hands'], st[0]['forearms']), ('none', 'none'))   # hands on the thighs
        self.assertEqual(len(self.events('exit')), 1)
        self.assertEqual(self.summ['stand_ups'], 1)
        self.assertEqual(self.summ['rise_attempts'], 1)

    def test_which_arm_pushed(self):
        lw, rw = JOINTS.index('left_wrist'), JOINTS.index('right_wrist')
        le = JOINTS.index('left_elbow')
        k = (self.t >= 39.5) & (self.t <= 41.3)                         # around the seat-off of the stand-up
        one = self.xyz.copy()
        one[k, lw] = [0.8, 0.22 - 0.30, 0.02]                           # left hand on the mattress, the elbow above

        def arms(xyz):
            _, ev, _, _ = posture.analyse(self.t, xyz, None, self.mat, JOINTS, self.frames, self.con)
            return [(e['hands'], e['forearms']) for e in ev if e['type'] == 'stand_up']
        self.assertEqual(arms(one), [('left', 'none')])
        both = one.copy()
        both[k, rw] = [0.8, 0.22 + 0.30, 0.02]
        self.assertEqual(arms(both), [('both', 'none')])
        far = self.xyz.copy()                                           # 70 cm out from the hips still counts
        far[k, lw] = [0.8, 0.22 - 0.70, 0.02]
        far[k, le] = [0.8, 0.22 - 0.62, 0.25]
        self.assertEqual(arms(far), [('left', 'none')])
        flat = self.xyz.copy()                                          # forearm along the mattress: a prop
        flat[k, lw] = [0.8, 0.22 - 0.45, 0.02]
        flat[k, le] = [0.8, 0.22 - 0.20, 0.03]
        self.assertEqual(arms(flat), [('none', 'left')])
        hanging = self.xyz.copy()                                       # arm hanging off the side: no support
        hanging[k, lw] = [0.8, 0.22 - 0.30, -0.45]
        self.assertEqual(arms(hanging), [('none', 'none')])
        # the pose detector swapping left and right (caught by the nose) doesn't move the push to the other arm
        swap = [JOINTS.index(n.replace('left', 'TMP').replace('right', 'left').replace('TMP', 'right')) for n in JOINTS]
        self.assertEqual(arms(one[:, swap]), [('left', 'none')])

    def test_hand_contact_targets_and_a_models_own_output(self):
        lw = JOINTS.index('left_wrist')
        k = (self.t >= 39.5) & (self.t <= 41.3)
        one = self.xyz.copy()
        one[k, lw] = [0.8, 0.22 - 0.30, 0.02]                           # left hand on the mattress, the elbow above
        lab, known = posture.support_targets(one, np.ones(one.shape[:2]), self.mat, JOINTS)
        self.assertEqual(lab.shape, (len(self.t), 4))
        self.assertTrue(lab[k, 0].all())                                 # hand_left
        self.assertFalse(lab[:, 1].any() or lab[~k, 0].any())
        self.assertTrue((known == 1).all())
        w = np.ones(one.shape[:2])
        w[:, lw] = 0                                                     # no left wrist: the left side is unknown
        _, known = posture.support_targets(one, w, self.mat, JOINTS)
        self.assertFalse(known[:, [0, 2]].any())
        self.assertTrue(known[:, [1, 3]].all())
        # a model's own hand-contact output stands in for the gate on its skeleton: the right hand, from it alone
        sup = np.zeros((len(self.t), 4))
        sup[k, 1] = 0.9
        _, ev, _, feat = posture.analyse(self.t, self.xyz, None, self.mat, JOINTS, self.frames, self.con, support=sup)
        self.assertEqual([(e['hands'], e['forearms']) for e in ev if e['type'] == 'stand_up'], [('right', 'none')])
        self.assertTrue(feat['arm_known_l'].all())

    def test_swapped_left_right_still_reads_as_the_back(self):
        swap = [JOINTS.index(n.replace('left', 'TMP').replace('right', 'left').replace('TMP', 'right')) for n in JOINTS]
        codes, _, _, feat = posture.analyse(self.t, self.xyz[:, swap], None, self.mat, JOINTS)
        k = np.searchsorted(self.t, 5)
        self.assertTrue(feat['swapped'][k])
        self.assertEqual(posture.NAMES[codes[k]], 'back')

    def test_model_frames_with_a_gap_are_not_bridged(self):
        # a model predicts only near contact: drop the frames while the person is away; the stand-up stays the same
        keep = self.con | (self.t < 42.3)
        codes, ev, _, _ = posture.analyse(self.t[keep], self.xyz[keep], None, self.mat, JOINTS, self.frames[keep],
                                          self.con[keep], t_end=float(self.t[-1]))
        st = [e for e in ev if e['type'] == 'stand_up']
        self.assertEqual(len(st), 1)
        self.assertAlmostEqual(st[0]['t'], self.events('stand_up')[0]['t'], delta=0.1)


class StandAndSitBack(unittest.TestCase):
    def test_a_short_stand_is_a_stand_up_and_a_sit_down(self):
        keys = [(0, 85, 0, 0.0, 'edge'), (8, 85, 0, 0.0, 'edge'), (8.6, 55, 0, 0.0, 'edge'), (9.4, 75, 0, 0.30, 'stand'),
                (10.0, 88, 0, 0.45, 'stand'), (12.5, 88, 0, 0.45, 'stand'), (13.3, 70, 0, 0.10, 'edge'),
                (13.8, 85, 0, 0.0, 'edge'), (24, 85, 0, 0.0, 'edge')]
        t, xyz, frames, mat = take(keys, seconds=24)
        con = contact.frame_contact(frames, contact.DEFAULTS)
        _, ev, summ, _ = posture.analyse(t, xyz, None, mat, JOINTS, frames, con)
        kinds = [e['type'] for e in ev if e['type'] in ('stand_up', 'sit_down', 'exit', 'rise_attempt')]
        self.assertEqual(kinds, ['stand_up', 'exit', 'sit_down'], ev)   # off the mat over 3 s: also left the mat
        sd = [e for e in ev if e['type'] == 'sit_down'][0]
        self.assertAlmostEqual(sd['stood_s'], 4.8, delta=0.6)
        self.assertEqual(sd['to'], 'sitting at edge')
        self.assertEqual((summ['stand_ups'], summ['sit_downs'], summ['exits']), (1, 1, 1))
        self.assertFalse([e for e in ev if e['type'] == 'return'])     # sitting down is not a plain return
        # how it went: touchdown ~13.47 s (hips 6.7 cm up), 80% of the sitting load ~0.25 s later, the hips left
        # standing height (27 cm) at ~12.9 s, the trunk 70 deg at its lowest against 85 sitting, hands on the thighs
        self.assertAlmostEqual(sd['load_rise_s'], 0.25, delta=0.15)
        self.assertAlmostEqual(sd['descent_s'], 0.6, delta=0.2)
        self.assertAlmostEqual(sd['lean_deg'], 14, delta=4)
        self.assertEqual((sd['hands'], sd['forearms']), ('none', 'none'))
        self.assertIsNotNone(summ['sit_down_load_rise_median_s'])
        # a model's skeletons stop while nobody is on the mat: no descent, the lean from touchdown on only
        used = np.flatnonzero(con)
        _, ev, _, _ = posture.analyse(t[used], xyz[used], None, mat, JOINTS, frames[used], con[used], t_end=float(t[-1]))
        sd2 = [e for e in ev if e['type'] == 'sit_down'][0]
        self.assertIsNone(sd2['descent_s'])
        self.assertAlmostEqual(sd2['load_rise_s'], sd['load_rise_s'], delta=0.07)
        self.assertLess(sd2['lean_deg'], sd['lean_deg'])


if __name__ == '__main__':
    unittest.main()
