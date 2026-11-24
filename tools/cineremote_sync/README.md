# CineRemote + 18×64 Pressure Capture

This folder connects the current ESP32-S3 pressure mat to two Blackmagic Camera iPhones controlled by CineRemote.

## What gets recorded

Each pressure take creates a folder in `sessions/` with a canonical ID:

```text
T0001_20261124_145403/
├── TAKE_ID.txt
├── session.json
├── events.jsonl
├── pressure_frames.jsonl
└── pressure_summary.csv
```

After transferring camera media, pair the two source clips with that Take ID, e.g.:

```text
T0001_20261124_145403_camA.mov
T0001_20261124_145403_camB.mov
```

Raw video and session folders are gitignored.

## Pressure server

Create the environment once:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Run manually:

```bash
python session_server.py --serial auto
```

Then open `http://127.0.0.1:8765/?bridge=1`.

If auto-detection is unreliable, identify the current USB port and pass it explicitly:

```bash
ls /dev/cu.usbmodem*
python session_server.py --serial /dev/cu.usbmodem101
```

## One-button CineRemote bridge

CineRemote itself is not included here. Clone the upstream source locally into `cineremote_onebutton_source/` and patch it:

```bash
git clone https://github.com/jimmyvegas29/cineremote.git cineremote_onebutton_source
python patch_cineremote_onebutton.py --cineremote-root ./cineremote_onebutton_source
```

Run the patched source according to CineRemote's macOS instructions. The patch changes:

- **Record all** → pressure `/api/start` first, then both iPhones.
- **Stop all** → camera stop commands first, then pressure `/api/stop` after a short delay.
- Camera-only recording is blocked if the pressure recorder cannot start.

## MDE Capture.app

`MDE Capture.app` and `Stop MDE Capture.app` are convenience launchers created for the current Mac workflow. The current launcher contains a project path specific to the development machine. If the repository moves, update the `ROOT=` value inside:

`MDE Capture.app/Contents/MacOS/MDE Capture`

The source scripts above remain the portable/recommended reference implementation.

## Alignment

`align_video.py` supports post-hoc mapping of pressure timestamps to camera frame timelines using synchronization markers. For research-grade data, use visible physical contact events that are present in the pressure signal and both camera views; simultaneous start commands alone are not frame synchronization.
