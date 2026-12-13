#!/usr/bin/env python3
"""Patch the *source checkout* of CineRemote to control the local pressure logger.

This does not modify CineRemote.app. Written against CineRemote 1.1.11 (upstream commit a7a9747,
which setup.sh checks out). Makes a backup and refuses unexpected versions.

    python patch_cineremote_onebutton.py --cineremote-root cineremote_onebutton_source
    python patch_cineremote_onebutton.py --cineremote-root cineremote_onebutton_source --ensure

--ensure (used by setup.sh and MDE Capture.app) succeeds if the checkout is already patched.
"""
import argparse
from pathlib import Path

HOOK_MARK = '# MDE one-button hook v2'
HOOK = '''\n\n# MDE one-button hook v2\ndef _pressure_onebutton(action):\n    """Run a localhost pressure recording action; return (success, message)."""\n    import json\n    from urllib.request import Request, urlopen\n    from urllib.error import HTTPError\n    url = "http://127.0.0.1:8765/api/" + action\n    data = json.dumps({"source": "CineRemote one-button"}).encode("utf-8")\n    req = Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")\n    try:\n        with urlopen(req, timeout=1.5) as res:\n            body = json.load(res)\n            return bool(body.get("ok")), str(body.get("message", ""))\n    except HTTPError as exc:\n        try:\n            body = json.loads(exc.read().decode("utf-8"))\n            return False, str(body.get("message", str(exc)))\n        except (ValueError, UnicodeError):\n            return False, str(exc)\n    except (OSError, TimeoutError, ValueError) as exc:\n        return False, str(exc)\n\n'''

# Guard: exactly matches the section of record_all() confirmed in CineRemote
# official upstream source at https://github.com/jimmyvegas29/cineremote
BEFORE = '''        for k, h in cams:\n            self.backend.call(k, "start_recording" if start else "stop_recording", source=source)\n'''
AFTER = '''        if start and len(cams) != 2:\n            QMessageBox.warning(self, APP_NAME,\n                "Exactly two ready iPhones are needed for this experiment.\\n"\n                "Check camera connections, stop any already recording phones, "\n                "and disable selective arming (use Record all).\\n"\n                f"Ready cameras: {len(cams)}")\n            return\n        if start and cams:\n            # Fail closed: if pressure is offline, do NOT start a camera-only take.\n            ok, message = _pressure_onebutton("start")\n            if not ok:\n                QMessageBox.warning(self, APP_NAME,\n                    "Pressure recorder did not start. Camera recording was NOT started.\\n\\n"\n                    + message + "\\n\\nCheck http://127.0.0.1:8765 and ESP32 connection.")\n                return\n            warning = message.split(" | WARNING: ", 1)[1] if " | WARNING: " in message else ""\n            self.status.showMessage("Recorder started; starting cameras"\n                                    + (" | WARNING: " + warning if warning else ""), 20000 if warning else 6000)\n        for k, h in cams:\n            self.backend.call(k, "start_recording" if start else "stop_recording", source=source)\n        if not start:\n            # Camera stop commands were sent first. Keep logging pressure an\n            # extra second to cover wireless command latency and save metadata.\n            from PySide6.QtCore import QTimer\n            def _finish_pressure():\n                ok, message = _pressure_onebutton("stop")\n                if ok:\n                    self.status.showMessage("Pressure session saved: " + message, 6000)\n                else:\n                    QMessageBox.warning(self, APP_NAME,\n                        "CineRemote sent Stop all to connected cameras, but pressure stop failed:\\n\\n"\n                        + message + "\\n\\nUse the dashboard's Stop pressure session button.")\n            QTimer.singleShot(1000, _finish_pressure)\n            def _verify_cameras_stopped():\n                still = [h.name for h in self.backend.cams.values()\n                         if h.session and M.recording(h)]\n                if still:\n                    QMessageBox.warning(self, APP_NAME,\n                        "Stop all was sent, but these phones still report recording:\\n"\n                        + ", ".join(still) + "\\n\\nStop them directly on the iPhones.")\n            QTimer.singleShot(2500, _verify_cameras_stopped)\n'''

def patched(text):
    if '_pressure_onebutton(' in text:
        raise ValueError('This checkout is already patched; no changes made')
    if text.count('class TopBar(QWidget):') != 1:
        raise ValueError('Unexpected CineRemote gui.py: TopBar marker not found once')
    if text.count(BEFORE) != 1:
        raise ValueError('Unexpected CineRemote record_all() source; refusing to patch')
    result = text.replace('class TopBar(QWidget):', HOOK + 'class TopBar(QWidget):', 1)
    result = result.replace(BEFORE, AFTER, 1)
    compile(result, 'gui.py', 'exec')
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cineremote-root', type=Path, required=True,
                    help='Local cloned source folder, NOT the packaged CineRemote.app')
    ap.add_argument('--ensure', action='store_true',
                    help='Exit successfully if the checkout is already patched')
    args = ap.parse_args()
    target = args.cineremote_root.expanduser() / 'cineremote' / 'gui.py'
    if not target.is_file():
        ap.error('Missing CineRemote source: ' + str(target))
    current = target.read_text(encoding='utf-8')
    backup = target.with_name('gui.py.before_onebutton')
    if args.ensure and HOOK_MARK in current:
        print('OK: one-button patch already present:', target)
        return
    if args.ensure and '_pressure_onebutton(' in current:
        # An older version of the hook: start again from the unpatched original.
        if not backup.exists():
            ap.error('Older one-button hook found and no backup to restore; '
                     'run "git checkout cineremote/gui.py" in the CineRemote folder, then retry')
        current = backup.read_text(encoding='utf-8')
        print('Updating an older one-button hook')
    try:
        modified = patched(current)
    except ValueError as error:
        ap.error(str(error))
    if backup.exists() and not args.ensure:
        ap.error('Backup already exists (not overwriting): ' + str(backup))
    if not backup.exists():
        backup.write_text(current, encoding='utf-8')
    target.write_text(modified, encoding='utf-8')
    print('SUCCESS: CineRemote source patched:', target)
    print('Original saved at:', backup)
    print('Your previously downloaded CineRemote.app is NOT changed.')
    print('Launch the patched CineRemote source, with the pressure server already running.')

if __name__ == '__main__':
    main()
