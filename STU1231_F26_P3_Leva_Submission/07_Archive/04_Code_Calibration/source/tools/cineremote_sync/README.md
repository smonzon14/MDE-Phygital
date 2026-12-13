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

This needs Python 3.12 or newer (`brew install python`) and takes a few minutes the first time. It does five things:

1. creates the recorder's environment (`.venv`): pyserial, bleak, and for the phones aiortc, PyAV, zeroconf and keyring;
2. downloads CineRemote into `cineremote_onebutton_source/`, pinned to the version the recorder was tested with;
3. creates the Wi-Fi clip transfer environment (`.venv-ios`): pymobiledevice3, kept apart from the recorder's packages (`--no-wifi-transfer` skips it);
4. creates the 3D pose environment (`.venv-pose`: MediaPipe and OpenCV) and downloads the two pose models (about 40 MB) into `models/` (`--no-pose` skips it);
5. creates `capture.local.sh`.

Re-run it any time; it skips what's already done. Everything it creates is gitignored.

Then edit `capture.local.sh`:

- `HR_NAME`: the exact Bluetooth name of your heart-rate strap. For a WHOOP that's `WHOOP <serial>` (the serial is in the WHOOP app). Turn on **Broadcast Heart Rate** in the WHOOP app's device settings. Use the exact name: other people's straps nearby broadcast too. Leave it empty to record without heart rate.
- `SERIAL_PORT`: leave empty unless the mat isn't found automatically.

### Each iPhone (once)

1. Install **Blackmagic Camera** from the App Store.
2. In the app: **Settings ▸ Remote Camera Control ▸ Use This Phone as: Remote Camera**, and choose a password.
3. In iOS **Settings ▸ Privacy & Security ▸ Local Network**, allow Blackmagic Camera. Without this the phone never shows up.
4. Set the recording format, resolution and frame rate you want in the app. The phone records at its own quality to its own storage; the Mac only gets a small preview.
5. For copying clips over Wi-Fi (see [Clips over Wi-Fi](#clips-over-wi-fi)):
   - plug the phone into this Mac with a cable once, and tap **Trust** on the phone;
   - in Finder, select the phone and tick **Show this iPhone when on Wi-Fi**;
   - unplug it.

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
5. The recorder copies each phone's clip into the take folder over Wi-Fi, as `<take id>_camA.mov` and `<take id>_camB.mov`. **Recent takes** shows the progress. See [Clips over Wi-Fi](#clips-over-wi-fi). Without Wi-Fi transfer, copy the clips by hand under those names; each clip's slate scene is its take id.

Untick **Use in takes** on a camera to record without that phone, for example a mat-only take. A slot that is ticked but has no phone assigned blocks Record all.

Every command to the phones is logged in the take's `events.csv`, with its result and how long the phone took to answer: slate, start, stop. So is every change in a phone's recording state. `take.json` records, for each camera slot:

- which phone it was, with its recording format and frame rate;
- the phone's own clock time for the start of its clip;
- the clip length;
- battery and storage at start and stop;
- the copied clip: its name on the phone, size, and when and how fast it was copied.

## Clips over Wi-Fi

After **Stop all**, the recorder copies each phone's clip into the take folder by itself. It uses the same Wi-Fi sync Finder uses: Apple's lockdown service on the phone, and Blackmagic Camera's Documents folder. No cable is needed, and Bonjour isn't needed either, so it works on campus Wi-Fi.

**One-time pairing.** Each phone must be plugged into this Mac once, trusted, and set to **Show this iPhone when on Wi-Fi** in Finder (step 5 under [Each iPhone](#each-iphone-once)).

The recorder then learns which phone is which by itself. It knows a phone by its UDID, which it keeps in `cameras.local.json` next to the dashboard's phone entry.
- As soon as a phone is on the dashboard without a known UDID, the recorder tries the phones this Mac knows (from USB, earlier matches and the last week of the system log) against the phone's address, until one is accepted. This takes a few seconds.
- If that fails, it tries again later (after 30 s, 1 min, 2 min, ... up to every 10 min), and straight away when a phone is plugged in over USB.
- The camera's status popover shows **Wi-Fi transfer: ready** once a phone is known. **Find Wi-Fi pairing** there searches again on demand.

The pairing record itself stays with macOS. The recorder never stores or logs it.

**What gets copied.** In Blackmagic Camera's `Media` folder (not `Proxy`), the recorder looks for the clip the phone finished writing during the take. It uses the phone's own start time and clip length from `take.json`, with a few seconds of slack.
- If the phone started and stopped more than once during a take, every clip is copied: `<take id>_camA.mov`, `<take id>_camA_2.mov`, ...
- A clip already copied for another take is never used again.
- An empty (0-byte) clip is skipped. Blackmagic Camera sometimes leaves one beside the real clip when a recording starts. If the take's only clip is empty, the copy ends as **no clip** and says so.
- If **Stop all** didn't reach a phone (it dropped off Wi-Fi) and the clip was stopped by hand later, the clip ends after the take. It is still found, by when it began: the phone's file creation time within 5 s of the take's start on that phone (or, without one, the start minute in Blackmagic Camera's file name). It is copied whole, and `ended_after_take_s` in `take.json` says how much longer it runs.

**Safely.**
- Copies go to `<file>.part` first. The size is checked, then the file is moved into place.
- An existing file is never replaced, and nothing is ever deleted from the phone.
- If the phone drops off Wi-Fi or sleeps (or is unplugged mid-copy), the copy waits and tries again (5 s, 10 s, ... up to every minute), resuming where it stopped.
- One copy per phone at a time (a phone doesn't cope with two sessions at once), newest take first; the two phones copy in parallel.
- The copy and its timing go into the take's `take.json` camera slot, and every step goes into `transfer_log.csv` in the take folder.

**Speed.** Expect about 3–6 MB/s per phone on campus Wi-Fi, both phones at once, and as little as 1 MB/s on a busy network. A take therefore takes roughly 1 to 1.5 times its own length to copy, in the background (much longer on a slow network). A 31 s take (about 140 MB per phone) took 25–50 s.

**Faster: plug the phone in.** While a phone is plugged into this Mac with a cable, its clips copy over USB instead of Wi-Fi. Nothing needs to be pressed:
- The recorder checks every 3 s which phones are plugged in (while copies are waiting).
- A copy already running over Wi-Fi stops and carries on over the cable from where it got to. The bytes already copied are kept.
- Unplug it again and an unfinished copy carries on over Wi-Fi the same way.
- The progress chip shows **USB** next to the speed. `take.json` and `transfer_log.csv` say which way each clip came (`link`, `switch_to_usb`).

USB uses the same pairing as Wi-Fi (the phone already trusts this Mac). If the phone asks to trust this computer again, unlock it and tap Trust. A phone on USB doesn't need to be on Wi-Fi or on the dashboard at all. Copies still pause while a take records.

**During the next take.** Copies pause while a take records and resume after Stop all, so they never compete with a recording or the start/stop commands. `--transfer-while-recording` lets them continue instead.

**Earlier takes.** When the recorder starts, it looks through the last week's takes for clips that are still missing, and copies them if they're still on the phones. A clip that is already in the folder (copied by hand) is matched to its phone clip and recorded. **Get clips** in Recent takes does the same on demand, for every take.

**Where to see it.** The **Clips** chip in the top bar shows what's running, with a small progress bar, and a count; it turns amber when something needs you and red when something failed. Hover or click it for every take's stages: copy A / B, then 2D pose A / B, calibration and 3D, each with a progress bar, speed and time left. **Recent takes** shows the same bars under each take, with what to do when a stage needs you:
- **phone not reachable**: bring it back on the same Wi-Fi, and wake it;
- **Wi-Fi pairing not found**: plug the phone in once, tap Trust, tick *Show this iPhone when on Wi-Fi* in Finder (then **Find pairing**);
- **no matching clip** or **failed**: **Retry**.

## 2D pose, calibration and 3D skeleton

Once both clips of a take are copied, the recorder works out the person's pose by itself, in the background:

1. **2D pose** in each camera's clip, every frame (MediaPipe Pose Landmarker, 33 body points).
2. **Calibration**: where the two cameras are, from the AprilTags in view (see below).
3. **3D skeleton**: the two cameras' 2D points triangulated into metres, in a frame fixed to the tags, and lightly smoothed.

Every row has the take's clock (`t_ns`), so the skeleton lines up with the pressure and heart-rate rows. The two phones' clocks agree to about ±1 frame.

**Speed.** The pose model runs on the CPU and is what takes the time; calibration and 3D take seconds. Both cameras of a take run at the same time, and **two takes** are processed at once (`--pose-jobs N` changes that; a third adds little). On an M5 Pro with the heavy model, one camera alone runs at about 55 frames/s (a take took about 0.9 times its own length, cameras one after the other). Both cameras together give about 1.8 times that, and two takes at once about 2.9 times. A GPU wouldn't help: MediaPipe in Python doesn't use one.

It never runs while a take records: a running job is frozen and continues after Stop all, so recording and the previews stay smooth. Earlier takes from the last week are caught up when the recorder starts. **Reprocess** (in Recent takes or the Clips popover) runs a take again, e.g. after a new calibration. The results are files in the take folder (`pose2d_camA.csv`, `pose2d_camB.csv`, `cameras.json`, `pose3d.csv`) and a `pose` section in `take.json`; see [`docs/session_format.md`](../../docs/session_format.md). `load_take.py` reads them (`take.pose2d`, `take.pose3d`).

**AprilTags.** Print tags **0–3** of the **tag25h9** family and lay them flat around the bed. Their positions don't need measuring: the cameras are located from the tags (and the person) in every take, and the lowest-numbered tag both cameras see defines the origin and the axes.

**Tag size.** Every 3D distance scales with the black square's side. Online generators quote the outer size, including the white border; for tag25h9 the black square is 7/9 of that, so a "181 mm" tag has a 140.8 mm square. Put the measured value in `calibration/tags.json`, e.g. `{"family": "tag25h9", "size_m": 0.1408}`. **Record all** copies it into each take, so changing it for new tags leaves earlier takes as they were filmed.

For a good calibration:
- **Shared tags:** each camera should see at least **two, better three or four, tags that the other camera also sees**, spread out rather than bunched.
- **Off the mattress:** put them on the floor or the bed frame. Tags on the mattress move when someone sits or lies down; the recorder notices and uses their resting position, but steady is better.
- **Flat and uncovered:** not folded over an edge, and not under the person.
- **The world tag:** lay the lowest-numbered shared tag flat, face up, so the world's z axis points up.
- **Big enough:** each tag should be at least about 40 px across in the video. At 3–5 m from the phones, tags of 15–20 cm help a lot.
- **Keep still:** don't move the tags or the phones during a take. The recorder compares the start with the end and warns.

If the cameras don't see a common tag, the take still gets its 2D pose, and the calibration says why it failed.

**Mat in 3D (optional).** To draw the mat's pressure under the skeleton, tell the recorder where the mat lies relative to one tag. Create `calibration/mat.json` with the four corners of the mat's sensing area, in metres, in that tag's frame: x towards the tag's right edge and y towards its top edge as printed, z out of its face, measured from the tag's centre with a tape.

```json
{"tag_id": 3, "rows": 18, "cols": 64,
 "corners_m": {"r1c1": [0.20, 0.10, 0.0], "r1c64": [2.10, 0.10, 0.0],
               "r18c64": [2.10, 0.70, 0.0], "r18c1": [0.20, 0.70, 0.0]}}
```

`r1c1` is the cell the mat sends first (row 1, column 1). The other corners follow along row 1, then row 18. Use a tag that lies flat next to the mat and doesn't move. Live 3D and playback then show the mat in place, as an opaque slab with the pressure on top that hides whatever is behind it. Without the file, the mat stays in its own panel.

A take can also carry its own `mat.json` in its folder, which wins over `calibration/mat.json` in playback (the mat shifts a cell or two between sessions). Without a tape measurement, `ml/`'s `python -m mat2pose.matfit --write` fits one per take from the take's pressure and camera skeleton, to about ±3 cm and ±3°, and marks it `"source": "fit"`; playback labels that mat "fitted". The fit never overwrites a measured one. It also records which way is up (`up_m`, the bed's normal), so the 3D scene stands upright even in takes where the phones filmed sideways (before, the view guessed "up" from how the phones were held).

**Pose settings.** **⚙ Pose settings** on the Live 3D card adjusts how the pose is found. Each setting has a short explanation; **Reset to defaults** undoes everything.
- **Detection:** the model used after a take (heavy by default) and the model's three confidence thresholds.
- **Joints:** how visible a joint must be, how closely the two cameras must agree, completing joints from one camera, filling short gaps.
- **Smoothing**, the **contrast boost** for white-on-white scenes, and live 3D's frame rate and model.

Live 3D uses changes within seconds. A take uses the settings at the time it's processed, and records them in its `take.json`; **Reprocess** (per take) or **Reprocess all…** in the panel runs takes again with the current ones. The settings live in `calibration/pose_settings.json` (gitignored).

Joints placed from one camera only (the other camera can't see them, e.g. the far arm) are drawn dimmer with dashed bones, and filled ones fainter and dotted. A key appears in the corner of the 3D view while any are shown.

**3D quality per take.** Once a take has its 3D skeleton, Recent takes shows a line like `3D % head 97 torso 99 L arm 73 R arm 92 L leg 88 R leg 90 bones ±3.1%`: for each body part, the share of the frames with a person that have a 3D point (left and right are the person's own), then how much bone lengths vary from frame to frame. Hover for how much came from both cameras. After a Reprocess, the change from the previous run follows each part (e.g. `+68`). **older settings** means the Pose settings changed since the take was processed; hover to see which.

**Lens calibration (optional).** Without one, each camera's focal length is estimated for every take from the tags and the person; that works, but a calibrated lens is steadier. To calibrate:

```bash
.venv-pose/bin/python calibrate_camera.py board                     # writes charuco_board.pdf / .png
.venv-pose/bin/python calibrate_camera.py clip board_clip.mov --name "iPhone 15 Pro Max"
```

1. Print the PDF at 100% (the board is 210 × 150 mm) and lay it on something flat.
2. Film it with each phone for 20–40 s, in the same camera, zoom and resolution as the takes. Move around it: tilt it, go near and far, cover the corners of the picture.
3. Run the `clip` command with the phone's name as the dashboard shows it. The result goes into `calibration/` (gitignored) and is used for that phone's clips from then on. **Reprocess** earlier takes to use it.

**Stop MDE Capture.app** shuts the recorder down. If a take is running, it stops the phones and saves the take first, then disconnects every phone cleanly. Opening MDE Capture.app while the recorder already runs just reopens the dashboard.

## Live 3D

The **Live 3D** card under the mat shows the person in 3D while you watch, with the two cameras, the tags and, if registered, the mat. It also draws 2D skeletons on the camera previews.
- It runs MediaPipe on the dashboard's previews of both phones and triangulates them, using the camera positions from the most recent processed take with the same two phones.
- The card says which take that is. If you've moved a phone or a tag since, record and stop a short take so the positions are worked out again.
- Before any take has been processed there is no 3D yet: the card says so, and the previews still get their 2D skeletons.
- It runs only while a dashboard tab shows it: hide the tab, collapse the card or switch it off, and it stops. It lowers its frame rate when the Mac is busy, and while a take records.
- Drag to turn the view, scroll to zoom, shift-drag to pan, double-click to reset.

## The Live page

The **Live** tab at the top (next to **Capture**, or `http://127.0.0.1:8765/live`) shows what the mat model makes of the mat right now:
- **Now:** the posture (lying on back / side / stomach, reclined, sitting in bed or at the edge, standing, off the mat), how long it has lasted, the trunk angle and hip height.
- **3D view:** the mat with its pressure and the model's skeleton (violet). Tick **camera skeleton** to also draw what the two cameras see (live 3D, which then keeps running) and the posture their skeleton gives, to compare.
- **Movements:** turns, sitting up, lying down, standing up, leaving the bed and coming back, and attempts to rise. ⚠ marks getting out of bed (standing up, leaving the bed, trying to stand): the alerts a carer would want.
- **Replays:** click a movement (or its mark on the timeline) to replay it: the mat and the model's skeleton from a few seconds before to a few after, at ¼×, ½× or 1×, with its measurements grouped as times, angles and effort (a stand-up: the forward lean and the rise, the peak lean, hands on the mattress, hip speed; a sit-up: trunk up, to the edge, peak trunk speed, rolled first; a sit-down: the descent, how fast the mat took the weight, the forward lean, hands), and a chart of the trunk angle, hip height, mat load and hands on the mattress with the movement's phases. Hover a measurement's name for what it means. When a take was recording at the time, a link opens its playback (videos) there. `/live#replay=<event time>` opens one directly.
- **Timeline:** the posture over the last 5 min, 15 min or hour, with the movements marked.

How it works:
- The model is a trained mat2pose run (`ml/runs/<run>/model.pt`; the newest `all_takes` run unless another is picked at the bottom of the page or given with `--live-model`). It runs in `ml/.venv` as a separate process (`ml/mat2pose/stream.py`) and gets every mat frame.
- It makes the same predictions playback shows for a recorded take: each frame once the 4 frames after it have arrived, so the skeleton runs about 0.3 s behind the mat. With nobody on the mat it shows "Off the mat" rather than a guess. Postures and movements are `ml/mat2pose/posture.py` over the last two minutes.
- Positions come from the newest take's `mat.json` (fitted by `python -m mat2pose.matfit --write`), else `calibration/mat.json`. If the mat has moved since, process a new take.
- It runs while a Live page is open and for 10 minutes after, keeping the last hour of postures and the last 40 movements with their replays (until the recorder restarts). A replay is cut from the last 150 s of mat frames once the seconds after the movement have arrived (the list says "recording…" until then). The model has no skeleton while nobody is on the mat, so a stand-up's rise and a sit-down's descent show only in a take's playback, from the cameras. It uses about 2 ms of one core per frame.

## Playing back a take

**▶** next to a take in Recent takes plays it back:
- both phones' clips (upright; **⟳** turns a clip if needed);
- the 3D skeleton with the cameras and tags;
- the mat;
- heart rate and the room;

all on one clock, with the take's events and markers on the timeline. The clips follow the take clock to within a frame or two.

Controls: **space** plays and pauses; **←/→** step a frame, **shift+←/→** 5 s; **+/−** change the speed (0.25×–4×); **Home/End**; **Esc** closes. Drag on the timeline to scrub. Long takes load in pieces around the playhead. A clip the browser can't play gets a **Show in Finder** button.

## The dashboard

| Panel | Shows |
|---|---|
| Top bar | Record all / Stop all, **Subject** (who is on the mat: saved with each take; remembered in this browser), Mark with a note, take id and elapsed time. Status dots for the mat, heart rate, each camera and the Mac's disk; **Clips** for the copies and 3D processing; and a ⚠ count of warnings. Hover, focus or click one for details; the ⚠ list also says why Record all would refuse |
| camA, camB | Preview (about 12 fps, 640 px), REC badge with the phone's own elapsed time, battery, storage free and recording time left, format and fps, slate scene |
| Pressure mat | Heat map (same colours as the full viewer) with Decouple, full scale, noise floor and Tare; total load, contact area, peak, saturated cells. **USB / Bluetooth** picks how the board is read (kept in `mat_link.local.json`; not during a take); over Bluetooth the status shows frames received of those the board had for the link. Either link records precise mat timing: the board stamps every frame and the recorder pings its clock during the take, so `pressure_time.csv` has each frame's scan time within about ±3 to 4 ms (see `docs/session_format.md`, Mat sample times). **board … °C** is the PCB's own temperature (its clock chip), a degree or two above the room |
| Live 3D | The person in 3D now, with the cameras, tags and (if registered) the mat; 2D skeletons on the previews |
| Heart rate | bpm, the last 2–10 minutes of bpm and beat intervals, RMSSD, strap battery. **Use in takes** (like the cameras'; kept in `hr.local.json`; not during a take): off, the strap stays connected and shown live, but takes record nothing of it (no `hr.csv`, no heart-rate events or warnings) |
| Room | Temperature and humidity from the board's BME280 |
| Recent takes | Every take folder, newest take id first: duration, frames, HR rows, each camera, warnings, and a progress bar per stage (copies, 2D pose, calibration, 3D). **+ subject** (or the name) under a take sets who was on the mat; **▶** plays a take back (with **Model**, a trained model's skeleton next to the cameras'); click a take id to show its folder in Finder; **Open folder** shows `sessions/`, **Get clips** fetches clips still on the phones |
| Phones | Connect, password, Identify, Add camera by IP, camA / camB assignment |

**Light and dark.** The ☀ / ☾ button at the right of the top bar (also on the Live page and the full viewer) switches between the dark theme and a light one in the Leva palette (salmon, cream, blue, warm background, navy text). The choice is kept in this browser and follows across open tabs; with none saved, the pages follow the Mac's appearance. In the light theme the 3D views turn light and the mat colour scales run the other way (no load pale, more pressure darker: **Leva: cream → navy**); the camera previews and playback's videos stay dark.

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
| `--camera-debug` | Writes everything a phone sends that the session doesn't handle to `logs/camera_<phone>.log`: unknown message kinds, extra data channels, undecodable messages |
| `--no-transfer` | No Wi-Fi clip copies |
| `--transfer-while-recording` | Keep copying clips while a take records (default: pause) |
| `--ios-python PATH` | The Wi-Fi transfer environment's Python (default `.venv-ios/bin/python`) |
| `--no-pose` | No 2D pose / calibration / 3D after the copies |
| `--pose-model full\|heavy` | The pose model (default `full`; `heavy` is about half as fast, slightly better) |
| `--pose-overlay` | Also write small overlay videos of the 2D pose, for checking |
| `--pose-jobs N` | Takes processed at once (default 2; each runs its two cameras at once) |
| `--pose-python PATH` | The pose environment's Python (default `.venv-pose/bin/python`) |
| `--no-live` | No live 3D |
| `--live-fps N` | A cap on live 3D's frame rate per camera (the rate itself is in Pose settings, default 12) |
| `--live-fps-recording N` | Live 3D's frame rate while a take records (default 6) |
| `--live-cpu PCT` | Live 3D slows down when its worker uses more than this much CPU (default 150, i.e. 1.5 cores) |
| `--no-playback` | No take playback |

The recorder connects to the strap itself. If the `tools/hr_monitor` page is connected to the same strap in Chrome, close it before recording: the strap may not show up for a second connection from the same Mac.

API, for scripts: `GET /api/status` and `/api/latest` (everything live, as JSON), `POST /api/record_all`, `/api/stop_all`, `/api/mark` `{"label": "..."}`. `POST /api/start` and `/api/stop` start and stop a take without touching the phones. `POST /api/takes/<take id>/reveal` and `/api/sessions/reveal` show a take folder, or `sessions/`, in Finder (only folders directly inside `sessions/`). `GET /api/transfers` lists the clip copies and `GET /api/pipeline` every take's stages; `POST /api/transfers/retry` `{"take_id": "...", "slot": "camA"}`, `/api/transfers/scan`, `/api/transfers/find_pairing` `{"key": "..."}` and `/api/pose/reprocess` `{"take_id": "..."}` do what the dashboard's buttons do.
- **Live page:** `GET /api/live_infer` (posture, timeline, movements), `GET /api/live_infer/event?id=N` (one movement's replay: mat frames as base64 uint16, the model's skeleton and signals per frame), `POST /api/live_infer/settings` `{"model": "<run>"}`.
- **Live 3D:** `GET /api/live_pose` (also the settings in effect, and `pose3d.src`: 2 = both cameras, 1 = one camera, 0 = held), and `POST /api/live_pose/settings` `{"enabled": false}`.
- **Pose settings:** `GET /api/pose_settings` (values, defaults, schema), `POST /api/pose_settings` `{"settings": {...}}`, `POST /api/pose_settings/reset`, `POST /api/pose/reprocess_all`.
- **Playback**, all under `/api/playback/<take id>/`:
  - `summary`: what the take holds, its clips' start times, heart rate, room, events and the 3D scene;
  - `pose3d.bin`: the 3D skeleton, binary;
  - `pressure_index.bin`: the time of each mat frame;
  - `file/<name>`: `pressure.bin` and the clips, with HTTP Range;
  - `prediction?id=<run>/[fold_<x>/]predictions/<take id>.bin`: a trained model's skeleton for the take, from `../../ml/runs`. The summary lists them; playback's **Model** picker shows one in violet, beside the camera skeleton (**Side by side**, the default) or over it (**Overlay**), with its error at the playhead and an error lane on the timeline (see `ml/README.md`).
  - `prediction_posture?id=<same>`: that model's postures and movement events (`<take id>.posture.json` beside the predictions, from `python -m mat2pose.posture --run`). The take's own `posture.json` (from the camera skeleton) comes with the summary. Playback draws both as timeline lanes: `posture` and `model pos`.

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

It reads the clips named `<take id>_camA.mov` / `_camB.mov` in the take folder (or `--video-a` / `--video-b`) and writes `aligned_frames.csv` there, with each mat frame's sample time (`t_sample_ns`, from `pressure_time.csv`; arrival `t_ns` for a take without it) and the matching frame of each camera. Two taps (start and end) also correct for clock drift. It needs `ffprobe` (`brew install ffmpeg`).

## Sharing the processed data

`export_takes.py` copies every take's processed data into one folder, pseudonymized, ready to upload (for example as a private Hugging Face dataset):

```bash
.venv/bin/python export_takes.py --out ../../exports/takes --runs ../../ml/runs
cd ../../ml && .venv/bin/hf upload <hf-user>/mde-phygital-takes ../exports/takes . --repo-type dataset --exclude ".cache/*"
```

- **In:** per take, `take.json`, the mat frames and their times, the 2D and 3D skeletons, `cameras.json`, `mat.json`, temperature and humidity, mat status and events. With `--runs`, each ML run's config, log and metrics.
- **Out:** the videos, heart rate (`hr.csv` and the strap's details), `subjects.json` (heights and weights), `transfer_log.csv`, and anything else.
- **Pseudonyms:** each person becomes S01, S02, ... in order of their first take. Their real names are replaced everywhere, in folder names too, and phone names, clip names, IP addresses, device ids and the WHOOP serial are removed. The key is `sessions/pseudonyms.json`, which stays on this computer, so later exports keep the same pseudonyms. Add other spellings of a name under `aliases` (e.g. `"Kate": "Katherine"`) and any other text to remove under `redact`.
- **Checked:** the export re-reads everything it wrote and stops if any of that is left.
- **Disk space:** unchanged files are hard links, so the export takes almost no extra space. Run it again to refresh the folder.

## Files

| File | |
|---|---|
| `session_server.py` | The recorder: mat, heart rate, Record all / Stop all, HTTP API |
| `mat_ble.py` | The mat board over Bluetooth LE: scanning, the message format, frame decoding, commands |
| `mat_sd.py` | The board's SD card recordings (it records while nothing is connected live): `list`, `get --from/--to` over USB, `show`; `read_recording()` gives frames with UTC times |
| `mat_time.py` | When each mat frame was scanned: board clock + clock pings, or an approximate fit for older takes; writes `pressure_time.csv` (`python mat_time.py --all sessions` to redo) |
| `cameras.py` | The phones: discovery, Keychain passwords, slots, previews, record commands, simulated phones |
| `transfers.py` | Clip copies (Wi-Fi, or USB while plugged in): which clip, the queue, retries, take.json updates (no pymobiledevice3 here) |
| `ios_transfer_worker.py` | The part that talks to the phones (pymobiledevice3), run as a separate process in `.venv-ios` |
| `processing.py` | The 3D pose queue (after the copies, paused while recording) and the per-take stages the dashboard shows |
| `pose_worker.py`, `posekit.py` | 2D pose, AprilTag calibration and triangulation, run as a separate process in `.venv-pose` |
| `calibrate_camera.py` | Lens calibration of a phone from a board clip, into `calibration/` |
| `live.py`, `live_pose_worker.py`, `static/live.js` | Live 3D: the queue of preview frames, the MediaPipe worker (`.venv-pose`), the dashboard card |
| `playback.py`, `static/playback.js` | Playing back a take: its data and clips (with HTTP Range), the modal |
| `live_infer.py`, `live.html` | The Live page: mat frames to the mat model (`ml/mat2pose/stream.py`, `ml/.venv`), its posture and movements |
| `static/view3d.js` | The 3D view they all use (canvas, no libraries) |
| `static/theme.css`, `static/theme.js` | The light theme and the light / dark switch, shared by every page |
| `static/heatscale.js` | The mat colour scales, shared by every mat view (each has a light-theme version) |
| `matreg.py` | The optional mat registration (`calibration/mat.json`, or a take's own `mat.json`) |
| `export_takes.py` | The processed data of every take, pseudonymized, for sharing (no video, heart rate or body measurements) |
| `dashboard.html` | The dashboard page |
| `original_viewer.html` | The full mat viewer (`/viewer?bridge=1`) |
| `load_take.py`, `align_video.py` | Reading takes, lining up video |
| `MDE Capture.app`, `Stop MDE Capture.app` | Launchers. Their shell reads no file in this folder (macOS may block that in Downloads); the recorder reads `capture.local.sh` itself |
| `patch_cineremote_onebutton.py` | The alternative CineRemote-window setup |
| `requirements.txt`, `requirements-ios.txt`, `requirements-pose.txt` | The recorder's packages (`.venv`), Wi-Fi transfer's (`.venv-ios`), and 3D pose's (`.venv-pose`) |
| `models/`, `calibration/` | The pose models (downloaded by setup.sh) and lens calibrations (gitignored) |
| `capture.local.sh`, `cameras.local.json`, `mat_link.local.json`, `live_model.local.json` | This Mac's settings, including each phone's UDID and the mat link (gitignored) |

## Tests

```bash
cd tools/cineremote_sync
.venv/bin/python -B -m unittest discover -s tests -t .
```

The tests use simulated phones, a simulated mat and a fake Wi-Fi transfer worker; they never touch real phones, the serial port or Bluetooth.
