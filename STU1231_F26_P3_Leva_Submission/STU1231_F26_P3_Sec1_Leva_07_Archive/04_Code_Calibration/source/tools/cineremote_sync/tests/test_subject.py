"""Who is on the mat: take.json "subject", set at Record all or afterwards from Recent takes."""
from http.server import ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

import session_server
from session_server import Capture, Orchestrator, clean_subject, list_takes, make_handler

session_server.VERBOSE = False
session_server.MAT_TIME_IN_BACKGROUND = False   # sample times at stop, before the test removes the folder


def frame():
    return {'rows': 2, 'cols': 2, 'values': [0, 10, 20, 30], 'saturation_mv': 3191, 'units': 'mV', 'tag': 'S',
            'board': (1, 1, 1)}


class Subject(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cap = Capture(Path(self.tmp.name), demo=True)
        self.cap.accept_frame(frame())

    def tearDown(self):
        if self.cap.active:
            self.cap.stop('teardown')
        self.tmp.cleanup()

    def manifest(self, folder):
        return json.loads((Path(folder) / 'take.json').read_text())

    def test_cleaning(self):
        self.assertEqual(clean_subject('  Ana \t María\n'), 'Ana María')
        self.assertIsNone(clean_subject('   '))
        self.assertIsNone(clean_subject(None))
        self.assertEqual(len(clean_subject('x' * 200)), 60)

    def test_set_at_start_and_changed_while_recording(self):
        self.assertTrue(self.cap.start('unittest', subject='Ana')[0])
        folder = self.cap.folder
        self.assertEqual(self.manifest(folder)['subject'], 'Ana')
        self.cap.set_subject(folder, 'Ben')                  # while recording: survives the rewrite at stop
        self.cap.accept_frame(frame())
        self.cap.stop('unittest')
        self.assertEqual(self.manifest(folder)['subject'], 'Ben')
        self.assertEqual(list_takes(self.cap.output)[0]['subject'], 'Ben')

    def test_http_sets_a_past_take_and_checks_the_id(self):
        self.assertTrue(self.cap.start('unittest')[0])
        take_id = self.cap.take_id
        self.cap.stop('unittest')
        self.assertIsNone(self.manifest(self.cap.folder)['subject'])
        orch = Orchestrator(self.cap, None)
        srv = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.cap, orch))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            def post(path, body):
                c = http.client.HTTPConnection('127.0.0.1', srv.server_address[1], timeout=5)
                c.request('POST', path, json.dumps(body), {'Content-Type': 'application/json'})
                r = c.getresponse()
                return r.status, json.loads(r.read())
            code, reply = post(f'/api/takes/{take_id}/subject', {'subject': ' Cleo '})
            self.assertEqual((code, reply['subject']), (200, 'Cleo'))
            self.assertEqual(self.manifest(self.cap.folder)['subject'], 'Cleo')
            self.assertEqual(post('/api/takes/T9999_nope/subject', {'subject': 'x'})[0], 404)
            self.assertEqual(post('/api/takes/..%2F..%2Fetc/subject', {'subject': 'x'})[0], 400)
            self.assertEqual(post(f'/api/takes/{take_id}/subject', {'subject': ''})[1]['subject'], None)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == '__main__':
    unittest.main()
