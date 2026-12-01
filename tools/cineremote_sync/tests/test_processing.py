"""The pose queue (processing.py) and the per-take stage view, with fake runners and a fake worker script:
no mediapipe needed. pose_worker.py itself is covered by tests/test_pose.py."""
import json
import logging
from pathlib import Path
import sys
import tempfile
import textwrap
import time
import unittest

import session_server
from processing import PoseManager, WorkerRunner, pipeline_summary, pose_readout, quality, take_stages
import pose_settings
from tests.test_transfers import PHONE_A, PHONE_B, Rig, clip, make_take, wait_for

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder
logging.getLogger('mde.processing').setLevel(logging.ERROR)     # the crash test's worker log is expected


def fake_runner(log, seconds=0.3, fail=None, pose_extra=None):
    """A runner that walks the stages; `fail` names a stage that fails; `pose_extra` goes into the result's pose."""
    def run(job, on_event):
        log.append(('start', job.take_id, time.monotonic()))
        stages = ['pose2d_camA', 'pose2d_camB', 'calibration', 'triangulation']
        on_event({'event': 'start', 'stages': stages})
        for st in stages:
            for i in range(5):
                while job.paused.is_set() and not job.cancel.is_set():
                    time.sleep(0.01)
                if job.cancel.is_set():
                    return
                on_event({'event': 'progress', 'stage': st, 'pct': i * 25.0, 'fps': 100.0, 'eta_s': 1.0})
                time.sleep(seconds / 20)
            on_event({'event': 'stage_done', 'stage': st, 'ok': st != fail, 'skipped': False,
                      'detail': 'ok', 'error': 'boom' if st == fail else None, 'stats': {}})
        on_event({'event': 'result', 'ok': fail is None, 'warnings': [], 'error': 'boom' if fail else None,
                  'pose': {'status': 'failed' if fail else 'done', 'model': 'fake', 'files': [],
                           **(pose_extra or {})}})
        log.append(('end', job.take_id, time.monotonic()))
    run.error = None
    return run


class TestPoseQueue(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.rig = Rig(self.td.name, phones=(PHONE_A, PHONE_B))
        self.log = []

    def tearDown(self):
        if getattr(self, 'pm', None):
            self.pm.close()
        self.rig.close()
        self.td.cleanup()

    def pose_of(self, take_id):
        return json.loads((Path(self.td.name) / take_id / 'take.json').read_text()).get('pose')

    def test_runs_after_the_copies_and_writes_the_pose_section(self):
        rig = self.rig
        start = time.time() - 120
        make_take(self.td.name, 'T0001_Q', start, 20.0, phones=(PHONE_A, PHONE_B))
        rig.clips['Phone A']['A.mov'] = clip(start, 20, 1000)
        rig.clips['Phone B']['B.mov'] = clip(start, 20, 1000)
        self.pm = pm = PoseManager(rig.capture, rig.tm, fake_runner(self.log), auto=False, tick_s=0.02)
        pm.start()
        rig.tm.queue_take('T0001_Q')
        self.assertTrue(wait_for(lambda: (self.pose_of('T0001_Q') or {}).get('status') == 'done'))
        starts = [e for e in self.log if e[0] == 'start']
        self.assertEqual(len(starts), 1)
        pose = self.pose_of('T0001_Q')
        self.assertEqual(pose['stage_results']['triangulation']['status'], 'done')
        self.assertEqual(pose['reason'], 'after_copy')
        m = json.loads((Path(self.td.name) / 'T0001_Q' / 'take.json').read_text())
        st = {s['id']: s['status'] for s in take_stages(m, Path(self.td.name) / 'T0001_Q', rig.tm, pm)}
        self.assertEqual(set(st.values()), {'done'})
        self.assertEqual(list(st), ['copy_camA', 'copy_camB', 'pose2d_camA', 'pose2d_camB', 'calibration',
                                    'triangulation'])

    def test_runs_again_when_a_missing_clip_arrives_later(self):
        # processed with camB only (camA's clip wasn't found then: it ended late), then camA's copy lands
        rig = self.rig
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0003_L', start, 20.0, phones=(PHONE_A, PHONE_B))
        (folder / 'T0003_L_camB.mov').write_bytes(b'b')
        def mark(m):
            m['cameras']['camA']['transfer'] = {'status': 'no_clip'}
            m['cameras']['camB']['transfer'] = {'status': 'done'}
            m['pose'] = {'status': 'partial', 'files': ['pose2d_camB.csv']}
        m = json.loads((folder / 'take.json').read_text()); mark(m)
        (folder / 'take.json').write_text(json.dumps(m))
        self.pm = pm = PoseManager(rig.capture, rig.tm, fake_runner(self.log), auto=False, tick_s=0.02)
        pm.start()
        pm.notify_copied('T0003_L')                                  # nothing new: camA still missing
        time.sleep(0.2)
        self.assertEqual([e for e in self.log if e[0] == 'start'], [])
        (folder / 'T0003_L_camA.mov').write_bytes(b'a')
        m['cameras']['camA']['transfer'] = {'status': 'done'}
        (folder / 'take.json').write_text(json.dumps(m))
        pm.notify_copied('T0003_L')
        self.assertTrue(wait_for(lambda: (self.pose_of('T0003_L') or {}).get('status') == 'done'))
        self.assertEqual(self.pose_of('T0003_L')['reason'], 'clip_arrived')

    def test_not_ready_until_every_copy_is_finished(self):
        rig = self.rig
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0002_Q', start, 20.0, phones=(PHONE_A, PHONE_B))
        (folder / 'T0002_Q_camA.mov').write_bytes(b'a')
        self.pm = pm = PoseManager(rig.capture, rig.tm, fake_runner(self.log), auto=False)
        m = json.loads((folder / 'take.json').read_text())
        self.assertFalse(pm.ready(m, folder))                       # camB not copied yet
        (folder / 'T0002_Q_camB.mov').write_bytes(b'b')
        self.assertTrue(pm.ready(m, folder))
        m['cameras']['control'] = None                              # CineRemote path: not ours to process
        self.assertFalse(pm.ready(m, folder))

    def test_newest_take_first_and_frozen_while_recording(self):
        rig = self.rig
        t0 = time.time() - 3600
        for i in range(3):
            folder = make_take(self.td.name, f'T000{i + 1}_N', t0 + i * 100, 20.0, phones=(PHONE_A, PHONE_B))
            for s in ('camA', 'camB'):
                (folder / f'T000{i + 1}_N_{s}.mov').write_bytes(b'x')
        self.pm = pm = PoseManager(rig.capture, None, fake_runner(self.log, seconds=0.6), auto=False, tick_s=0.02)
        self.assertEqual(pm.scan(), 3)
        rig.capture.active = True                                   # a take is recording: nothing starts
        pm.start()
        time.sleep(0.3)
        self.assertEqual(self.log, [])
        rig.capture.active = False
        self.assertTrue(wait_for(lambda: any(e[0] == 'start' for e in self.log)))
        rig.capture.active = True                                   # Record all while the first one runs
        self.assertTrue(wait_for(lambda: pm.jobs['T0003_N'].status == 'paused'))
        n_events = len(self.log)
        time.sleep(0.4)
        self.assertEqual(len(self.log), n_events)                   # frozen
        rig.capture.active = False
        self.assertTrue(wait_for(lambda: all((self.pose_of(f'T000{i + 1}_N') or {}).get('status') == 'done'
                                             for i in range(3)), 10))
        order = [e[1] for e in self.log if e[0] == 'start']
        self.assertEqual(order, ['T0003_N', 'T0002_N', 'T0001_N'])
        self.assertEqual(pm.scan(), 0)                              # all have a pose section now

    def test_two_takes_at_once_never_three(self):
        rig = self.rig
        t0 = time.time() - 3600
        for i in range(3):
            folder = make_take(self.td.name, f'T001{i}_P', t0 + i * 100, 20.0, phones=(PHONE_A, PHONE_B))
            for s in ('camA', 'camB'):
                (folder / f'T001{i}_P_{s}.mov').write_bytes(b'x')
        self.pm = pm = PoseManager(rig.capture, None, fake_runner(self.log, seconds=0.4), auto=False, tick_s=0.02,
                                   max_parallel=2)
        pm.scan()
        pm.start()
        self.assertTrue(wait_for(lambda: all((self.pose_of(f'T001{i}_P') or {}).get('status') == 'done'
                                             for i in range(3)), 10))
        edges = sorted((t, +1 if kind == 'start' else -1) for kind, _, t in self.log)
        running, most = 0, 0
        for _, d in edges:
            running += d
            most = max(most, running)
        self.assertEqual(most, 2)
        self.assertEqual([e[1] for e in self.log if e[0] == 'start'][:2], ['T0012_P', 'T0011_P'])   # newest first

    def test_failure_is_a_failed_stage_with_reprocess(self):
        rig = self.rig
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0004_F', start, 20.0, phones=(PHONE_A, PHONE_B))
        for s in ('camA', 'camB'):
            (folder / f'T0004_F_{s}.mov').write_bytes(b'x')
        self.pm = pm = PoseManager(rig.capture, None, fake_runner(self.log, fail='calibration'), auto=False,
                                   tick_s=0.02)
        pm.start()
        pm.scan()
        self.assertTrue(wait_for(lambda: (self.pose_of('T0004_F') or {}).get('status') == 'failed'))
        m = json.loads((folder / 'take.json').read_text())
        st = {s['id']: s for s in take_stages(m, folder, None, pm)}
        self.assertEqual(st['calibration']['status'], 'failed')
        self.assertEqual(st['calibration']['action'], 'reprocess')
        self.assertEqual(st['pose2d_camA']['status'], 'done')
        summary = pipeline_summary(None, pm)
        self.assertEqual(summary['failed'], 1)
        pm.runner = fake_runner(self.log)
        ok, msg = pm.reprocess('T0004_F')
        self.assertTrue(ok, msg)
        self.assertTrue(wait_for(lambda: (self.pose_of('T0004_F') or {}).get('status') == 'done'))
        self.assertFalse(pm.reprocess('../etc')[0])

    def test_reprocess_keeps_the_previous_quality(self):
        rig = self.rig
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0005_R', start, 20.0, phones=(PHONE_A, PHONE_B))
        for s in ('camA', 'camB'):
            (folder / f'T0005_R_{s}.mov').write_bytes(b'x')
        old = dict(tri_stats(4.7), settings=pose_settings.clean({'offline_model': 'full'}))
        self.pm = pm = PoseManager(rig.capture, None, fake_runner(self.log, pose_extra=old), auto=False,
                                   tick_s=0.02)
        pm.start()
        pm.scan()
        self.assertTrue(wait_for(lambda: (self.pose_of('T0005_R') or {}).get('status') == 'done'))
        self.assertNotIn('previous', self.pose_of('T0005_R'))
        pm.runner = fake_runner(self.log, pose_extra=dict(tri_stats(73.0), settings=pose_settings.clean({})))
        self.assertTrue(pm.reprocess('T0005_R')[0])
        self.assertTrue(wait_for(lambda: (self.pose_of('T0005_R') or {}).get('reason') == 'reprocess'))
        pose = self.pose_of('T0005_R')
        self.assertEqual(pose['previous']['coverage']['left_arm']['total'], 4.7)
        self.assertEqual(pose['previous']['settings']['offline_model'], 'full')
        r = pose_readout(pose, pose_settings.clean({}))
        self.assertEqual((r['coverage']['left_arm']['total'], r['previous']['coverage']['left_arm']['total']),
                         (73.0, 4.7))
        self.assertEqual(r['settings_changed'], [])
        takes = session_server.list_takes(self.td.name, 5, None, None, pm, None, pose_settings.clean({}))
        q = next(t for t in takes if t['take_id'] == 'T0005_R')['pose']['quality']
        self.assertEqual(q['previous']['coverage']['left_arm']['total'], 4.7)

    def test_copy_stage_states_for_the_dashboard(self):
        rig = self.rig
        start = time.time() - 120
        folder = make_take(self.td.name, 'T0005_S', start, 20.0, phones=(PHONE_A, PHONE_B))
        rig.clips['Phone A']['A.mov'] = clip(start, 20, 1000)
        rig.backend.phones['00000000-0000000000000002']['offline'] = -1      # phone B unreachable
        rig.tm.queue_take('T0005_S')
        self.assertTrue(wait_for(lambda: rig.status('T0005_S', 'camB') == 'waiting_for_phone'))
        self.assertTrue(wait_for(lambda: rig.status('T0005_S', 'camA') == 'done'))
        m = json.loads((folder / 'take.json').read_text())
        st = {s['id']: s for s in take_stages(m, folder, rig.tm, None, rig.cams)}
        self.assertEqual(st['copy_camA']['status'], 'done')
        self.assertEqual(st['copy_camB']['status'], 'needs_user')
        self.assertIn('not reachable', st['copy_camB']['detail'])
        self.assertEqual(st['pose2d_camA']['status'], 'pending')       # after the copies
        summary = pipeline_summary(rig.tm, None)
        self.assertEqual(summary['needs_user'], 1)
        self.assertIn('T0005_S', summary['takes'])


FAKE_WORKER = textwrap.dedent('''
    import json, os, signal, sys, time
    from pathlib import Path
    def say(**ev):
        print(json.dumps(ev), flush=True)
    mode = sys.argv[sys.argv.index('--take') + 1].rsplit('_', 1)[-1]
    say(event='start', stages=['pose2d_camA', 'calibration'])
    for i in range(20):
        say(event='progress', stage='pose2d_camA', pct=i * 5.0, fps=100.0, eta_s=1.0)
        time.sleep(0.05)
    if mode == 'CRASH':
        print('Traceback: something broke', file=sys.stderr, flush=True)
        sys.exit(3)
    once = Path(sys.argv[sys.argv.index('--take') + 1]) / '.stopped_once'
    if mode == 'TERM' or (mode == 'TERMONCE' and not once.exists()):
        once.write_text('')
        os.kill(os.getpid(), signal.SIGTERM)            # stopped from outside (like stopping the recorder's tree)
        time.sleep(5)
    say(event='stage_done', stage='pose2d_camA', ok=True, skipped=False, detail='ok', error=None, stats={})
    say(event='stage_done', stage='calibration', ok=False, skipped=True, detail="cameras don't see a common tag",
        error=None, stats={})
    say(event='result', ok=True, warnings=['w'], error=None, pose={'status': 'partial', 'files': []})
''')


def tri_stats(left_arm, cvs=(0.02, 0.03, 0.05)):
    """A pose section's triangulation stats, as pose_worker.py writes them (coverage and bone jitter only)."""
    groups = {g: {'total': 90.0, 'two_view': 80.0, 'one_view': 8.0, 'filled': 2.0}
              for g in ('head', 'torso', 'right_arm', 'left_leg', 'right_leg')}
    groups['left_arm'] = {'total': left_arm, 'two_view': min(left_arm, 4.7), 'one_view': max(0, left_arm - 4.7),
                          'filled': 0.0}
    return {'stages': {'triangulation': {'coverage_3d_pct': {'person_frames': 100, 'joints': {}, 'groups': groups},
                                         'bone_jitter': {f'b{i}': {'median_m': 0.3, 'cv': c}
                                                         for i, c in enumerate(cvs)}}}}


class TestQualityReadout(unittest.TestCase):
    def test_quality_from_the_pose_section(self):
        self.assertIsNone(quality(None))
        self.assertIsNone(quality({'status': 'done', 'stages': {'triangulation': {'frames': 10}}}))
        q = quality(tri_stats(73.0))
        self.assertEqual(q['coverage']['left_arm'], {'total': 73.0, 'two_view': 4.7})
        self.assertEqual(list(q['coverage']), ['head', 'torso', 'left_arm', 'right_arm', 'left_leg', 'right_leg'])
        self.assertEqual(q['bone_cv'], 0.03)
        self.assertEqual(quality(tri_stats(50.0, cvs=(0.02, 0.04)))['bone_cv'], 0.03)

    def test_settings_changed_ignores_live_and_inactive_values(self):
        cur = pose_settings.clean({})
        pose = dict(tri_stats(73.0), settings=dict(cur, live_fps=4, smooth_beta=2.0, contrast_strength=5.0),
                    model='pose_landmarker_heavy')
        r = pose_readout(pose, cur)
        self.assertEqual(r['settings_changed'], [])
        self.assertEqual(r['model'], 'heavy')
        self.assertIsNone(r['previous'])
        pose['settings'] = dict(cur, offline_model='full', max_gap_s=0.0)
        keys = [c['key'] for c in pose_readout(pose, cur)['settings_changed']]
        self.assertEqual(keys, ['offline_model', 'max_gap_s'])
        self.assertIsNone(pose_readout(dict(tri_stats(73.0)), cur)['settings_changed'])   # older takes: unknown
        self.assertIsNone(pose_readout(pose, None)['settings_changed'])


class TestWorkerRunner(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        (root / 'models').mkdir()
        for m in ('full', 'heavy'):
            (root / 'models' / f'pose_landmarker_{m}.task').write_bytes(b'model')
        self.script = root / 'pose_worker.py'
        self.script.write_text(FAKE_WORKER)
        self.runner = WorkerRunner(sys.executable, self.script)
        self.sessions = root / 'sessions'

    def tearDown(self):
        self.td.cleanup()

    def run_take(self, take_id, pause=False):
        folder = make_take(self.sessions, take_id, time.time() - 120, 10.0, phones=(PHONE_A,))
        (folder / f'{take_id}_camA.mov').write_bytes(b'x')
        cap = type('C', (), {'output': self.sessions, 'active': False, 'folder': None})()
        pm = PoseManager(cap, None, self.runner, auto=False, tick_s=0.02)
        pm.start()
        try:
            pm.scan()
            if pause:
                self.assertTrue(wait_for(lambda: (pm.jobs[take_id].stages.get('pose2d_camA') or {}).get('pct')))
                cap.active = True
                self.assertTrue(wait_for(lambda: pm.jobs[take_id].stopped))
                time.sleep(0.2)
                pct = pm.jobs[take_id].stages['pose2d_camA'].get('pct')
                time.sleep(0.4)
                self.assertEqual(pm.jobs[take_id].stages['pose2d_camA'].get('pct'), pct)   # SIGSTOP'ed
                cap.active = False
            self.assertTrue(wait_for(lambda: pm.jobs[take_id].status in ('done', 'failed'), 10))
            return json.loads((folder / 'take.json').read_text())['pose'], pm
        finally:
            pm.close()

    def test_protocol_and_result(self):
        self.assertIsNone(self.runner.error)
        pose, pm = self.run_take('T0001_OK')
        self.assertEqual(pose['status'], 'partial')
        self.assertEqual(pose['stage_results']['calibration']['status'], 'skipped')
        self.assertEqual(pose['stage_results']['pose2d_camA']['status'], 'done')

    def test_frozen_with_sigstop_while_recording(self):
        pose, pm = self.run_take('T0002_OK', pause=True)
        self.assertEqual(pose['status'], 'partial')

    def test_crash_without_result_is_a_failure(self):
        pose, pm = self.run_take('T0003_CRASH')
        self.assertEqual(pose['status'], 'failed')
        self.assertIn('exit 3', pose['error'])
        self.assertIn('something broke', pose['error'])

    def test_worker_stopped_from_outside_runs_again(self):
        pose, pm = self.run_take('T0004_TERMONCE')
        self.assertEqual(pose['status'], 'partial')                       # never recorded as failed
        self.assertEqual(pm.jobs['T0004_TERMONCE'].interrupted, 1)

    def test_worker_stopped_twice_is_a_failure(self):
        pose, pm = self.run_take('T0005_TERM')
        self.assertEqual(pose['status'], 'failed')
        self.assertIn('exit -15', pose['error'])

    def test_missing_environment(self):
        r = WorkerRunner('/nonexistent/python', self.script)
        self.assertIn('setup.sh', r.error)

    def test_model_comes_from_the_settings_unless_overridden(self):
        (self.script.parent / 'models' / 'pose_landmarker_heavy.task').unlink()
        self.assertIn('pose_landmarker_heavy.task', WorkerRunner(sys.executable, self.script).error)   # default heavy
        self.assertIsNone(WorkerRunner(sys.executable, self.script, model='full').error)


if __name__ == '__main__':
    unittest.main()
