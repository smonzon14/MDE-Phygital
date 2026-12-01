#!/usr/bin/env python3
"""Clip transfer worker (Wi-Fi or USB) for MDE Capture. Runs in .venv-ios (pymobiledevice3); the recorder never
imports pymobiledevice3, it talks to this process (transfers.py WorkerBackend). If anything in here crashes or
hangs, only this process is affected: the recorder restarts it, and recording never depends on it.

How it reaches a phone (verified on iPhones with Blackmagic Camera 3.5):
  1. The phone was plugged into this Mac once, trusted, and Finder's "Show this iPhone when on Wi-Fi" is on.
  2. macOS's usbmuxd hands this (normal user) process the pair record for the phone's UDID, even unplugged.
  3. Lockdown over TCP (port 62078) to the phone's IP with that record (no Bonjour needed).
  4. house_arrest into Blackmagic Camera's Documents; clips are in /Documents/Media (Proxy/ holds proxies).
With link "usb" (the phone is plugged into this Mac) step 3 goes through usbmuxd over the cable instead: same
pairing, same files, without the Wi-Fi bottleneck.
The pair record stays in this process's memory: never logged, written or sent to the recorder.

Protocol: one JSON object per line.
  request   {"id": 7, "op": "...", ...}
  progress  {"id": 7, "progress": <bytes in .part>, "total": <bytes>}
  reply     {"id": 7, "ok": true, ...}  or  {"id": 7, "ok": false, "kind": K, "error": "..."}
            K: unreachable (Wi-Fi, asleep, timeout), not_paired, not_found, cancelled, changed, error
Ops: hello; usb_devices (with names, slower); usb_udids (just the UDIDs plugged in); probe {ip, udid};
     list_clips {ip, udid, dir, link}; pull {ip, udid, src, dst, offset, size, link}; cancel {target}; quit.
     link is "wifi" (default: lockdown over TCP to ip) or "usb" (ip unused). Requests run concurrently (one task
     each), so two phones copy in parallel; one session per phone at a time.

--fake DIR serves DIR/<udid>/ as phones (DIR/<udid>/ip holds the IP, DIR/<udid>/Media/ the clips, an
'offline' file makes it unreachable, DIR/usb.json lists "plugged-in" phones [{"udid": ..}] for link "usb");
for tests, no pymobiledevice3.
"""
import argparse
import asyncio
from datetime import datetime
import inspect
import json
import os
import sys
import threading
import time

BUNDLE = 'com.blackmagic-design.DaVinciCamera'
CHUNK = 4 * 1024 * 1024          # AFC's maximum read size
CONNECT_TIMEOUT_S = 12.0
READ_TIMEOUT_S = 30.0
VIDEO_EXT = ('.mov', '.mp4', '.m4v')


class WorkerError(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def classify(exc):
    """WorkerError kind for any exception (pymobiledevice3's classes are matched by name)."""
    if isinstance(exc, WorkerError):
        return exc.kind
    if isinstance(exc, asyncio.CancelledError):
        return 'cancelled'
    name, text = type(exc).__name__, str(exc).lower()
    if 'pair' in name.lower() or name in ('InvalidHostIDError', 'PasswordRequiredError') or 'not paired' in text:
        return 'not_paired'
    if name in ('AfcFileNotFoundError', 'FileNotFoundError'):
        return 'not_found'
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError, EOFError,
                        asyncio.IncompleteReadError)) or name in (
            'ConnectionFailedError', 'ConnectionTerminatedError', 'DeviceNotFoundError', 'NoDeviceConnectedError',
            'MuxException', 'ConnectionFailedToUsbmuxdError', 'StreamClosedError', 'BadDevError'):
        return 'unreachable'
    return 'error'


async def _maybe(x):
    return await x if inspect.isawaitable(x) else x


def same_udid(a, b):
    """usbmuxd may report a UDID without its dash."""
    return bool(a and b) and a.replace('-', '').upper() == b.replace('-', '').upper()


def _ts(v):
    """datetime / ns / s -> unix seconds (float), or None."""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.timestamp()
    v = float(v)
    return v / 1e9 if v > 1e12 else v


# ---- real phones (pymobiledevice3) ---------------------------------------------------------

class RealAfc:
    def __init__(self, svc):
        self.svc = svc

    async def listdir(self, path):
        return list(await _maybe(self.svc.listdir(path)))

    async def stat(self, path):
        st = await _maybe(self.svc.stat(path))
        return {'size': int(st.get('st_size', 0)), 'mtime': _ts(st.get('st_mtime')),
                'birth': _ts(st.get('st_birthtime')), 'dir': st.get('st_ifmt') == 'S_IFDIR'}

    async def open(self, path):
        return await _maybe(self.svc.fopen(path))

    async def seek(self, handle, offset):
        await _maybe(self.svc.fseek(handle, offset, 0))

    async def read(self, handle, n):
        return await _maybe(self.svc.fread(handle, n))

    async def close(self, handle):
        await _maybe(self.svc.fclose(handle))


class RealPhones:
    def __init__(self):
        import pymobiledevice3  # noqa: F401  (fail early, with a clear message)
        try:
            from importlib.metadata import version
            self.version = version('pymobiledevice3')
        except Exception:
            self.version = '?'

    async def _usb_lockdown(self, udid):
        from pymobiledevice3 import usbmux
        from pymobiledevice3.lockdown import create_using_usbmux
        dev = next((d for d in await usbmux.list_devices() if d.is_usb and same_udid(d.serial, udid)), None)
        if dev is None:
            raise WorkerError('unreachable', 'the phone is not plugged in over USB')
        try:
            ld = await asyncio.wait_for(_maybe(create_using_usbmux(serial=dev.serial, connection_type='USB',
                                                                   autopair=False)), CONNECT_TIMEOUT_S)
        except Exception as e:
            if classify(e) == 'not_paired':
                raise WorkerError('not_paired', 'this Mac is not trusted by the phone (unlock it and tap Trust)') from None
            raise
        if not ld.paired:
            await _maybe(ld.close())
            raise WorkerError('not_paired', 'this Mac is not trusted by the phone (unlock it and tap Trust)')
        return ld

    async def _lockdown(self, ip, udid, link='wifi'):
        if link == 'usb':
            return await self._usb_lockdown(udid)
        from pymobiledevice3.lockdown import create_using_tcp
        from pymobiledevice3.pair_records import get_usbmux_pairing_record
        try:
            record = await asyncio.wait_for(get_usbmux_pairing_record(identifier=udid), CONNECT_TIMEOUT_S)
        except Exception as e:
            if classify(e) == 'unreachable' and 'usbmux' in type(e).__name__.lower():
                raise WorkerError('error', f'usbmuxd not reachable: {type(e).__name__}')
            raise WorkerError('not_paired', 'macOS has no pairing record for this phone '
                                            '(plug it in once and tap Trust)') from None
        if not record:
            raise WorkerError('not_paired', 'macOS has no pairing record for this phone (plug it in once and tap Trust)')
        try:
            ld = await asyncio.wait_for(create_using_tcp(hostname=ip, identifier=udid, pair_record=record,
                                                         autopair=False), CONNECT_TIMEOUT_S)
        finally:
            record = None
        if not ld.paired:
            await _maybe(ld.close())
            raise WorkerError('not_paired', f'the phone at {ip} does not accept this pairing')
        return ld

    async def probe(self, ip, udid):
        ld = await self._lockdown(ip, udid)
        try:
            info = dict(ld.short_info or {})
            return {'paired': True, 'name': info.get('DeviceName'), 'product_type': info.get('ProductType'),
                    'ios': info.get('ProductVersion')}
        finally:
            await _maybe(ld.close())

    def session(self, ip, udid, link='wifi'):
        phones = self

        class Session:
            async def __aenter__(self):
                from pymobiledevice3.services.house_arrest import HouseArrestService
                self.ld = await phones._lockdown(ip, udid, link)
                try:
                    self.svc = await asyncio.wait_for(HouseArrestService.create(self.ld, BUNDLE, documents_only=True),
                                                      CONNECT_TIMEOUT_S)
                    await _maybe(self.svc.__aenter__())
                except Exception:
                    await _maybe(self.ld.close())
                    raise
                return RealAfc(self.svc)

            async def __aexit__(self, *exc):
                try:
                    await _maybe(self.svc.__aexit__(*exc))
                finally:
                    await _maybe(self.ld.close())
        return Session()

    async def usb_devices(self):
        from pymobiledevice3 import usbmux
        from pymobiledevice3.lockdown import create_using_usbmux
        out = []
        for d in await usbmux.list_devices():
            if not getattr(d, 'is_usb', False):
                continue
            item = {'udid': d.serial}
            try:
                ld = await asyncio.wait_for(_maybe(create_using_usbmux(serial=d.serial, autopair=False)), 8)
                try:
                    info = dict(ld.short_info or {})
                    item.update(name=info.get('DeviceName'), product_type=info.get('ProductType'),
                                ios=info.get('ProductVersion'))
                    try:
                        item['wifi_mac'] = await _maybe(ld.get_value(key='WiFiAddress'))
                    except Exception:
                        pass
                finally:
                    await _maybe(ld.close())
            except Exception as e:
                item['error'] = f'{type(e).__name__}'
            out.append(item)
        return out

    async def usb_udids(self):
        from pymobiledevice3 import usbmux
        return [d.serial for d in await usbmux.list_devices() if d.is_usb]


# ---- fake phones (tests) -------------------------------------------------------------------

class FakeAfc:
    def __init__(self, root, rate, gone):
        self.root, self.rate, self.gone = root, rate, gone       # gone(): the link dropped

    def _p(self, path):
        rel = path.removeprefix('/Documents').lstrip('/')
        p = os.path.normpath(os.path.join(self.root, rel))
        if not p.startswith(self.root):
            raise WorkerError('error', 'bad path')
        return p

    async def listdir(self, path):
        return sorted(os.listdir(self._p(path)))

    async def stat(self, path):
        p = self._p(path)
        if not os.path.exists(p):
            raise FileNotFoundError(path)
        st = os.stat(p)
        return {'size': st.st_size, 'mtime': st.st_mtime, 'birth': getattr(st, 'st_birthtime', None),
                'dir': os.path.isdir(p)}

    async def open(self, path):
        return open(self._p(path), 'rb')

    async def seek(self, handle, offset):
        handle.seek(offset)

    async def read(self, handle, n):
        data = handle.read(n)
        if self.rate:
            await asyncio.sleep(len(data) / self.rate)
        if self.gone():
            raise ConnectionResetError('fake phone went away')
        return data

    async def close(self, handle):
        handle.close()


class FakePhones:
    version = 'fake'

    def __init__(self, root, rate=0.0):
        self.root, self.rate = os.path.abspath(root), rate

    def _phone(self, ip, udid):
        d = os.path.join(self.root, udid)
        if not os.path.isdir(d):
            raise WorkerError('not_paired', 'macOS has no pairing record for this phone (plug it in once and tap Trust)')
        try:
            phone_ip = open(os.path.join(d, 'ip')).read().strip()
        except OSError:
            phone_ip = None
        if phone_ip != ip:
            if any(open(os.path.join(self.root, u, 'ip')).read().strip() == ip
                   for u in os.listdir(self.root) if os.path.isfile(os.path.join(self.root, u, 'ip'))):
                raise WorkerError('not_paired', f'the phone at {ip} does not accept this pairing')
            raise ConnectionRefusedError(f'nothing at {ip}')
        if os.path.exists(os.path.join(d, 'offline')):
            raise TimeoutError(f'{ip} timed out')
        return d

    async def probe(self, ip, udid):
        self._phone(ip, udid)
        return {'paired': True, 'name': f'Fake {udid[-4:]}', 'product_type': 'iPhone0,0', 'ios': '0.0'}

    def _usb_phone(self, udid):
        if not any(same_udid(u, udid) for u in self._usb()):
            raise WorkerError('unreachable', 'the phone is not plugged in over USB')
        d = os.path.join(self.root, udid)
        if not os.path.isdir(d):
            raise WorkerError('not_paired', 'this Mac is not trusted by the phone (unlock it and tap Trust)')
        return d

    def _usb(self):
        try:
            with open(os.path.join(self.root, 'usb.json')) as f:
                return [d['udid'] for d in json.load(f)]
        except OSError:
            return []

    def session(self, ip, udid, link='wifi'):
        phones = self

        class Session:
            async def __aenter__(self):
                d = phones._usb_phone(udid) if link == 'usb' else phones._phone(ip, udid)
                if link == 'usb':
                    gone = lambda: not any(same_udid(u, udid) for u in phones._usb())      # unplugged
                else:
                    gone = lambda: os.path.exists(os.path.join(d, 'offline'))              # off Wi-Fi
                return FakeAfc(os.path.join(d, 'Documents'), phones.rate, gone)

            async def __aexit__(self, *exc):
                return False
        return Session()

    async def usb_devices(self):
        try:
            with open(os.path.join(self.root, 'usb.json')) as f:
                return json.load(f)
        except OSError:
            return []

    async def usb_udids(self):
        return self._usb()


# ---- the worker ----------------------------------------------------------------------------

class Worker:
    def __init__(self, phones):
        self.phones = phones
        self.tasks = {}
        self._out = threading.Lock()
        self._locks = {}

    def phone_lock(self, udid):
        """One lockdown / house_arrest session per phone at a time (over Wi-Fi and USB together): overlapping
        sessions to one phone lose lockdown heartbeats (ConnectionTerminatedError) and time out."""
        return self._locks.setdefault(udid.replace('-', '').upper(), asyncio.Lock())

    def send(self, obj):
        line = json.dumps(obj, separators=(',', ':'))
        with self._out:
            sys.stdout.write(line + '\n')
            sys.stdout.flush()

    async def handle(self, req):
        rid, op = req.get('id'), req.get('op')
        try:
            result = await getattr(self, 'op_' + str(op))(req)
            self.send({'id': rid, 'ok': True, **(result or {})})
        except Exception as e:
            kind = classify(e)
            msg = str(e) or type(e).__name__
            self.send({'id': rid, 'ok': False, 'kind': kind, 'error': f'{type(e).__name__}: {msg}'[:300]})
        except asyncio.CancelledError:
            self.send({'id': rid, 'ok': False, 'kind': 'cancelled', 'error': 'cancelled'})
        finally:
            self.tasks.pop(rid, None)

    async def op_hello(self, req):
        return {'version': self.phones.version, 'pid': os.getpid()}

    async def op_usb_devices(self, req):
        return {'devices': await self.phones.usb_devices()}

    async def op_usb_udids(self, req):
        return {'udids': list(await self.phones.usb_udids())}

    async def op_probe(self, req):
        try:
            async with self.phone_lock(req['udid']):
                return await self.phones.probe(req['ip'], req['udid'])
        except WorkerError as e:
            if e.kind == 'not_paired':
                return {'paired': False, 'reason': str(e)}
            raise

    async def op_list_clips(self, req):
        folder = req.get('dir') or '/Documents/Media'
        async with self.phone_lock(req['udid']), \
                self.phones.session(req.get('ip'), req['udid'], req.get('link') or 'wifi') as afc:
            names = [n for n in await afc.listdir(folder)
                     if not n.startswith('.') and n.lower().endswith(VIDEO_EXT)]
            gate = asyncio.Semaphore(8)          # AFC calls on one connection may overlap; Wi-Fi RTT dominates

            async def one(name):
                async with gate:
                    st = await asyncio.wait_for(afc.stat(f'{folder}/{name}'), READ_TIMEOUT_S)
                return None if st['dir'] else {'name': name, 'size': st['size'], 'mtime': st['mtime'],
                                               'birth': st['birth']}
            return {'clips': [c for c in await asyncio.gather(*(one(n) for n in names)) if c]}

    async def op_pull(self, req):
        """Copy src into dst starting at `offset` (dst must hold exactly `offset` bytes already)."""
        rid, src, dst = req.get('id'), req['src'], req['dst']
        offset, size = int(req.get('offset') or 0), int(req['size'])
        t0 = time.monotonic()
        async with self.phone_lock(req['udid']), \
                self.phones.session(req.get('ip'), req['udid'], req.get('link') or 'wifi') as afc:
            st = await afc.stat(src)
            if st['size'] != size:
                raise WorkerError('changed', f'{src} is {st["size"]} bytes on the phone, expected {size}')
            mode = 'r+b' if offset else 'wb'
            with open(dst, mode) as f:
                f.truncate(offset)
                f.seek(offset)
                handle = await afc.open(src)
                try:
                    if offset:
                        await afc.seek(handle, offset)
                    done, last = offset, 0.0
                    while done < size:
                        chunk = await asyncio.wait_for(afc.read(handle, min(CHUNK, size - done)), READ_TIMEOUT_S)
                        if not chunk:
                            raise WorkerError('unreachable', 'the phone stopped sending data')
                        f.write(chunk)
                        done += len(chunk)
                        if time.monotonic() - last > 0.25:
                            last = time.monotonic()
                            f.flush()
                            self.send({'id': rid, 'progress': done, 'total': size})
                    f.flush()
                    os.fsync(f.fileno())
                finally:
                    try:
                        await asyncio.wait_for(afc.close(handle), 5)
                    except Exception:
                        pass
        self.send({'id': rid, 'progress': size, 'total': size})
        return {'bytes': size - offset, 'seconds': round(time.monotonic() - t0, 3), 'link': req.get('link') or 'wifi'}

    async def op_cancel(self, req):
        task = self.tasks.get(req.get('target'))
        if task is not None:
            task.cancel()
        return {'cancelled': task is not None}

    async def run(self):
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()

        def reader():
            for line in sys.stdin:
                loop.call_soon_threadsafe(queue.put_nowait, line)
            loop.call_soon_threadsafe(queue.put_nowait, None)
        threading.Thread(target=reader, name='stdin', daemon=True).start()
        while True:
            line = await queue.get()
            if line is None:
                break
            try:
                req = json.loads(line)
            except ValueError:
                continue
            if req.get('op') == 'quit':
                break
            rid = req.get('id')
            self.tasks[rid] = asyncio.ensure_future(self.handle(req))
        for t in list(self.tasks.values()):
            t.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--fake', metavar='DIR', help='serve DIR/<udid>/ as phones (tests)')
    ap.add_argument('--fake-rate', type=float, default=0.0, help='bytes/s for --fake reads (0: unlimited)')
    args = ap.parse_args()
    import logging
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format='%(name)s: %(message)s')
    try:
        phones = FakePhones(args.fake, args.fake_rate) if args.fake else RealPhones()
    except ImportError as e:
        print(json.dumps({'id': None, 'ok': False, 'kind': 'error',
                          'error': f'pymobiledevice3 is not installed in this Python ({e}); run setup.sh'}), flush=True)
        return 2
    asyncio.run(Worker(phones).run())
    return 0


if __name__ == '__main__':
    sys.exit(main())
