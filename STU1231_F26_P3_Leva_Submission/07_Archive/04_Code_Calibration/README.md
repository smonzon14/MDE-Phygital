# 04 Code and Calibration: Leva

**GitHub:** https://github.com/smonzon14/MDE-Phygital

This archive holds the code of commit `a5c203f` of `main`, file for file, plus two things git doesn't track: the
trained model (`source/ml/runs/`) and the two calibration files. The snapshot here is complete on its own.

## Contents

| Path | What it is |
|---|---|
| `source/firmware/mat18x64/` | **Firmware**, C++/Arduino on PlatformIO, for the ESP32-S3. It scans the 18 × 64 mat at ~15 fps, stamps every frame with the board's clock, and streams over USB and Bluetooth LE. It also logs to microSD and keeps the RTC and the BME280. |
| `source/firmware/demo/` | The earlier prototype firmware and its browser viewer (Web Serial / Web Bluetooth). |
| `source/tools/cineremote_sync/` | **Web interface and recorder**, Python with HTML/JS. One dashboard records the mat, two iPhones and the room together, then runs 2D pose, camera calibration and 3D triangulation on the clips. It also serves the **Live** page (mat → skeleton → posture and movement alerts) and the take playback. |
| `source/ml/` | `mat2pose`: pressure → 3D skeleton (PyTorch), contact gate, posture and movement events, mat registration. |
| `source/ml/runs/20261202-055044_all_takes_voxel_20261202/` | The trained model the Live page uses (`model.pt`, 4.2 MB), with its config, log and metrics (names pseudonymized). |
| `source/tools/hr_monitor/` | Stand-alone Bluetooth heart-rate logger. |
| `source/bcg/` | Feasibility study: can the mat see a heartbeat (ballistocardiography)? |
| `source/docs/` | `capture_pipeline.md` and `session_format.md` (every file in a take folder, column by column). |
| `source/tools/cineremote_sync/calibration/` | The calibration files used for every take: `tags.json` (AprilTag family and size) and `pose_settings.json`. |
| `sample_payload/` | Data the interface runs on locally (see "Run it locally"). |
| `archive_tools/` | Scripts that built parts of this archive:<br>• `build_take_dataset.py`: 05's take folders<br>• `score_to_csv.py`: 05's posture and movement tables, from the scorer's printout<br>• `make_figures.py`: 05's figures<br>• `build_bom_xlsx.py`: 06's BOM workbook and CSV<br>• `build_power_budget_xlsx.py`: 03's power budget workbook (the current estimate and thermal check)<br>• `cache_formula_values.py`: stores the formula results in those two workbooks, so previewers show them<br>• the HTML sources of 03's power specification and of the Empirical Summary (`empirical_summary_source.html`, which reads the figures from `../../05_Empirical_Data/figures/`). |
| `.env.example` | The per-machine settings, with placeholders. |

**Left out of the snapshot:**

- Virtual environments, `node_modules`, `__pycache__`, PlatformIO's `.pio/` and the downloaded pose models. The
  setup scripts recreate them.
- Raw sessions and camera video (participants).
- `sessions/pseudonyms.json` (the key from pseudonyms to names).
- The per-machine `capture.local.sh` and `cameras.local.json`.

**Secrets.** No credentials are stored anywhere in the code:

- Phone passwords are entered once in the dashboard and go to the macOS Keychain.
- Bluetooth needs no keys, and the firmware has no Wi-Fi credentials.
- The only per-machine settings are in `.env.example`. The recorder reads them from
  `tools/cineremote_sync/capture.local.sh`, which is a copy of `capture.local.example.sh`.

## Run it locally (no hardware)

You need a Mac (Apple silicon) with Python 3.12 or newer.

**Set up.** The first script makes the recorder's `.venv`; the second makes `ml/.venv` with PyTorch, for the Live
page.

```bash
cd source/tools/cineremote_sync
./setup.sh --no-wifi-transfer --no-pose
../../ml/setup.sh
```

**Start the recorder.** `--demo` simulates the mat and the phones, so no hardware is needed.

```bash
.venv/bin/python session_server.py --demo --no-transfer --no-pose \
    --output ../../../sample_payload/sessions --http-port 8765
```

**Open these pages.**

- **http://127.0.0.1:8765/** is the dashboard, with the simulated mat and cameras. In **Recent takes**, press ▶
  next to `T0024_20261130_173910` to play back the sample take. It is a real take (pseudonym S12, 2.5 min): the
  mat pressure, the 3D camera skeleton, the room temperature and the events, all on one clock. Its videos are not
  included.
- **http://127.0.0.1:8765/live** is the Live page. It runs the archived model on the incoming mat frames and uses
  the sample take's `mat.json` to place the mat. With the simulated mat it shows the pipeline running; the
  postures are only meaningful on a real mat.

**Export the sample replays.** `sample_payload/live_replay_api/raw/` is a snapshot of the Live page's API from the
real session on 2026-12-11: three movements. To turn it into coordinate and pressure CSVs, as in
`05_Empirical_Data/live_movements_20261211`:

```bash
cp -R ../../../sample_payload/live_replay_api /tmp/replays
.venv/bin/python export_live_replays.py export /tmp/replays --no-video
```

**Flash the firmware** onto the PCB from `03` (PlatformIO). Close the recorder first: it holds the USB port.

```bash
cd source/firmware/mat18x64
pio run -e pcb -t upload
```

For the breadboard devboard, use `pio run -t upload`. The USB protocol (frame lines, the per-second `I` status line,
commands) is in `source/firmware/mat18x64/README.md`.

## Calibration

Each step below lists what it calibrates, where the code is, and the values that were used.

| # | Calibrates | Code / file | Values used and how to check |
|---|---|---|---|
| 1 | Circuit model for pressure: the viewer's **Decouple** solve turns ADC mV into textile conductance | `firmware/mat18x64/include/board.h` (`circuit::`), sent to the host on the `C` line | Row drive 3.3 V; pulldown 4.7 kΩ; row resistance 270 Ω (220 Ω array + ~50 Ω 74HC595 output). **Tare** and the noise floor are set in the dashboard. |
| 2 | **Mat timing**: when each frame was actually scanned, on the take clock | Firmware stamps `board_seq`, `board_us` and `scan_us` on each frame. The recorder pings the board once a second. `tools/cineremote_sync/mat_time.py` → `pressure_time.csv` | Frame spacing is exact to well under 1 ms. The offset is bounded by the pings: median ±11 ms (3–127 ms) over the 18 takes that have board timing, all streamed over Bluetooth (`05/dataset_inventory.csv`). The 7 earlier takes have rebuilt, approximate timing. |
| 3 | Frame rate and dropped frames, SD/Bluetooth A/B | `firmware/mat18x64/tools/fps_probe.py` | Median 15.3 fps over the 25 takes (column `mat_fps` of `05/dataset_inventory.csv`) |
| 4 | Real-time clock backup | Firmware (`rv3032.cpp`) writes the RV-3032's EEPROM so the clock switches to the CR1220 cell. Set the time with `R,<unix s>` over USB. | Status line reports `rtc_backup=on` |
| 5 | **Camera world frame / metric scale** | AprilTags tag25h9; `calibration/tags.json` | `size_m` 0.181 = the **black square**, measured. It was 0.1408 until 2026-11-29, which made every 3D distance 0.778×; all takes were reprocessed. The tool README's 0.1408 example is the case of a tag sold as 181 mm including its white border. |
| 6 | Camera lenses (optional) | `tools/cineremote_sync/calibrate_camera.py` (ChArUco board) | Not used for the dataset: each camera's focal length is estimated per take from the tags and the person. |
| 7 | 2D pose and triangulation settings | `calibration/pose_settings.json`; `pose_worker.py`, `posekit.py` | MediaPipe Pose (heavy). Every take records the settings it was processed with in `take.json`. |
| 8 | **Mat registration**: where the mat lies in the camera world | `tools/cineremote_sync/matreg.py` (format); `ml/mat2pose/matfit.py --write` (fit) | One `mat.json` per take, fitted from the pressure and the camera skeleton: about ±3 cm and ±3°. Corners in tag 1's frame, plus `up_m`. |
| 9 | Video ↔ mat alignment, by taps | `tools/cineremote_sync/align_video.py`, `markers_template.csv` | Two taps (start and end) also correct for clock drift. |
| 10 | Fold-short spike cleaning | `ml/mat2pose/clean.py` | Cells at ~3000 mV (a row shorting a column where the mat folds) are removed, together with their row and column. Cells under 20 mV are set to 0. |
| 11 | On-the-bed gate | `ml/mat2pose/contact.py` | Measured above the empty bed. Two levels: touch (the model's gate) and contact (someone on the bed, with hysteresis). |
| 12 | Posture thresholds | `ml/mat2pose/posture.py --check` | Thresholds sit in the gaps of the camera-skeleton data (23 takes). `--check` re-measures them. |

The full procedures are in the READMEs of each folder:

- `source/tools/cineremote_sync/README.md`: AprilTags, lens calibration, mat in 3D, lining up video and mat.
- `source/ml/README.md`: data, cleanup, model, postures and events.
- `source/firmware/mat18x64/README.md`: protocol, RTC, SD, radio noise.

## Tests

```bash
cd source/tools/cineremote_sync && .venv/bin/python -B -m unittest discover -s tests -t .
cd source/ml && .venv/bin/python -m unittest discover -s tests
```
The recorder's tests use a simulated mat, simulated phones and a fake transfer worker. They never touch real
devices.
