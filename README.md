# MDE Phygital — 18×64 Pressure Mat + Dual-iPhone Capture

This repository contains the hardware, firmware, visualization, and synchronized data-capture workflow for an 18 × 64 (1,152-cell) pressure-sensing mat built around an ESP32-S3.

## Current capture workflow

- **Pressure sensing:** ESP32-S3 streams 18 × 64 pressure frames over USB serial.
- **Pressure viewer / recorder:** `tools/cineremote_sync/session_server.py` serves the live dashboard and records timestamped pressure frames.
- **Cameras:** two iPhones run Blackmagic Camera in Remote Camera mode.
- **Camera controller:** CineRemote controls both phones.
- **One-button bridge:** `patch_cineremote_onebutton.py` patches a local CineRemote source checkout so **Record all** starts pressure + both cameras and **Stop all** stops all three streams.
- **Take IDs:** pressure sessions are stored under a shared ID such as `T0001_20261124_145403` for later pairing with both camera clips.

## Repository layout

- `firmware/mat18x64/` — current 18 × 64 ESP32-S3 scanner firmware.
- `firmware/demo/` — earlier/demo firmware and viewer work.
- `breadboard_18x64/` — breadboard design and documentation.
- `pcb_18x64/`, `pcb_18x64_jst/` — PCB work.
- KiCad files at repository root — bed-exit / pressure-sensing electronics.
- `tools/cineremote_sync/` — synchronized capture tooling.
- `tools/hr_monitor/` — existing monitoring tool from the original project.

## Quick start: synchronized recording

See [`tools/cineremote_sync/README.md`](tools/cineremote_sync/README.md).

The normal acquisition sequence is:

1. Connect the ESP32-S3 by USB.
2. Open Blackmagic Camera on both iPhones in Remote Camera mode.
3. Start the MDE pressure recorder / patched CineRemote workflow.
4. Verify the dashboard reports **Live 18 × 64**.
5. Press **Record all** in patched CineRemote.
6. Perform a visible pressure/contact sync event near the beginning and end of the take.
7. Press **Stop all**.
8. Transfer both original iPhone clips into the corresponding Take folder and pair/rename them with the shared Take ID.

## Data and privacy

Raw capture sessions and camera video are intentionally excluded from Git. `sessions/`, logs, virtual environments, and video files are ignored by `.gitignore`.

## Research reference

The data-collection architecture is informed by MIT's *Intelligent Carpet: Inferring 3D Human Pose from Tactile Signals*: synchronized tactile data and two camera views are collected first; calibrated camera-derived pose can later be used as supervision for pressure-to-pose learning.

This repository does **not** vendor the MIT IntelligentCarpet repository or CineRemote source. It includes only our local integration/patch tooling.
