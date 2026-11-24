import json
import tempfile
import threading
import time
import unittest
from urllib.request import urlopen, Request
from http.server import ThreadingHTTPServer
from pathlib import Path
from session_server import Capture, make_handler

class TestReliability(unittest.TestCase):
    def _wait(self, cap, seconds=3):
        until=time.monotonic()+seconds
        while cap.latest is None and time.monotonic()<until:
            time.sleep(0.03)
        self.assertIsNotNone(cap.latest)

    def test_pressure_can_stop_if_serial_connection_fails(self):
        with tempfile.TemporaryDirectory() as td:
            cap=Capture(td,demo=True)
            cap.run_serial()
            try:
                self._wait(cap)
                ok,_=cap.start()
                self.assertTrue(ok)
                with cap.lock:
                    cap.serial_error='fake unplug'
                status=cap.status()
                self.assertTrue(status['active'])
                self.assertFalse(status['pressure_live'])
                ok,folder=cap.stop()
                self.assertTrue(ok)
                s=json.loads((Path(folder)/'session.json').read_text())
                self.assertIsNotNone(s['stop'])
            finally:
                cap._stop_thread.set()
                cap._thread.join(timeout=2)

    def test_http_start_mark_stop(self):
        with tempfile.TemporaryDirectory() as td:
            cap=Capture(td,demo=True)
            cap.run_serial()
            self._wait(cap)
            srv=ThreadingHTTPServer(('127.0.0.1',0),make_handler(cap))
            thread=threading.Thread(target=srv.serve_forever,daemon=True)
            thread.start()
            base=f'http://127.0.0.1:{srv.server_address[1]}'
            def call(name,body=None):
                data=json.dumps(body or {}).encode()
                req=Request(base+'/api/'+name,data=data,headers={'Content-Type':'application/json'},method='POST')
                with urlopen(req, timeout=3) as f:return json.load(f)
            try:
                with urlopen(base+'/api/latest') as r:
                    status=json.load(r)
                self.assertTrue(status['pressure_live'])
                self.assertEqual(status['matrix_shape'],[18,64])
                start=call('start',{'source':'test'})
                self.assertTrue(start['ok'])
                self.assertTrue(call('mark',{'label':'mat_press'})['ok'])
                end=call('stop',{'source':'test'})
                self.assertTrue(end['ok'])
                folder=Path(end['message'])
                self.assertTrue((folder/'session.json').exists())
                self.assertTrue((folder/'events.jsonl').exists())
                events=(folder/'events.jsonl').read_text()
                self.assertIn('mat_press',events)
            finally:
                srv.shutdown();srv.server_close();cap._stop_thread.set();cap._thread.join(timeout=2)

if __name__=='__main__':unittest.main()
