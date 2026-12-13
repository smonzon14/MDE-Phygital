# Take folder format (schema 2)

`tools/cineremote_sync/session_server.py` writes one folder per take. A take runs from the dashboard's **Record all** (POST `/api/record_all`, which also starts both iPhones) to **Stop all** (POST `/api/stop_all`). It can also be started with POST `/api/start` and `/api/stop`, which leave the phones alone: the mat viewer's fallback buttons and CineRemote's patched window use these. `tools/cineremote_sync/load_take.py` reads it back.

```text
sessions/T0001_20261124_145403/
├── take.json         manifest: what's in the folder, the clock, the devices, camera slots, warnings
├── pressure.bin      mat frames: fixed-size binary records
├── pressure_time.csv when each mat frame was scanned (written right after the take; see Mat sample times)
├── hr.csv            heart-rate notifications (only when the recorder runs with --hr-name)
├── env.csv           BME280 temperature / humidity (T and H lines)
├── mat_status.csv    the board's other text lines, verbatim (I status, C circuit, ...)
├── events.csv        start, stop, markers, link changes, camera commands and recording states
├── T0001_20261124_145403_camA.mov   copied in after the take, over Wi-Fi or by hand (see Cameras)
├── T0001_20261124_145403_camB.mov
├── transfer_log.csv  what the clip copy did (not part of the format; see Derived files)
├── pose2d_camA.csv   2D body landmarks per frame of each clip      ┐ written after the take by the
├── pose2d_camB.csv                                                  │ 3D pose pipeline (see
├── cameras.json      the cameras: intrinsics, positions, AprilTags  │ "2D pose, calibration and
└── pose3d.csv        3D skeleton in metres, on the take clock       ┘ 3D skeleton")
```

The take id is `T<4-digit counter>_<YYYYMMDD>_<HHMMSS>` (local time of the start), the counter one above the highest `T####_` folder in `sessions/`. A caller can pass its own id instead (`{"take_id": "PILOT_007"}`: letters, digits, `_ - .`). The folder name is the take id.

Every stream is live all the time on `/api/status`, but is only written to disk while a take is active.

## Design

- **One manifest.** `take.json` describes every file: its format, columns, units, shape and row count. Nothing else in the folder repeats it (there is no `TAKE_ID.txt` or `session.json` any more).
- **One clock.** Every row in every file has `t_ns`: int64 nanoseconds since the take started, on the recording Mac's monotonic clock. The Unix time of the start is stored once, so `unix_ns = clock.anchor_unix_ns + t_ns`.
- **Binary pressure, text for the rest.** A frame is 1,152 numbers about 14 times a second, so it gets fixed-size binary records: 2,312 bytes a frame whatever it holds (about 33 kB/s, 120 MB an hour), where the old JSON lines took 2.5–6 kB depending on load and had to be parsed number by number. A fixed size means frame *i* is at byte `i × 2312`, numpy or MATLAB reads the whole file in one call, and a crash can only damage the last record, which readers detect and drop. It isn't compressed, because compression would break both of those; `load_take.py --npz` writes a compressed copy. Everything else arrives at 1 Hz or less, so it stays as CSV you can open in anything.
- **Append-only and crash-safe.** Files are created when the take starts and only appended to. Each pressure record is one unbuffered write; CSV rows are flushed line by line; everything is fsynced every 5 s and at stop. `take.json` is written at start and rewritten at stop, each time atomically (written to a temporary file, then renamed), so it is never half-written. If the recorder dies mid-take, everything up to the moment it died is readable; only the stop time and the row counts are missing from `take.json`, and those come from the files themselves.
- **Raw data stays raw.** Files hold what arrived, as it arrived. The one thing worked out from them, the mat's sample times, goes in its own file (`pressure_time.csv`) with a label saying how good it is, and can be recomputed. The old per-frame summary CSV (sum, active cells, peak) is `python load_take.py <take> --frames-csv out.csv`.

## The clock

```json
"clock": {
  "column": "t_ns", "type": "int64", "units": "ns",
  "anchor_unix_ns": 1795553251665365000,
  "anchor_monotonic_ns": 849923363575291,
  "monotonic_clock": "mach_absolute_time()",
  "to_unix_ns": "anchor_unix_ns + t_ns",
  "stop_t_ns": 2222518709
}
```

- `t_ns` is `time.monotonic_ns()` at the moment the data reached the recorder, minus `anchor_monotonic_ns` (read at start, right after `anchor_unix_ns`). The start event is at `t_ns = 0`; the stop event at `stop_t_ns`.
- These are **host receipt times, not sensor sample times.** A mat frame is timestamped when it finished arriving: over USB a few ms after its scan ended, very evenly; over Bluetooth 10 to a few hundred ms after, unevenly. A heart-rate notification is timestamped when bleak delivered it, a Bluetooth connection interval or more after the strap sent it, and the strap's own bpm is heavily smoothed.
- **For the mat, use the sample times in `pressure_time.csv`** (`take.t_sample_ns` in `load_take.py`), not `pressure.bin`'s `t_ns`: see [Mat sample times](#mat-sample-times-pressure_timecsv). The 3D skeleton's `t_ns` are already when the camera frames were taken. Tap the mat in view of both cameras to check the cameras against the mat.
- The monotonic clock never jumps (NTP, time-zone changes) but does not advance while the Mac sleeps. Keep the Mac awake during a take.

## take.json

```json
{
  "format": "mde-take",
  "schema_version": 2,
  "take_id": "T0001_20261124_145403",
  "record_source": "dashboard",
  "stop_source": "dashboard",
  "subject": "Ana",
  "started_at": "2026-11-24T14:54:03.123456-05:00",
  "stopped_at": "2026-11-24T14:55:04.456789-05:00",
  "duration_s": 61.333333,
  "clock": { ... },
  "host": {"recorder": "tools/cineremote_sync/session_server.py", "platform": "...", "python": "3.14.5",
           "pyserial": "3.5", "bleak": "3.1.0"},
  "devices": {
    "mat": {"serial_port": "/dev/cu.usbmodem101", "requested_port": "auto", "baud": 115200, "demo": false,
            "info_line": "I,scan_ms=66.0,fps=14.3,...", "circuit_line": "C,3.30,4700,270",
            "circuit": {"row_drive_v": 3.3, "pulldown_ohms": 4700.0, "row_ohms": 270.0},
            "sensor": "BME280@0x76", "protocol": "...", "kind": "..."},
    "hr": {"requested_name": "WHOOP 5C00012342", "match": "exact advertised name", "simulated": false,
           "name": "WHOOP 5C00012342", "address": "<CoreBluetooth UUID>", "model": "5.0",
           "firmware": "50.43.2.0", "state_at_start": "connected", "live_at_start": true,
           "battery_pct_at_start": 81, "state_at_stop": "connected", "live_at_stop": true,
           "battery_pct_at_stop": 81, "gatt": "..."}
  },
  "streams": [ {"name": "pressure", ...}, {"name": "hr", ...}, {"name": "env", ...},
               {"name": "mat_status", ...}, {"name": "events", ...} ],
  "cameras": {
    "note": "...", "control": "session_server.py",
    "camA": {"file": "T0001_20261124_145403_camA.mov", "original_name": null,
             "enabled": true, "status": "recorded", "device": {"name": "iPhone 15 Pro", ...},
             "recording_format": {...}, "frame_rate": {...}, "slate": {...}, "start": {...}, "stop": {...},
             "phone_start": {...}, "recorded_duration_s": 61.21, ...},
    "camB": {...}
  },
  "mat_time": { ... },
  "warnings": []
}
```

- `stopped_at`, `duration_s`, `stop_source`, `clock.stop_t_ns` and every stream's `count` are `null` until the take stops. If they are still `null`, the recorder did not stop the take (crash, power loss, `kill -9`).
- `subject` is who was on the mat, as typed on the dashboard (the Subject box at Record all, or **+ subject** under a take in Recent takes, `POST /api/takes/<id>/subject`); `null` when not given. Takes from before 2026-11-27 have no key until one is set.
- `devices.mat` is a snapshot from the start of the take (anything unknown then is filled in at stop). Every I and C line received during the take is in `mat_status.csv`.
- `devices.hr` is `null` when the recorder ran without `--hr-name`, and `{"requested_name": ..., "used_in_take": false}` when the strap was there but **Use in takes** was off on the dashboard: such a take has no `hr.csv` and no heart-rate events. The strap's state, liveness and battery are recorded at start and at stop.
- `cameras` holds one entry per camera slot. See [Cameras](#cameras).
- `warnings` lists anything that makes the take less than complete: heart rate not live at start, a phone that didn't start or stop recording, a slate that wasn't set, links lost during the take, no HR rows at all, frames of another shape, write errors, and mat sample times that are only approximate. The `/api/record_all` and `/api/start` replies carry the start-time warnings too.
- `mat_time` says how the mat's sample times were worked out and how good they are: see [Mat sample times](#mat-sample-times-pressure_timecsv).

Each stream entry has `name`, `file`, `format`, `description` and `count`. CSV streams add `header_rows: 1` and `columns` (name, type, units, description). The pressure entry is below.

## pressure.bin

```json
{"name": "pressure", "file": "pressure.bin", "format": "binary-records",
 "byte_order": "little-endian", "header_bytes": 0, "record_bytes": 2328,
 "fields": [{"name": "t_ns", "type": "int64", "offset": 0, "units": "ns"},
            {"name": "values", "type": "uint16", "offset": 8, "shape": [18, 64], "order": "row-major ...", "units": "mV"},
            {"name": "board_seq", "type": "uint32", "offset": 2312},
            {"name": "board_us", "type": "int64", "offset": 2316, "units": "us"},
            {"name": "scan_us", "type": "uint32", "offset": 2324, "units": "us"}],
 "numpy_dtype": [["t_ns", "<i8"], ["values", "<u2", [18, 64]], ["board_seq", "<u4"], ["board_us", "<i8"], ["scan_us", "<u4"]],
 "rows": 18, "cols": 64, "units": "mV", "saturation_mv": 3174,
 "count": 856, "rejected_lines": 0, "shape_mismatch": 0, "mean_rate_hz": 13.96}
```

One record per frame received during the take (an `M` line over USB, an `S` message over Bluetooth), in arrival order; no header. A record is `t_ns` (int64, arrival time), the frame's `rows × cols` values (uint16) in the firmware's order (row 1 columns 1 to 64, then row 2, and so on), then the board's own timing for that frame:

- `board_seq`: the board's frame number since it booted. A gap means the board skipped frames (over Bluetooth: the link was busy).
- `board_us`: the board's clock, µs since boot, when the scan of this frame started. `-1` if the frame came without it (firmware from before 2026-11-25).
- `scan_us`: how long the scan took. Rows are read one after another across it, so row 18 is about 60 ms younger than row 1.

Values are the column voltages in mV, exactly as sent (`saturation_mv` is the ADC ceiling the board reported). Over Bluetooth the board sends cells under 20 mV as 0. Legacy `F` boards store raw ADC counts instead, with `units: "raw_adc"`.

Schema 1 takes (before 2026-11-25) have 2312-byte records: `t_ns` and the values only. Read `record_bytes` and `fields` (or `numpy_dtype`) from `take.json` rather than assuming either.

- The number of complete records is `file size // record_bytes`. A leftover partial record can only come from a crash mid-write; ignore it.
- A take has one shape, the one live at start. Frames of another shape are not recorded: they are counted in `shape_mismatch`, logged once as a `pressure_shape_changed` event, and listed in `warnings`.
- `rejected_lines` counts malformed frame lines (cut off, wrong length) and over-long fragments.

Reading it without `load_take.py`:

```python
import json, os, numpy as np
s = next(s for s in json.load(open('take.json'))['streams'] if s['name'] == 'pressure')
dt = np.dtype([(f[0], f[1], tuple(f[2])) if len(f) > 2 else tuple(f) for f in s['numpy_dtype']])
rec = np.fromfile('pressure.bin', dtype=dt, count=os.path.getsize('pressure.bin') // dt.itemsize)
frames, t_ns = rec['values'], rec['t_ns']   # (n, 18, 64), (n,); arrival times: see pressure_time.csv
```

```matlab
rec = 2328; n = floor(dir('pressure.bin').bytes / rec);   % 2312 for schema 1 takes
fid = fopen('pressure.bin', 'r', 'ieee-le');
t_ns = fread(fid, n, 'int64=>int64', rec - 8);
fseek(fid, 8, 'bof');
v = fread(fid, [1152, n], '1152*uint16=>uint16', rec - 2304);
P = permute(reshape(v, 64, 18, n), [2 1 3]);   % 18 x 64 x frames
fclose(fid);
T = readtable('pressure_time.csv');            % T.t_sample_ns: when each frame was scanned
```

## Mat sample times (pressure_time.csv)

When each frame's scan actually started, on the take clock. `tools/cineremote_sync/mat_time.py` works them out from the take's own files when the take stops (or later: `python mat_time.py <take>`, `--all sessions`), writes `pressure_time.csv`, and records how in `take.json` `mat_time`. Nothing in `pressure.bin` changes.

`record, t_ns, t_sample_ns, scan_ns, board_seq, segment, quality`: one row per `pressure.bin` record, in the same order.

- `t_sample_ns`: when the scan started (take clock, ns). Row `r` of `R` (0-based) was read between `t_sample_ns + r × scan_ns / R` and `t_sample_ns + (r + 1) × scan_ns / R`; `take.row_t_ns()` gives each row's middle.
- `t_ns`: the arrival time, copied from `pressure.bin` so the file can be joined on its own.
- `board_seq`: the board's frame number (empty without board timing). `segment`: which boot of the board (0, then 1, ... if it restarted mid-take).
- `quality`, on every row, so the label travels with the numbers:

| quality | method | what it means |
|---|---|---|
| `precise` | `board_clock` | The frame came with the board's timing, and the recorder pinged the board's clock during the take. Spacing between frames is exact; the offset to the take clock is within `accuracy_ms.absolute`, about ±3 to 4 ms on both links (tested 2026-11-25). |
| `relative` | `board_clock` | Board timing but no pings answered: spacing exact, but every time is late by the link's shortest delay (a few ms over USB, more over Bluetooth). |
| `approximate` | `arrival_fit` | Recorded before the board sent its timing (schema 1 takes, and any frame without it). Rebuilt from arrival times: the board scans at a steady rate, so its rate is fitted to the earliest-arriving frames, and skipped frames are placed from the board's per-second counters. Claimed accuracy, kept conservative: USB ±3 ms between frames, ±5 ms overall; Bluetooth ±15 ms, ±40 ms. Such a take also gets a line in `warnings`. |

How the board timing works: the firmware stamps every frame with its frame number, its clock at the start of the scan and the scan's duration. Once a second during a take the recorder sends `K,<take t_ns>`; the board answers `K,<t_ns>,<its clock in µs when the ping arrived>`, kept in `mat_status.csv`. The board's reading must lie between the ping leaving and its answer arriving, and each frame's scan must have ended before it arrived; together these pin the board's clock to the take clock (per 30 s, smoothed over ±10 min, which also follows the crystal's slow drift).

```json
"mat_time": {
  "version": 1, "computed_at": "2026-11-25T17:38:12-05:00", "file": "pressure_time.csv",
  "frames": 1840, "link": "ble", "method": "board_clock", "quality": "precise",
  "accuracy_ms": {"between_frames": 0.1, "absolute": 3.28},
  "summary": "Board clock: frame spacing exact; offset to the take clock within ±3.3 ms (clock pings).",
  "skipped_frames": 0, "board_restarts": 0, "unstamped_frames": 0,
  "segments": [{"first_record": 0, "last_record": 1839, "frames": 1840, "board_seq": [3313, 5152],
                "skipped_frames": 0, "rate_ppm": 2.01, "pings": 119, "windows": 4,
                "offset_uncertainty_ms": {"median": 3.14, "max": 3.28}, "inconsistent_windows": 0,
                "arrival_after_scan_ms": {"min": 2.66, "p50": 18.18, "p95": 31.68, "max": 97.6}}],
  "columns": {...}
}
```

`arrival_after_scan_ms` is how late frames reached the recorder after their scan ended: the Bluetooth queueing this file corrects for. `python mat_time.py --check-fallback <take>` runs the `arrival_fit` method on a board-timed take and reports how far it lands from the board's times; use it on a take with someone on the mat to tighten the Bluetooth claim above.

## hr.csv

Only with `--hr-name`. One row per Heart Rate Measurement (0x2A37) notification, as the strap sent it (about one a second on a WHOOP).

| column | |
|---|---|
| `t_ns` | receipt time |
| `bpm` | the strap's own heart rate (whole bpm on a WHOOP, heavily smoothed) |
| `rr_ms` | beat-to-beat intervals in this notification, oldest first, `;`-separated, ms with 1 decimal (the strap sends 1/1024 s ticks; the exact ticks are in `raw_hex`). Empty when it sent none: a WHOOP sends them only while its optical signal is clean, about 40% of the time |
| `rr_rejected` | one `0`/`1` per interval: `1` if outside 300–2000 ms or more than 30% away from `bpm` (the rule in `tools/hr_monitor`) |
| `flags` | the measurement's flags byte, e.g. `0x10` |
| `contact` | `yes` / `no` if the strap reports skin contact (a WHOOP doesn't), else empty |
| `energy_kj` | energy expended, if sent |
| `raw_hex` | the notification's bytes, so nothing is lost |

Beat times are not sent. `load_take.py` estimates them like the HR monitor page does: the last interval in a notification ends when it arrived, earlier ones are counted back from it (`take.beats`). Battery readings and link changes are in `events.csv`.

## env.csv

`t_ns, temp_c, humidity_pct`: one row per `T` or `H` line (each about every 2 s), with the other column empty. A BMP280 sends no `H`. Lines that don't hold a finite number go to `mat_status.csv` instead.

## mat_status.csv

`t_ns, line`: every other non-frame line from the board, verbatim: `I,key=value,...` status (fps, scan time, dropped frames, BLE state; about 1/s), `C,<V>,<pulldown Ω>,<row Ω>` circuit values (about 1/s), `K,<t_ns sent>,<board µs>` clock-ping answers (about 1/s, see Mat sample times), `P,<dBm>` replies, and anything unexpected such as boot messages after a reset. Lines over 400 characters (pieces of frames) are dropped and counted in the pressure stream's `rejected_lines`. `load_take.py` turns the I lines into columns (`take.mat_info`).

## events.csv

`t_ns, event, source, label`

| event | source | label |
|---|---|---|
| `start` | the caller, e.g. `dashboard`, `CineRemote one-button`, `original_viewer`, `api` | take id |
| `stop` | the caller, or `server_exit` if the recorder was shut down mid-take | |
| `marker` | the caller | the marker text |
| `hr_not_live` | `hr` | the strap's state at start (written right after `start`) |
| `hr_connected` / `hr_disconnected` | `hr` | address / reason |
| `hr_battery` | `hr` | percent, when it changes |
| `serial_disconnected` / `serial_connected` | `mat` | error / port |
| `pressure_shape_changed` | `mat` | the new shape (those frames are not recorded) |
| `camera_slate` | `camA` / `camB` | slate write result, the scene sent (the take id) and the latency, e.g. `WRITE_PROPERTY_STATUS_OK scene=T0001_20261124_145403 85 ms` |
| `camera_start` / `camera_stop` | `camA` / `camB` | the phone's answer and the latency, e.g. `START_RECORDING_STATUS_OKAY 231 ms`; `NO_RESPONSE`, `TIMEOUT` or `ERROR ...` if it didn't answer |
| `camera_recording` | `camA` / `camB` | the phone's recording state changed: `recording, writing to storage; phone start 14:54:03.52` or `idle, clip 61.21 s` |
| `camera_connected` / `camera_disconnected` | `camA` / `camB` | phone name and address / reason |
| `camera_error` / `camera_frames_dropped` | `camA` / `camB` | an error event from the phone, e.g. `ERROR_EVENT_TYPE_RECORDING_STOPPED_APP_LOST_FOCUS` |

A command row is written when the phone's answer arrives, so the command was sent `latency` ms before its `t_ns`; `take.json` has both times. Camera events are only written for phones assigned to a slot, and only while a take runs.

Markers from the dashboard are button presses on the Mac, not physical events: they don't sync the cameras. Tap the mat in view of both cameras for that.

## Cameras

The iPhones record their own clips. After Stop all, the recorder copies each one into the take folder over Wi-Fi under the name in `cameras.camA.file` / `cameras.camB.file` (`<take_id>_camA.mov`, `<take_id>_camB.mov`), and records the clip's name on the phone in `original_name` (see `transfer` below). Without Wi-Fi transfer, copy them in by hand under those names, and fill in `original_name` if you want to keep the link back to the phone. Each clip's slate scene is the take id, which helps find the right one. `align_video.py --take <folder> --markers markers.csv` then finds the clips by those names and writes `aligned_frames.csv` (pressure frame index, `t_ns`, nearest frame and match error in each video). Because all streams share `t_ns`, the same mapping places HR and environment rows on the video timelines.

`cameras.control` is `"session_server.py"` when the recorder drove the phones (Record all), and `null` when the take was started with `/api/start`. With `null`, the slots hold only `file` and `original_name`. Otherwise each slot (`camA`, `camB`) also has:

| key | |
|---|---|
| `enabled` | `false` if the slot was switched off for this take ("Use in takes"); then there is no clip, and `file` is only the name one would have had |
| `status` | after Stop all: `recorded`; `not_recorded` (the phone never reported recording); `still_recording` (it still reported recording after Stop all). `disabled` for a switched-off slot. While the take runs, or if the recorder died mid-take: `starting`, `recording` or `start_failed` |
| `device` | `name`, `key` (Bonjour id or `manual-<ip>:<port>`), `host`, `port`, `model`, `simulated` |
| `recording_format` | the phone's recording format at start: `width`, `height`, `label` (e.g. `4K 16:9`), `open_gate` |
| `frame_rate` | `num`, `den`, `fps`, e.g. 30000 / 1001 = 29.97 |
| `lens`, `zoom` | the phone's active camera (lens id as the app reports it) and zoom factor at start, when the app reports them |
| `slate` | `scene_sent` (the take id; its `T####` part if the phone refused the whole id), `status`, `latency_ms` |
| `slate_scene_at_stop` | the scene the phone reported at stop |
| `start`, `stop` | the command's `status` (the phone's answer, e.g. `START_RECORDING_STATUS_OKAY`), `sent_t_ns` and `answered_t_ns` on the take clock, `latency_ms`, and `confirmed`: the phone's recording state followed within 1.5 s |
| `phone_start` | the phone's own time for the start of its clip, from its recording state: `system_timecode` (`seconds`: Unix seconds; `frame_count`: frames into that second), `unix_s`, `local` (ISO time), and `minus_start_command_s`: phone start minus the Mac's clock when the start command was sent. That last value is start latency plus the difference between the two clocks |
| `recorded_duration_s` | the clip length the phone reported after it stopped |
| `battery_pct_at_start` / `_at_stop`, `storage_free_bytes_at_start` / `_at_stop`, `storage_runtime_s_at_start` / `_at_stop` | the phone's battery, free storage and remaining recording time |
| `original_name` | the clip's file name on the phone, e.g. `A001_11241729_C004.mov` (the first clip, when there are several) |
| `transfer` | the Wi-Fi copy, added after the take stops, see below |

`transfer`, written by the recorder after the take (take.json is rewritten atomically each time):

| key | |
|---|---|
| `status` | `done` (every matching clip is in the folder); `no_clip` (no clip on the phone finished during the take, nor began with it); `failed` (with `error`); `present` (a file was already in the folder, not yet matched to a phone clip); `copying` or `queued` while it runs |
| `clips` | one entry per copied clip: `file`, `original_name`, `size_bytes`, `phone_mtime` (when the phone finished writing it), `status` (`copied`, or `already_present` for a file that was already in the folder with the same size), and for copies `link` (`wifi` or `usb`: how the copy finished), `started_at`, `finished_at`, `seconds`, `mb_per_s` (of the bytes this copy moved), `resumed_at_bytes` (after an interruption, or a switch between Wi-Fi and USB), and `ended_after_take_s` for a clip that kept recording after the take (the stop never reached the phone; it was matched by when it began, so it starts with the take and runs about that much longer) |
| `via` | how it was copied (Wi-Fi or USB: lockdown + house_arrest from Blackmagic Camera's Media folder; both, `;`-separated, when the clips came different ways) |
| `error`, `attempts`, `updated_at` | the last error, how many tries, when this was written |

A clip is chosen by the time the phone finished writing it. It must fall between the phone's own start time (`phone_start.unix_s`) minus 3 s and that start time plus `recorded_duration_s` plus 20 s. Without the phone's start time, the Mac's command times are used, with 10 s more slack each side. Clips in the phone's `Proxy` folder are never taken, and neither is a clip another take already has. If several clips match (the phone was stopped and started again), they become `<take_id>_camA.mov`, `<take_id>_camA_2.mov`, ...

`phone_start` and `start.sent_t_ns` tell you roughly where each clip begins on the take clock. They are not frame-accurate: use the taps for that.

## 2D pose, calibration and 3D skeleton

After both clips of a take are copied, the recorder runs `pose_worker.py` on them (MediaPipe Pose Landmarker, AprilTags, triangulation; see `tools/cineremote_sync/README.md`). It adds four files, and a `pose` section to `take.json`. Running it again (Reprocess) replaces them. Nothing else in the folder is changed. `load_take.py` reads them as `take.pose2d['camA']`, `take.pose3d` and `take.camera_geometry`.

**Times.** Each clip's frame *k* is placed on the take clock from the phone's own start time: `t_ns = (phone_start.unix_s + pts_s) × 1e9 − clock.anchor_unix_ns`. The clips' timecode tracks only hold whole seconds, so they're recorded but not used. The two phones' clocks agree to about ±1 frame.

### pose2d_camA.csv, pose2d_camB.csv

One row per frame of the clip.

| column | |
|---|---|
| `t_ns` | the frame's time on the take clock |
| `frame` | frame index in the clip, from 0 |
| `pts_s` | the frame's presentation time in the clip, s |
| `detected` | `1` if a person was found, else `0` (the landmark cells are then empty) |
| `<name>_x`, `<name>_y` | the landmark in pixels of the **upright** picture. The phones film portrait: the clips are coded upright, 1214 × 2160, and their −90° display flag is not applied |
| `<name>_vis`, `<name>_pres` | MediaPipe's visibility and presence, 0–1 |

`<name>` runs over MediaPipe's 33 pose landmarks in their standard order: `nose`, `left_eye_inner`, `left_eye`, `left_eye_outer`, `right_eye_inner`, `right_eye`, `right_eye_outer`, `left_ear`, `right_ear`, `mouth_left`, `mouth_right`, `left_shoulder`, `right_shoulder`, `left_elbow`, `right_elbow`, `left_wrist`, `right_wrist`, `left_pinky`, `right_pinky`, `left_index`, `right_index`, `left_thumb`, `right_thumb`, `left_hip`, `right_hip`, `left_knee`, `right_knee`, `left_ankle`, `right_ankle`, `left_heel`, `right_heel`, `left_foot_index`, `right_foot_index`.

### pose3d.csv

One row per camA frame. camB's landmarks are interpolated to camA's frame times; gaps over 1.5 frames are skipped.

| column | |
|---|---|
| `t_ns` | the camA frame's time on the take clock |
| `frame_camA`, `frame_camB` | camA's frame, and camB's frame nearest to it in time (empty if none within 1.5 frames) |
| `<name>_x`, `<name>_y`, `<name>_z` | the landmark in metres, in the tag world frame (below); empty when it was dropped |
| `<name>_err_px` | its reprojection error, the larger of the two cameras', px; empty for a point placed from one camera |
| `<name>_src` | how the point was placed: `2` both cameras, `1` one camera, `0` filled across a short gap; empty when there is no point |
| `<name>_conf` | a confidence for the point, 0–1 (from the cameras' visibility and, for two cameras, the reprojection error; one-camera and filled points are rated lower) |

Each landmark is placed in four steps, with the take's Pose settings (`pose.settings`):
1. **Both cameras:** triangulated where both rate it at least `visibility_min` visible, and kept if it lands within `reproj_gate_pct` of where the cameras saw it.
2. **One camera** (`single_view`): a joint only one camera sees is placed on that camera's line of sight at the person's bone length from its already-placed neighbour (bone lengths from this take's two-camera frames, else a typical adult's scaled to the person). Of the two points at that distance, it takes the one nearest the joint's last position just after the other camera lost it, and later the one MediaPipe's own 3D bone direction points to. When only one camera sees the person at all, both hips go on their lines of sight a hip width apart, placed nearest where the two-camera frames around put them (between two-camera frames up to 2 s apart, or for 0.5 s at the start or end of a run; otherwise nothing is placed), and the rest of the body follows as above. Typical error: about 5 cm (p90 12–16 cm) for a joint, 4–8 cm for the torso of a whole person.
3. **Gaps** up to `max_gap_s` are interpolated (linear).
4. **Smoothing** (One-Euro filter, `smoothing`).

`_src` and `_conf` were added in worker 1.1. `load_take.py` gives them as `take.pose3d['src']` and `['conf']` (None for older files).

### cameras.json

`format: "mde-cameras"`, `version`, `take_id`, `created_at`, `worker_version`, plus:

| key | |
|---|---|
| `tag` | `family` (`tag25h9`), `size_m` and where it came from (`size_source`), `ids` |
| `world` | the world frame: `tag_id` (the lowest-numbered tag both cameras see), `units` (`m`), `definition`. The origin is that tag's centre, x towards its right edge, y towards its top edge (as printed), z out of the printed face: up, for a tag lying face-up |
| `cameras.<slot>` | `device_name`, `file`, `width`, `height`, `rotation_applied_deg`, `display_rotation_deg`, `lens`, `fps`, `frames`; `intrinsics` (`fx`, `fy`, `cx`, `cy`, `dist`, `source`: a lens-calibration file, or estimated for this take from the tags and the person, with `nominal_fx` and `focal_scale`); `extrinsics` (`R_world_to_cam`, `t_world_to_cam_m`, `position_m`); `time` (clip start and its source); `tags` (per id: detections, how many resting positions, apparent size in px, jitter, corners); `moved` (camera moved during the take?) |
| `relative` | `camA_to_camB` (`R`, `t_m`, `baseline_m`, `angle_deg`), `shared_tags`, `tags_triangulated` (each tag's triangulated side length and reprojection error: a check of scale), `body_correspondences`, `body_median_reproj_px`, `method` |
| `tags_world` | each tag's pose in the world frame (`R`, `centre_m`) |
| `warnings` | e.g. a tag that moved during the take (tags on a mattress move when someone sits down) |

The cameras' positions are worked out jointly from the tags at rest and the person's landmarks seen by both cameras (a two-view bundle adjustment, which also estimates the focal lengths). Metric scale comes from the tag size. A single 25–50 px tag can't fix a camera's orientation on its own.

### take.json `pose`

`status` (`done`, `partial`: e.g. 2D only, because the cameras share no tag or one clip is missing; `failed`), `worker_version`, `model`, `settings` (the Pose settings it ran with), `mediapipe`, `opencv`, `started_at`, `finished_at`, `seconds`, `files`, `time_alignment`, `warnings`, `reason` (`after_copy`, `catch_up`, `reprocess`), `error`, and:
- `stage_results`: per stage (`pose2d_camA`, `pose2d_camB`, `calibration`, `triangulation`), `status` (`done`, `skipped`, `failed`) and `detail`.
- `stages`, the numbers to check a take by:
  - `pose2d_<slot>`: `frames`, `detected_pct`, `fps`, `seconds`, `rotation_deg`, `size`, `tags_seen`;
  - `calibration`: `shared_tags`, `world_tag`, `tag_size_m`, `intrinsics`, `focal_px`, `reproj_err_px` (`tags`, `body_median`), `tag_sides_m`, `baseline_m`, `angle_deg`, `camera_moved`;
  - `triangulation`: `frames`, `frames_with_points`, `points_ok_pct` (of the points both cameras saw, how many passed), `points_ok_of_all_pct`, `median_reproj_px`, `reproj_gate_px`, `bone_lengths_m` (median per bone), `bones_outside_adult_range`, `body_scale_vs_typical_adult`, `person_frames` (`both`, `only_camA`, `only_camB`, `neither`), `completion` (`one_view_joints`, `whole_person_frames`, `filled_points`, and the bone lengths that had to use a typical adult's), and:
    - `coverage_3d_pct`: of the frames where either camera sees a person (`person_frames`), the % with a 3D point, per joint (`joints.<name>`) and per body part (`groups`: `head`, `torso`, `left_arm`, `right_arm`, `left_leg`, `right_leg`), each split into `total`, `two_view`, `one_view` and `filled`. Left and right are the person's own;
    - `bone_jitter`: per bone, `median_m` and `cv`, the coefficient of variation of its length over the frames (lower is steadier).
- `previous` (after a Reprocess): the run before it, `finished_at`, `model`, `settings`, `coverage` (per body part, `total` and `two_view`) and `bone_cv` (median over bones), so the dashboard can show what changed.
- A `body_scale_vs_typical_adult` well away from 1 means the tag size is wrong: see below.

### Settings it reads (gitignored, in `tools/cineremote_sync/calibration/`)

- `tags.json`: `{"family": "tag25h9", "size_m": 0.1408}`, the black square's measured side. Every 3D distance scales with it. Online generators usually quote the outer size including the white border; for tag25h9 the black square is 7/9 of that (a "181 mm" tag has a 140.8 mm black square). At **Record all** the recorder copies these settings into the take's `take.json` as `"tags": {"family", "size_m", "source"}`, and the pipeline uses the take's own value first (then `tags.json`, then 0.100 m). So reprocessing an old take keeps the tag size it was filmed with after `tags.json` changes for new tags.
- `pose_settings.json`: the dashboard's **Pose settings**, written by the panel: `{"version": 1, "settings": {...}}`. The keys, their defaults and ranges are in `tools/cineremote_sync/pose_settings.py`: `offline_model`, `detection_conf`, `presence_conf`, `tracking_conf`, `visibility_min`, `reproj_gate_pct`, `single_view`, `max_gap_s`, `smoothing` (with `smooth_min_cutoff`, `smooth_beta`), `contrast_boost`, `contrast_strength`, `live_fps`, `live_model`. Missing or out-of-range values fall back to the defaults. A take records the values it was processed with in `pose.settings`.
- `mat.json` (optional): where the mat lies, for drawing it in 3D. Fields: `tag_id`, `rows`, `cols`, and `corners_m`, the four corners of the sensing area (`r1c1`, `r1c<cols>`, `r<rows>c<cols>`, `r<rows>c1`) in metres in that tag's frame; optionally `up_m`, the direction of up in that frame (the 3D views stand the scene on it). `tools/cineremote_sync/matreg.py` places it in a take's world frame through the take's `cameras.json` `tags_world`.
- `<phone name>.json`: a lens calibration from `calibrate_camera.py clip <board clip> --name "<phone name as on the dashboard>"`. The name has characters other than letters, digits, `.`, `_` and `-` replaced by `_`. Fields: `format`, `version`, `device_name`, `width`, `height`, `fx`, `fy`, `cx`, `cy`, `dist` (5), `rms_px`, `frames_used`, `board`, `source_clip`, `created_at`. It's used only for clips of the same width and height.

## Derived files

Files a tool writes into the take folder later are not part of the format and are not listed in `take.json`: `mat.json` (the mat's placement for this take, same fields as `calibration/mat.json` plus `"source": "fit"` and the fit's precision when `ml/`'s `mat2pose.matfit` estimated it; it wins over `calibration/mat.json`), `aligned_frames.csv` (align_video.py), `<take_id>.npz` (`load_take.py --npz`), and `transfer_log.csv` from the Wi-Fi clip copy: `time` (local ISO time), `slot`, `event` (`queued`, `copy_started`, `copied`, `already_present`, `present`, `waiting_for_phone`, `needs_pairing`, `paused`, `switch_to_usb` (the phone was plugged in mid-copy), `empty_clip` (a 0-byte clip on the phone was skipped), `late_clip`, `no_clip`, `error`, `failed`, `done`), `detail`. A `<file>.part` is a copy still in progress (or interrupted; it resumes); it is never a finished clip. `events.csv` is closed when the take stops, so nothing about the copy is added there. The pose files above are listed in `take.json`'s `pose.files` rather than in `streams`. An optional `overlay_camA.mp4` / `overlay_camB.mp4` (`--pose-overlay`) shows the 2D landmarks for checking.

## load_take.py

```python
from load_take import load_take
take = load_take('sessions/T0001_20261124_145403')
take.pressure      # (frames, 18, 64) uint16, mV            take.t_ns / take.t_s: (frames,) arrival times
take.t_sample_ns   # (frames,) when each scan started: use these against pose3d / the cameras
take.scan_ns, take.time_quality, take.mat_time, take.row_t_ns()   # see Mat sample times
take.board_seq, take.board_us, take.scan_us                        # the board's timing (None for schema 1)
take.hr            # dict of arrays per notification: t_ns, t_s, bpm, rr_ms (lists), rr_rejected, flags, ...
take.beats         # dict of arrays per beat interval: t_ns (estimated), t_s, rr_ms, rejected, hr_row
take.env           # t_ns, t_s, temp_c, humidity_pct (NaN where empty)
take.events        # list of {t_ns, t_s, event, source, label}
take.mat_info      # I lines as columns: t_ns, t_s, fps, scan_ms, dropped, sensor, ...
take.manifest, take.warnings, take.unix_ns(t_ns)
```

`load_take(folder, mmap=True)` memory-maps the pressure instead of reading it all. `take.warnings` adds what the loader noticed (no stop time, a partial last record or line, counts that disagree with `take.json`), and says so whenever the mat sample times are not `precise`. A take without `pressure_time.csv` gets its sample times worked out while loading. From the shell:

```sh
python load_take.py sessions/T0001_...                        # summary
python load_take.py sessions/T0001_... --npz                  # every stream in <take>/<take_id>.npz
python load_take.py sessions/T0001_... --frames-csv out.csv   # per-frame sum, active cells, peak
```

`read_manifest`, `pressure_times_ns` and `read_csv` need only the standard library. Takes in the old format (`session.json` + `pressure_frames.jsonl`) are not read.

## Changing the format

Bump `schema_version` when a reader of the old version would misread the new files (a changed record layout, a renamed or reordered column). Adding a stream, a manifest key or a trailing CSV column doesn't need a bump: readers look streams up by name and columns by header. (The camera-slot details and `camera_*` events were added this way, in schema 1.) `load_take.py` refuses schema versions newer than it knows.

Schema 2 (2026-11-25) added the board's timing to every `pressure.bin` record (16 bytes after the values), and `pressure_time.csv` / `mat_time`. `load_take.py` reads both versions.
