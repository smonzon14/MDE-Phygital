#!/usr/bin/env python3
"""Mac-side 18x64 pressure recorder and localhost session-control bridge.

Reads EXISTING M,<rows>,<cols>,<sat_mV>,<values...> firmware lines over USB.
CineRemote remains the ONLY controller of both Blackmagic iPhones.

Only listens on localhost by default; no remote camera password is needed.
"""
import argparse
import csv
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from pathlib import Path
import threading
import time
from urllib.parse import urlparse


def parse_frame(line):
    """Existing firmware protocol, 18x64 M lines or 3x5 legacy F lines."""
    fields = line.strip().split(',')
    if not fields or fields[0] not in ('M', 'F') or len(fields) < 5:
        return None
    try:
        rows, cols = int(fields[1]), int(fields[2])
        if not (1 <= rows <= 128 and 1 <= cols <= 128):
            return None
        first = 4 if fields[0] == 'M' else 3
        if len(fields) != first + rows * cols:
            return None
        nums = [int(x) for x in fields[first:]]
        if any(v < 0 for v in nums):
            return None
        return {
            'rows': rows, 'cols': cols, 'values': nums,
            'saturation_mv': int(fields[3]) if fields[0] == 'M' else None,
            'units': 'mV' if fields[0] == 'M' else 'raw_adc',
            'tag': fields[0],
        }
    except ValueError:
        return None


def now():
    return {'host_unix_ns': time.time_ns(), 'host_monotonic_ns': time.monotonic_ns()}


class Capture:
    def __init__(self, output, port=None, baud=115200, demo=False):
        self.output = Path(output).expanduser().resolve()
        self.port, self.baud, self.demo = port, baud, demo
        self.lock = threading.RLock()
        self.active = False
        self.folder = None
        self.nframes = 0
        self.latest = None
        self.serial_error = None
        self._stop_thread = threading.Event()
        self._files = {}
        self._session = None
        self._thread = None
        self.last_serial_line_ns = None
        self.connected_port = None
        self.last_circuit = None
        self.last_info = None
        self.last_temp_c = None
        self.last_humidity_pct = None

    def run_serial(self):
        self._thread = threading.Thread(target=self._serial_worker, daemon=True)
        self._thread.start()

    def _auto_port(self):
        """Find the most likely ESP32-S3 native USB serial port on macOS."""
        import serial.tools.list_ports
        ports = list(serial.tools.list_ports.comports())
        usb = [p for p in ports if 'usbmodem' in (p.device or '').lower()]
        if not usb:
            raise OSError('No /dev/cu.usbmodem* device detected; reconnect ESP32-S3 USB')

        # Prefer ports that identify as Espressif / ESP32 / USB JTAG-Serial.
        def score(p):
            text = ' '.join(str(x or '') for x in
                            (p.manufacturer, p.product, p.description, p.interface, p.hwid)).lower()
            points = 0
            for token, weight in (('espressif', 20), ('esp32', 20),
                                  ('jtag', 8), ('serial', 3), ('usb', 1)):
                if token in text:
                    points += weight
            return points

        ranked = sorted(usb, key=lambda p: (score(p), p.device), reverse=True)
        if len(ranked) == 1 or score(ranked[0]) > score(ranked[1]):
            return ranked[0].device

        # If macOS exposes several generic usbmodem devices, use the first but
        # include all candidates in the log through connected_port/status.
        # This keeps the launcher usable without a Terminal while remaining
        # easy to diagnose from the dashboard.
        return sorted(p.device for p in usb)[0]

    def _serial_worker(self):
        i = 0
        while not self._stop_thread.is_set():
            reader = None
            try:
                if not self.demo:
                    import serial
                    # In normal launcher use we pass the exact working /dev/cu.usbmodem* path.
                    # If macOS renumbers that port after an ESP32 reset/replug, fall back to
                    # auto-discovery on the next retry rather than remaining stuck on a stale path.
                    if self.port == 'auto':
                        path = self._auto_port()
                    elif self.port and 'usbmodem' in self.port and not Path(self.port).exists():
                        path = self._auto_port()
                    else:
                        path = self.port
                    reader = serial.Serial(path, self.baud, timeout=0.25)
                    with self.lock:
                        self.connected_port = path
                        self.serial_error = None
                while not self._stop_thread.is_set():
                    if self.demo:
                        # Software validation only; NOT genuine bed pressure.
                        self._stop_thread.wait(0.07)
                        if self._stop_thread.is_set():
                            break
                        values = [0] * (18 * 64)
                        k = (i // 20) % 64
                        for row in range(6, 12):
                            values[row * 64 + k] = 800
                        frame = {'rows': 18, 'cols': 64, 'saturation_mv': 3200,
                                 'values': values, 'units': 'mV', 'tag': 'M'}
                        i += 1
                    else:
                        raw = reader.readline()
                        if not raw:
                            continue
                        line = raw.decode('ascii', errors='replace').strip()
                        if line.startswith('C,'):
                            self.last_circuit = line
                        elif line.startswith('I,'):
                            self.last_info = line
                        elif line.startswith('T,'):
                            try: self.last_temp_c = float(line[2:])
                            except ValueError: pass
                        elif line.startswith('H,'):
                            try: self.last_humidity_pct = float(line[2:])
                            except ValueError: pass
                        frame = parse_frame(line)
                        if frame is None:
                            continue
                    stamp = now()  # HOST RECEIPT, not ESP32 ADC sampling time.
                    with self.lock:
                        self.serial_error = None
                        self.last_serial_line_ns = stamp['host_unix_ns']
                        self.latest = frame
                        if not self.active:
                            continue
                        index = self.nframes
                        self.nframes += 1
                        item = {'frame_index': index, **stamp, **frame}
                        self._files['frames'].write(json.dumps(item, separators=(',', ':')) + '\n')
                        w = self._files['summary']
                        peak = max(frame['values']) if frame['values'] else 0
                        w.writerow([index, stamp['host_unix_ns'], stamp['host_monotonic_ns'],
                                    frame['rows'], frame['cols'], frame['units'],
                                    sum(frame['values']), sum(v > 50 for v in frame['values']), peak])
                        if index % 10 == 0:
                            self._files['frames'].flush()
                            self._files['summary_file'].flush()
            except Exception as e:
                with self.lock:
                    self.serial_error = repr(e)
                    self.connected_port = None
                    if self.active:
                        self._write_event('serial_disconnected', str(e)[:180])
            finally:
                if reader is not None:
                    reader.close()
            if not self._stop_thread.is_set():
                self._stop_thread.wait(0.8)  # Retry even if the macOS port name changes.

    def _write_event(self, kind, detail=''):
        record = {'event': kind, 'detail': detail, **now()}
        if 'events' in self._files:
            self._files['events'].write(json.dumps(record) + '\n')
            self._files['events'].flush()
        return record

    def _write_metadata(self):
        if self.folder is not None and self._session is not None:
            (self.folder / 'session.json').write_text(json.dumps(self._session, indent=2) + '\n')

    def _next_take_id(self):
        """Generate a stable experiment ID such as T0001_20261124_131113."""
        self.output.mkdir(parents=True, exist_ok=True)
        highest = 0
        for child in self.output.iterdir():
            if not child.is_dir():
                continue
            match = re.match(r'^T(\d{4})_', child.name)
            if match:
                highest = max(highest, int(match.group(1)))
        stamp = datetime.now().astimezone().strftime('%Y%m%d_%H%M%S')
        return f'T{highest + 1:04d}_{stamp}'

    def start(self, source='manual', take_id=None):
        with self.lock:
            if self.serial_error:
                return False, f'Pressure serial error: {self.serial_error}'
            if self.last_serial_line_ns is None or time.time_ns() - self.last_serial_line_ns > 3_000_000_000:
                return False, 'No recent pressure frames (last frame older than 3 seconds)'
            if self.active:
                return False, 'Already recording; no second session started'
            if self.latest is None:
                return False, 'No pressure frames received yet; check USB and firmware'
            if take_id:
                take_id = str(take_id).strip()[:80]
                if not re.fullmatch(r'[A-Za-z0-9_.-]+', take_id):
                    return False, 'Invalid take_id: use letters, numbers, underscore, dash or period only'
            else:
                take_id = self._next_take_id()
            folder = self.output / take_id
            if folder.exists():
                return False, f'Take folder already exists: {folder}'
            folder.mkdir(parents=True, exist_ok=False)
            self.folder = folder
            frames_f = (folder / 'pressure_frames.jsonl').open('w', buffering=1024 * 1024)
            summary_f = (folder / 'pressure_summary.csv').open('w', newline='', buffering=1)
            summary_w = csv.writer(summary_f)
            summary_w.writerow(['pressure_frame_index','host_unix_ns','host_monotonic_ns',
                                'rows','cols','units','sum_values','cells_gt_50','peak_value'])
            events_f = (folder / 'events.jsonl').open('w', buffering=1)
            self._files = {'frames': frames_f, 'summary_file': summary_f,
                           'summary': summary_w, 'events': events_f}
            self.nframes = 0
            self._session = {
                'session_id': folder.name, 'take_id': take_id, 'pressure_protocol': 'M,<rows>,<cols>,<sat_mv>,<row-major mV values>',
                'serial_port': self.port or 'demo', 'baud': self.baud, 'record_source': source,
                'timing_warning': 'host timestamps mark USB reception; not exact ADC sample time',
                'camera_note': 'Copy both original iPhone clips into this take folder after recording.',
                'camera_pairing': {
                    'camera_A_original': None, 'camera_B_original': None,
                    'camera_A_paired_name': f'{take_id}_camA.mov',
                    'camera_B_paired_name': f'{take_id}_camB.mov'
                },
                'start': now(), 'stop': None, 'pressure_frames': None,
            }
            (folder / 'TAKE_ID.txt').write_text(take_id + '\n')
            self.active = True
            self._write_event('start', source)
            self._write_metadata()
            return True, str(folder)

    def stop(self, source='manual'):
        with self.lock:
            if not self.active:
                return False, 'No active session'
            self._write_event('stop', source)
            self.active = False
            self._session['stop'] = now()
            self._session['pressure_frames'] = self.nframes
            self._write_metadata()
            folder = self.folder
            for key in ('frames','summary_file','events'):
                self._files[key].flush()
                self._files[key].close()
            self._files = {}
            return True, str(folder)

    def mark(self, label='tap'):
        with self.lock:
            if not self.active:
                return False, 'Start recording first'
            return True, self._write_event('marker', label)

    def status(self, include_frame=False):
        with self.lock:
            age_ms = (time.time_ns() - self.last_serial_line_ns) / 1e6 if self.last_serial_line_ns else None
            live = age_ms is not None and age_ms < 3000 and self.serial_error is None
            obj = {'active': self.active, 'frame_count': self.nframes,
                   'pressure_live': live, 'last_pressure_age_ms': age_ms,
                   'connected_port': self.connected_port,
                   'serial_error': self.serial_error, 'serial_port': self.port or 'demo',
                   'received_pressure': self.latest is not None,
                   'latest_received_ns': self.last_serial_line_ns,
                   'session_folder': str(self.folder) if self.folder else None,
                   'take_id': self._session.get('take_id') if self._session else None,
                   'matrix_shape': [self.latest['rows'], self.latest['cols']] if self.latest else None,
                   'last_info': self.last_info, 'last_circuit': self.last_circuit,
                   'last_temp_c':self.last_temp_c, 'last_humidity_pct':self.last_humidity_pct}
            if include_frame:
                obj['latest_frame'] = self.latest
            return obj


PAGE = r'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Pressure + CineRemote session</title>
<style>body{max-width:1000px;margin:32px auto;padding:0 22px;background:#111823;color:#e9f1f5;font:15px system-ui}header{display:flex;justify-content:space-between;flex-wrap:wrap}button{border:0;border-radius:8px;padding:10px 16px;background:#6ca9a3;color:#071b20;font-size:15px;cursor:pointer}button.red{background:#e19b97}button:disabled{opacity:.4}#heat{width:100%;border:1px solid #4b6070;background:#091017;image-rendering:pixelated}pre{white-space:pre-wrap;background:#1a2532;padding:14px;border-radius:8px;font-size:12px}p{line-height:1.5;color:#bac8cf}strong{color:#f3fafb}</style>
<header><div><h1>Pressure mat + CineRemote</h1><p>Mac logger for the existing ESP32-S3 / Blackmagic iPhone workflow</p></div><div><button id="start">Start pressure session</button> <button id="mark">Mark event</button> <button class="red" id="stop">Stop</button></div></header>
<p><strong>Camera recording:</strong> use <b>Record all</b> / <b>Stop all</b> in CineRemote. Or apply the optional source hook to make those buttons also start and stop pressure logging. Videos remain on iPhones until transferred.</p><canvas id="heat" width="640" height="180"></canvas><pre id="status">Connecting…</pre>
<p><strong>Sync event:</strong> physically tap/press the mat in sight of BOTH cameras near the beginning and end of the take. Later match the pressure spike to a camera frame in each original clip. A computer button alone is not a shared physical sync event.</p>
<script>async function post(route,body={}){const r=await fetch('/api/'+route,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const j=await r.json();if(!j.ok)alert(j.message||'Operation failed');refresh()}
start.onclick=()=>post('start',{source:'web'});stop.onclick=()=>post('stop',{source:'web'});mark.onclick=()=>post('mark',{label:prompt('Event label','mat_tap')||'mat_tap'});
async function refresh(){try{const j=await (await fetch('/api/latest')).json();status.textContent=JSON.stringify({...j,latest_frame:j.latest_frame?{rows:j.latest_frame.rows,cols:j.latest_frame.cols,units:j.latest_frame.units}:null},null,2);start.disabled=j.active;stop.disabled=!j.active;mark.disabled=!j.active;const f=j.latest_frame;if(f){const c=document.querySelector('#heat');c.width=f.cols;c.height=f.rows;const x=c.getContext('2d');const data=x.createImageData(f.cols,f.rows);const hi=Math.max(300,Math.min(f.saturation_mv||3000,3300));for(let i=0;i<f.values.length;i++){let v=Math.min(1,f.values[i]/hi);let k=4*i;data.data[k]=Math.round(20+220*v);data.data[k+1]=Math.round(35+175*v);data.data[k+2]=Math.round(52+110*v);data.data[k+3]=255;}x.putImageData(data,0,0)}}catch(e){status.textContent=String(e)}}setInterval(refresh,300);refresh()</script></html>'''


def make_handler(capture):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code, obj, content_type='application/json'):
            blob = (obj if isinstance(obj, str) else json.dumps(obj)).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', content_type + '; charset=utf-8')
            self.send_header('Content-Length', str(len(blob)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(blob)
        def do_GET(self):
            path = urlparse(self.path).path
            if path == '/':
                viewer = Path(__file__).with_name('original_viewer.html')
                if viewer.exists():
                    html = viewer.read_text(encoding='utf-8')
                    # Original viewer only uses Mac bridge when explicitly opened
                    # from the recorder. Works without modifying original GitHub copy.
                    if 'bridge=1' not in urlparse(self.path).query:
                        self.send_response(302)
                        self.send_header('Location', '/?bridge=1')
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                        return
                    return self._reply(200, html, 'text/html')
                return self._reply(200, PAGE, 'text/html')
            if path == '/simple': return self._reply(200,PAGE,'text/html')
            if path == '/api/status': return self._reply(200,capture.status())
            if path == '/api/latest': return self._reply(200,capture.status(include_frame=True))
            return self._reply(404,{'error':'not_found'})
        def do_POST(self):
            path = urlparse(self.path).path
            if path not in ['/api/start','/api/stop','/api/mark']:
                return self._reply(404,{'ok':False,'message':'unknown_route'})
            try:
                length = int(self.headers.get('Content-Length','0'))
                if length > 4096: return self._reply(413,{'ok':False,'message':'request too large'})
                body = json.loads(self.rfile.read(length) or b'{}')
                if not isinstance(body,dict): raise ValueError('Expected JSON object')
            except (ValueError,UnicodeDecodeError) as e:
                return self._reply(400,{'ok':False,'message':str(e)})
            if path == '/api/start': ok,msg = capture.start(str(body.get('source','api'))[:60], body.get('take_id'))
            elif path == '/api/stop': ok,msg = capture.stop(str(body.get('source','api'))[:60])
            else: ok,msg = capture.mark(str(body.get('label','mat_tap'))[:80])
            return self._reply(200 if ok else 409,{'ok':ok,'message':msg,'take_id':capture.status().get('take_id'),'status':capture.status()})
        def log_message(self,fmt,*args):
            # Keep repetitive browser polling from flooding the console.
            if not self.path.startswith('/api/latest'): super().log_message(fmt,*args)
    return Handler


def main():
    p=argparse.ArgumentParser(description='Record existing ESP32 matrix frames alongside CineRemote')
    p.add_argument('--serial',help='Use auto to find a single /dev/cu.usbmodem* ESP32, or specify an exact Mac device path')
    p.add_argument('--baud',type=int,default=115200)
    p.add_argument('--output',default='sessions')
    p.add_argument('--http-port',type=int,default=8765)
    p.add_argument('--demo',action='store_true',help='Only simulated matrix data')
    args=p.parse_args()
    if not args.serial and not args.demo:p.error('Specify --serial or --demo')
    cap=Capture(output=args.output,port=args.serial,baud=args.baud,demo=args.demo)
    cap.run_serial()
    server=ThreadingHTTPServer(('127.0.0.1',args.http_port),make_handler(cap))
    print(f'Open http://127.0.0.1:{args.http_port}  (original MDE pressure viewer + session controls)')
    print('Keep CineRemote running; it remains the camera controller.')
    try:server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:pass
    finally:
        server.server_close()
        cap.stop('server_exit')
        cap._stop_thread.set()
        if cap._thread:cap._thread.join(timeout=2)

if __name__=='__main__':main()
