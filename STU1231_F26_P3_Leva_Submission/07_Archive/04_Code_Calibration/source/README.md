# MDE Phygital: 18×64 pressure mat + synchronized capture

This repository contains the hardware, firmware, visualization, and synchronized data-capture workflow for an 18 × 64 (1,152-cell) pressure-sensing mat built around an ESP32-S3.

## Current capture workflow

- **Pressure sensing:** ESP32-S3 streams 18 × 64 pressure frames over USB serial.
- **Heart rate:** a WHOOP (or any Bluetooth heart-rate strap) with heart-rate broadcast on.
- **Recorder and dashboard:** `tools/cineremote_sync/session_server.py` records timestamped pressure frames and heart rate. It controls both iPhones and serves one dashboard with both camera previews, the live mat, heart rate, room temperature/humidity and a single **Record all / Stop all**.
- **Cameras:** two iPhones run Blackmagic Camera in Remote Camera mode. The recorder drives them with CineRemote's session code, used as a library from a pinned clone that `setup.sh` downloads. CineRemote's own window isn't needed. With the optional one-button patch it can still be used instead (see the tool's README).
- **Take IDs:** each take is stored under a shared ID such as `T0001_20261124_145403`. Each phone's slate scene is set to that ID, for later pairing with both camera clips.

## Repository layout

- `firmware/mat18x64/` — current 18 × 64 ESP32-S3 scanner firmware.
- `firmware/demo/` — earlier/demo firmware and viewer work.
- `breadboard_18x64/` — breadboard design and documentation.
- `pcb_18x64/`, `pcb_18x64_jst/` — PCB work.
- KiCad files at repository root — bed-exit / pressure-sensing electronics.
- `tools/cineremote_sync/` — synchronized capture tooling.
- `tools/hr_monitor/` — standalone live heart-rate monitor (WHOOP / Bluetooth strap) with CSV export.
- `docs/` — capture pipeline and take-folder format.

## Quick start: synchronized recording

One-time setup: run `tools/cineremote_sync/setup.sh` and set up the phones. Full instructions, including pairing the phones, are in [`tools/cineremote_sync/README.md`](tools/cineremote_sync/README.md).

The normal acquisition sequence is:

1. Connect the ESP32-S3 by USB. Turn on heart-rate broadcast on the strap.
2. Open Blackmagic Camera on both iPhones in Remote Camera mode.
3. Double-click `tools/cineremote_sync/MDE Capture.app`. The dashboard opens, and the phones you paired once (password, then camA / camB) reconnect by themselves.
4. Check that the dashboard's warnings are clear: mat live, both phones connected, heart rate live.
5. Press **Record all**.
6. Perform a visible pressure/contact sync event near the beginning and end of the take.
7. Press **Stop all**.
8. The recorder copies both iPhone clips into the take folder over Wi-Fi, named with the shared Take ID (after a one-time cable pairing of each phone with the Mac; see the tool's README). Each clip's slate scene is the Take ID too.

## Data and privacy

Raw capture sessions (pressure and heart rate) and camera video are intentionally excluded from Git. `sessions/`, logs, virtual environments, video files and the per-machine `capture.local.sh` and `cameras.local.json` are ignored by `.gitignore`. Phone passwords live in the macOS Keychain only. Heart-rate recordings are health data: keep them off shared drives unless participants have agreed.

## Research reference

The data-collection architecture is informed by MIT's *Intelligent Carpet: Inferring 3D Human Pose from Tactile Signals*: synchronized tactile data and two camera views are collected first; calibrated camera-derived pose can later be used as supervision for pressure-to-pose learning.

This repository does **not** vendor the MIT IntelligentCarpet repository or CineRemote source. It includes only our local integration tooling; `setup.sh` downloads CineRemote (MIT) at a pinned version.
