#!/usr/bin/env python3
from pathlib import Path
import sys
root = Path(sys.argv[1])
target = root/'cineremote'/'gui.py'
if not target.is_file():
    print('ERROR: missing', target)
    sys.exit(2)
text = target.read_text(encoding='utf-8')
if '_pressure_onebutton(' in text:
    print('OK: one-button patch already present')
    sys.exit(0)
HOOK='''\n\ndef _pressure_onebutton(action):\n    """Run a localhost pressure recording action; return (success, message)."""\n    import json\n    from urllib.request import Request, urlopen\n    from urllib.error import HTTPError\n    url = "http://127.0.0.1:8765/api/" + action\n    data = json.dumps({"source": "CineRemote one-button"}).encode("utf-8")\n    req = Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")\n    try:\n        with urlopen(req, timeout=1.5) as res:\n            body = json.load(res)\n            return bool(body.get("ok")), str(body.get("message", ""))\n    except HTTPError as exc:\n        try:\n            body = json.loads(exc.read().decode("utf-8"))\n            return False, str(body.get("message", str(exc)))\n        except (ValueError, UnicodeError):\n            return False, str(exc)\n    except (OSError, TimeoutError, ValueError) as exc:\n        return False, str(exc)\n\n'''
BEFORE='''        for k, h in cams:\n            self.backend.call(k, "start_recording" if start else "stop_recording", source=source)\n'''
AFTER='''        if start and len(cams) != 2:\n            QMessageBox.warning(self, APP_NAME,\n                "Exactly two ready iPhones are needed for this experiment.\\n"\n                "Check camera connections, stop any already recording phones, "\n                "and disable selective arming (use Record all).\\n"\n                f"Ready cameras: {len(cams)}")\n            return\n        if start and cams:\n            ok, message = _pressure_onebutton("start")\n            if not ok:\n                QMessageBox.warning(self, APP_NAME,\n                    "Pressure recorder did not start. Camera recording was NOT started.\\n\\n"\n                    + message + "\\n\\nCheck http://127.0.0.1:8765 and ESP32 connection.")\n                return\n            self.status.showMessage("MDE SYNC: pressure started; starting both cameras", 6000)\n        for k, h in cams:\n            self.backend.call(k, "start_recording" if start else "stop_recording", source=source)\n        if not start:\n            from PySide6.QtCore import QTimer\n            def _finish_pressure():\n                ok, message = _pressure_onebutton("stop")\n                if ok:\n                    self.status.showMessage("MDE SYNC: cameras stopped; pressure session saved", 6000)\n                else:\n                    QMessageBox.warning(self, APP_NAME,\n                        "Cameras received Stop all, but pressure stop failed:\\n\\n"\n                        + message + "\\n\\nUse the dashboard manual Stop button.")\n            QTimer.singleShot(1000, _finish_pressure)\n'''
if text.count('class TopBar(QWidget):') != 1 or text.count(BEFORE) != 1:
    print('ERROR: unexpected CineRemote source version; automatic patch refused')
    sys.exit(3)
backup=target.with_name('gui.py.before_mde_onebutton')
if not backup.exists(): backup.write_text(text,encoding='utf-8')
patched=text.replace('class TopBar(QWidget):',HOOK+'class TopBar(QWidget):',1).replace(BEFORE,AFTER,1)
compile(patched,str(target),'exec')
target.write_text(patched,encoding='utf-8')
print('OK: installed MDE one-button patch')
