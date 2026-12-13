# Capture and Pairing Pipeline

## Streams

A single experimental take contains these independent raw streams:

1. 18 × 64 pressure frames from the ESP32-S3 (about 14 a second), plus the board's other lines: BME280 temperature and humidity, I status and C circuit values.
2. Heart rate from a Bluetooth strap (optional): the user's WHOOP broadcasting standard Heart Rate (0x180D / 0x2A37), about one update a second, with beat-to-beat intervals when its optical signal is clean.
3. Camera A original iPhone video.
4. Camera B original iPhone video.

The Mac recorder (`tools/cineremote_sync/session_server.py`) records streams 1 and 2 and controls both iPhones. Its dashboard (http://127.0.0.1:8765) shows everything live. **Record all** works in this order:

1. It refuses unless the mat is live and every enabled camera slot's phone is connected and idle. If it refuses, nothing starts.
2. It starts the take folder (mat + heart rate).
3. It sets each phone's slate scene to the take id.
4. It starts both phones at once.

**Stop all** stops the phones, then the take about 1 s later. Each command's result and latency, and each change in a phone's recording state, go into the take's `events.csv`. `take.json` records which phone was in each slot, its format and frame rate, its own start time and the clip length. The phones are driven through CineRemote's session code (MIT, pinned clone), used as a library.

The shared Take ID is the primary bookkeeping key. It does not imply frame-perfect synchronization. Video is recorded on the phones. After Stop all, the recorder copies each clip into the take folder over Wi-Fi: Apple's lockdown and house_arrest services, through pymobiledevice3 in a separate worker process. It runs at about 3 MB/s per phone, paused while a take records. The clip is chosen by the phone's own start time and clip length, and its name on the phone is recorded in `take.json`.

The folder format (a `take.json` manifest, binary pressure records, CSVs for heart rate, environment, board status and events) is in [session_format.md](session_format.md); `tools/cineremote_sync/load_take.py` loads it.

## Heart rate

The recorder connects to the strap whose advertised name is exactly the one given with `--hr-name` (a WHOOP shows up as `WHOOP <serial>`, and other people's straps nearby broadcast too, so it never picks by prefix or signal strength). Broadcast Heart Rate must be on in the WHOOP app; the phone app can stay connected. The link runs in the background and reconnects by itself.

Heart rate never holds up pressure: if the strap isn't live when Record all is pressed, the take starts anyway, and the take's manifest, its events and the `/api/start` reply carry a warning. Rows are added as soon as the strap connects. Link losses during a take are logged as events.

## Timing

Every stream in a take is stamped on one clock: the Mac's monotonic time when the data arrived, as nanoseconds since the take started, with the Unix time of the start stored once. These are receipt times, not sample times: a mat frame arrives roughly one USB transfer after its scan, a heart-rate update one Bluetooth connection interval or more after the strap sent it, and the strap's own bpm is heavily smoothed. Camera files have their own recording time/timecode (each phone's start time is also in `take.json`, along with when the start command was sent and answered). A visible physical pressure/contact event near the beginning and end of each take is used to estimate offset and drift (`tools/cineremote_sync/align_video.py`); since pressure and heart rate share a clock, the same mapping places heart rate on the video timelines.

## Computer-vision pipeline

```text
Camera A + Camera B          (copied over Wi-Fi after Stop all)
        ↓
2D body keypoints            pose2d_camA.csv, pose2d_camB.csv   (MediaPipe Pose, 33 points, every frame)
        ↓
camera calibration           cameras.json   (from the AprilTags in view; tag-fixed world frame, metres)
        ↓
triangulation                pose3d.csv     (3D skeleton, smoothed)
        ↕ time alignment     every row on the take clock t_ns, like the pressure and HR rows
18×64 pressure frames (+ heart rate)
        ↓
pressure → pose model        (future)
```

The first three steps run by themselves in the recorder once a take's clips are copied (`tools/cineremote_sync/processing.py` queues `pose_worker.py`, frozen while a take records). The cameras are located from AprilTags (tag25h9, 100 mm, IDs 0–3) placed flat, unmeasured, on or around the mattress, re-estimated for every take. Lens intrinsics are approximate until a phone is calibrated with `calibrate_camera.py`. Frames are placed on the take clock from each phone's own start time, to about ±1 frame. The pressure → pose model is the remaining step.

This follows the high-level supervision strategy used by MIT Intelligent Carpet while adapting it to this project's hardware and capture stack.
