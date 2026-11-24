# MDE Capture: pressure mat + heart rate + two iPhones

One dashboard, one **Record all** button, for everything in a take:

- the 18 × 64 pressure mat (ESP32-S3 over USB), plus its temperature/humidity and status lines
- heart rate from a Bluetooth strap such as a WHOOP (optional)
- two iPhones running the **Blackmagic Camera** app, with live previews

`session_server.py` is the recorder. It reads the mat and the strap, controls both phones, and serves the dashboard at http://127.0.0.1:8765 (this Mac only). Each take goes to `sessions/<take id>/`, in the format described in [`docs/session_format.md`](../../docs/session_format.md).

The phones are driven by the session code of **CineRemote**, a free, open-source remote for Blackmagic Camera ([github.com/jimmyvegas29/cineremote](https://github.com/jimmyvegas29/cineremote), MIT). It is not included in this repo. `setup.sh` downloads it at a pinned version, and `cameras.py` imports it as a library. CineRemote's own window isn't used, and it can't run at the same time, because each phone accepts one controller.

## One-time setup

### The Mac

```bash
cd tools/cineremote_sync
./setup.sh
```

This needs Python 3.12 or newer (`brew install python`) and takes a few minutes the first time. It does three things:

1. creates the recorder's environment (`.venv`): pyserial, bleak, and for the phones aiortc, PyAV, zeroconf and keyring;
2. downloads CineRemote into `cineremote_onebutton_source/`, pinned to the version the recorder was tested with;
3. creates `capture.local.sh`.

Re-run it any time; it skips what's already done. Everything it creates is gitignored.

Then edit `capture.local.sh`:

- `HR_NAME`: the exact Bluetooth name of your heart-rate strap. For a WHOOP that's `WHOOP <serial>` (the serial is in the WHOOP app). Turn on **Broadcast Heart Rate** in the WHOOP app's device settings. Use the exact name: other people's straps nearby broadcast too. Leave it empty to record without heart rate.
- `SERIAL_PORT`: leave empty unless the mat isn't found automatically.

### Each iPhone (once)

1. Install **Blackmagic Camera** from the App Store.
2. In the app: **Settings ▸ Remote Camera Control ▸ Use This Phone as: Remote Camera**, and choose a password.
3. In iOS **Settings ▸ Privacy & Security ▸ Local Network**, allow Blackmagic Camera. Without this the phone never shows up.
4. Set the recording format, resolution and frame rate you want in the app. The phone records at its own quality to its own storage; the Mac only gets a small preview.

### The network

The Mac and both phones must be on the **same Wi-Fi network**, and that network must let devices talk to each other. The recorder finds the phones by Bonjour (`_bmd-cam-control._tcp`) and then streams from them directly.

Campus and guest networks usually isolate devices from each other. On eduroam or a university network the phones will likely never appear, and the log may show `[Errno 65] No route to host`. Use a network you control: a small travel router works best. Use 5 GHz if you can.

If Bonjour alone is blocked but devices can still reach each other, **Add camera** with the phone's IP address works. Find the IP in iOS Settings ▸ Wi-Fi ▸ ⓘ.

### First launch permissions

The first time you open **MDE Capture.app**, macOS asks whether it may:

- use **Bluetooth**, for the heart-rate strap;
- **find devices on your local network**, for the phones.

Allow both. If you said no, change it in **System Settings ▸ Privacy & Security ▸ Bluetooth / Local Network**. A denied Local Network permission looks exactly like an isolating network: no phones, and `No route to host`.

macOS may also ask once whether Python may use the Keychain item "mde-capture-camera" (the phones' passwords). Choose **Always Allow**.

## Pairing the phones (once)

1. Open Blackmagic Camera on both phones and leave it in the foreground.
2. Double-click **MDE Capture.app**. It starts the recorder and opens the dashboard. If CineRemote is running, it is closed first.
3. In the **Phones** panel at the bottom, the phones appear within a few seconds. Press **Connect** on each one and enter the Remote Camera password you set on it. With **Remember in Keychain** ticked, the password goes into the macOS Keychain (service `mde-capture-camera`), never into a file or log.
   - If a phone doesn't appear, type its IP address into **Add camera**.
   - The panel explains the usual reasons when no phones are found.
4. Choose which phone is **camA** and which is **camB**. This is remembered by phone name in `cameras.local.json` (gitignored), with any phones added by IP.
5. From then on, opening MDE Capture reconnects both assigned phones by itself.

Use **Identify** to flash a phone's screen if you're not sure which is which.

A phone that dropped off Wi-Fi is reconnected automatically. The dashboard says why a phone won't connect:

- **"Blackmagic Camera isn't accepting connections"**: the app on the phone is closed, in the background, or not in Remote Camera mode. Bring it to the front. The phone ends the session itself when its app goes to the background, and the recorder keeps retrying until it's back.
- **"another controller is connected"**: CineRemote, or another Mac, holds the phone. Close it there.
- **"turned the session down"** or **"still closing a previous session"**: wait a few seconds. If it persists, restart the Blackmagic Camera app.
- **"can't reach the phone"**: the phone isn't on the same Wi-Fi (or hotspot), or it is asleep.

## Recording a take

1. Plug in the mat. The dashboard shows it live, with the heat map, total load and contact area. Warnings at the top list anything that isn't ready: mat offline, heart rate not live, a phone not connected, low phone battery or storage, little disk space on the Mac.
2. Press **Record all**.
   - The recorder refuses (and says why) unless the mat is live and both phones are connected and idle. Nothing starts in that case.
   - Otherwise it starts the take (mat and heart rate), then sets each phone's slate scene to the take id, then starts both phones at once.
   - Heart rate never holds up a take; it only adds a warning.
   - If a phone fails to start, the take goes on without it and the dashboard says so.
3. At the start, press firmly on the mat somewhere **both cameras can see**, and press **Mark** (with a note if you like). Do it again before stopping. The taps line up video and mat later. The phones start at slightly different moments over Wi-Fi, so their start times aren't frame-accurate.
4. Press **Stop all**. The phones stop first, and the take about 1 s later.
5. Copy each phone's clip into the take folder (`sessions/T0001_<date>_<time>/`) and rename them `<take id>_camA.mov` and `<take id>_camB.mov`. Each clip's slate scene is its take id, so you can match them in the Blackmagic Camera library or in the file metadata. The **Recent takes** list ticks off a clip once it's in the folder.

Untick **Use in takes** on a camera to record without that phone, for example a mat-only take. A slot that is ticked but has no phone assigned blocks Record all.

Every command to the phones is logged in the take's `events.csv`, with its result and how long the phone took to answer: slate, start, stop. So is every change in a phone's recording state. `take.json` records, for each camera slot:

- which phone it was, with its recording format and frame rate;
- the phone's own clock time for the start of its clip;
- the clip length;
- battery and storage at start and stop.

**Stop MDE Capture.app** shuts the recorder down. If a take is running, it stops the phones and saves the take first, then disconnects every phone cleanly. Opening MDE Capture.app while the recorder already runs just reopens the dashboard.

## The dashboard

| Panel | Shows |
|---|---|
| Top bar | Record all / Stop all, Mark with a note, take id and elapsed time. Status dots for the mat, heart rate, each camera and the Mac's disk, plus a ⚠ count of warnings. Hover, focus or click one for details; the ⚠ list also says why Record all would refuse |
| camA, camB | Preview (about 12 fps, 640 px), REC badge with the phone's own elapsed time, battery, storage free and recording time left, format and fps, slate scene |
| Pressure mat | Heat map (same colours as the full viewer) with Decouple, full scale, noise floor and Tare; total load, contact area, peak, saturated cells |
| Heart rate | bpm, the last 2–10 minutes of bpm and beat intervals, RMSSD, strap battery |
| Room | Temperature and humidity from the board's BME280 |
| Recent takes | The latest take folders: duration, frames, HR rows, each camera's status, warnings. Click a take id to show its folder in Finder; **Open folder** shows `sessions/` |
| Phones | Connect, password, Identify, Add camera by IP, camA / camB assignment |

The full mat viewer is still at http://127.0.0.1:8765/viewer?bridge=1. The dashboard's previews close while its browser tab is hidden. Keep at most two dashboard tabs open: each live preview holds one of the browser's six connections to the recorder.

## Running it by hand

Without the launcher apps (useful for debugging):

```bash
cd tools/cineremote_sync
.venv/bin/python session_server.py --config capture.local.sh          # real mat, strap and phones
.venv/bin/python session_server.py --demo --hr-name "WHOOP DEMO"      # everything simulated
```

Then open http://127.0.0.1:8765. Logs from the launcher go to `logs/mde_capture.log`.

`--demo` simulates the mat, two connected phones with test-pattern previews, and a third phone that needs the password `demo`. With `--hr-name` it also simulates the strap. It opens no serial port, no Bluetooth and no network connection, and saves no camera settings.

Other options:

| Option | Effect |
|---|---|
| `--no-cameras` | Mat and heart rate only; the recorder leaves the phones alone |
| `--http-port N` | Another port, e.g. to test next to a running recorder |
| `--cameras-config FILE` | Where slot assignments are kept (default `cameras.local.json`) |
| `--preview-fps`, `--preview-size` | Preview rate and size (default 12 fps, 640 px) |
| `--camera-debug` | Writes everything a phone sends that the session doesn't handle to `logs/camera_<phone>.log`: unknown message kinds, extra data channels, undecodable messages. This is groundwork for trying clip transfer over Wi-Fi; no transfer is implemented. |

The recorder connects to the strap itself. If the `tools/hr_monitor` page is connected to the same strap in Chrome, close it before recording: the strap may not show up for a second connection from the same Mac.

API, for scripts: `GET /api/status` and `/api/latest` (everything live, as JSON), `POST /api/record_all`, `/api/stop_all`, `/api/mark` `{"label": "..."}`. `POST /api/start` and `/api/stop` start and stop a take without touching the phones. `POST /api/takes/<take id>/reveal` and `/api/sessions/reveal` show a take folder, or `sessions/`, in Finder (only folders directly inside `sessions/`).

## Using CineRemote's window instead (alternative)

CineRemote's own window has the full camera controls: exposure, focus, white balance, LUTs and so on. To use it for a session instead of the dashboard:

1. Run `./setup.sh --cineremote-app`. This installs CineRemote's environment (PySide6) and applies `patch_cineremote_onebutton.py`. The patch makes CineRemote's **Record all** / **Stop all** call this recorder's `/api/start` and `/api/stop`.
2. Start the recorder **without** camera control: `.venv/bin/python session_server.py --config capture.local.sh --no-cameras`. Don't use MDE Capture.app for this: it closes CineRemote.
3. Start CineRemote: `cd cineremote_onebutton_source && venv/bin/python cineremote.py`.

In this mode `take.json` holds only the clip names, not the phones' details. The patch is written for CineRemote 1.1.11 (commit `a7a9747`) and refuses any other version. To move to a newer CineRemote, check it out in `cineremote_onebutton_source/` and run `setup.sh` (plus `--cineremote-app` if you use the window). If the patch is refused, update `BEFORE`/`AFTER` in `patch_cineremote_onebutton.py`, and check that the dashboard still connects.

## Loading a take

Each take is a folder holding:

- `take.json`: what was recorded, the devices, the clock, the cameras, warnings;
- `pressure.bin`: the mat frames;
- `hr.csv`, `env.csv`, `mat_status.csv` and `events.csv`.

Everything is on one clock: nanoseconds since the take started. The format is documented in [`docs/session_format.md`](../../docs/session_format.md).

```python
from load_take import load_take
take = load_take('sessions/T0001_20261124_145403')
take.pressure   # (frames, 18, 64) mV
take.t_s        # seconds since take start, per frame
take.hr         # heart rate per update; take.beats per beat interval
take.manifest['cameras']['camA']   # the phone, its start time, clip length, command results
```

`python load_take.py <take>` prints a summary; `--npz` exports every stream to one `.npz`, and `--frames-csv` writes per-frame totals.

## Lining up video and mat

`align_video.py` maps every mat frame to the nearest frame of each camera, using the taps. Note the mat frame and the two camera frames of each tap in a markers CSV (`markers_template.csv`), then:

```bash
.venv/bin/python align_video.py --take sessions/T0001_20261124_145403 --markers markers.csv
```

It reads the clips named `<take id>_camA.mov` / `_camB.mov` in the take folder (or `--video-a` / `--video-b`) and writes `aligned_frames.csv` there, with each mat frame's `t_ns` and the matching frame of each camera. Two taps (start and end) also correct for clock drift. It needs `ffprobe` (`brew install ffmpeg`).

## Files

| File | |
|---|---|
| `session_server.py` | The recorder: mat, heart rate, Record all / Stop all, HTTP API |
| `cameras.py` | The phones: discovery, Keychain passwords, slots, previews, record commands, simulated phones |
| `dashboard.html` | The dashboard page |
| `original_viewer.html` | The full mat viewer (`/viewer?bridge=1`) |
| `load_take.py`, `align_video.py` | Reading takes, lining up video |
| `MDE Capture.app`, `Stop MDE Capture.app` | Launchers. Their shell reads no file in this folder (macOS may block that in Downloads); the recorder reads `capture.local.sh` itself |
| `patch_cineremote_onebutton.py` | The alternative CineRemote-window setup |
| `capture.local.sh`, `cameras.local.json` | This Mac's settings (gitignored) |

## Tests

```bash
cd tools/cineremote_sync
.venv/bin/python -B -m unittest discover -s tests -t .
```

The tests use simulated phones and the simulated mat; they never touch real phones, the serial port or Bluetooth.
