# Leva: Project 3 archive

STU 1231 · Fall 2026 · Project 3 · Section 1 · Team Leva

Leva is a fabric pressure mat that lies on the mattress under a waterproof cover. It reads 1,152 pressure cells about
15 times a second. A model turns each pressure image into a 3D skeleton, and the skeleton into a posture and
bed-exit movements, with no camera in the room. This archive holds what is needed to rebuild it and check our
results:

- the circuit board and its power specification
- the firmware, recorder and model code
- a curated sample of the data and the model's scores
- the bill of materials

**Links**

- **Source code:** https://github.com/smonzon14/MDE-Phygital (commit `a5c203f`, branch `main`). The snapshot
  in `04_Code_Calibration/source` holds the same code, so the archive also works on its own.
- **No hosted website.** The interface runs locally from `04_Code_Calibration`:
  - the recorder dashboard
  - the **Live** page, which shows the mat's skeleton, posture and alerts

  `04_Code_Calibration/sample_payload` holds a real take and live-session data, so it runs without the mat.
- **Empirical Summary:** `STU1231_F26_P3_Sec1_Leva_05_EmpiricalSummary.pdf`, submitted alongside this archive.

## System overview

The signal runs in a straight line from the bed to the screen.

1. **Mat.** Three fabric layers form an 18 × 64 grid of 2.5 cm cells over 160 × 45 cm:
   - silver "zebra" stripes for the 18 rows, running the length of the mat
   - a piezoresistive fabric
   - zebra stripes for the 64 columns, running across it

   Pressure lowers the resistance where a row crosses a column.
2. **Controller board** (`pcb_18x64_jst`, rev A-JST). An ESP32-S3 drives one row at a time through three 74HC595
   shift registers and reads the columns through four CD74HC4067 multiplexers, four columns at once. Each cell is
   the average of 4 ADC readings. A full scan takes about 66 ms: 15.4 frames/s on the bench, and a median of
   15.3 over the 25 recorded takes.
3. **Links.** Frames stream over USB or Bluetooth LE (`BedMat-XXXX`), each stamped with the board's own clock.
   When no computer is receiving live frames, the board records to its microSD card instead. Its files are named
   from the real-time clock.
4. **Recorder** (MDE Capture, a Mac app). It records under one take ID:
   - the mat
   - two iPhones running Blackmagic Camera
   - the room's temperature and humidity (BME280)
   - optionally, a heart-rate strap
5. **Ground truth.** MediaPipe Pose finds the body in each video. AprilTags locate both cameras, and the two views
   triangulate into a 3D skeleton. This camera skeleton is only for training and scoring; Leva itself uses no camera.
6. **Model** (`ml/mat2pose`, voxel network). It takes 13 frames of pressure (about 0.8 s) and outputs 17 body joints
   in 3D. Rules turn the skeleton into one of eight postures and into movement events: sitting up, standing up,
   leaving the bed, sitting down, lying down, turns and attempts.
7. **Live page.** It runs the model on every frame, under 2 ms of computing per frame and about 0.3 s behind the
   mat. It raises an alert for standing up, leaving the bed and trying to stand, and keeps a replay of each
   movement.

## What is in this archive

| Folder | Contents |
|---|---|
| `01_Media_HiRes/` | Hero renders at 300 dpi and 8–12 photos of the prototype and the process. |
| `02_CAD_Enclosure/` | The controller case as a top-level STEP assembly, and an annotated exploded drawing (PDF). The board's own 3D model is `pcb_18x64_jst/bed.step` in the repository. |
| `03_Electronics_Power/` | Contents:<br>• the annotated schematic (PDF)<br>• PCB layout renders and copper plots<br>• fabrication files (Gerbers, JLCPCB assembly BOM and placement)<br>• design-rule and electrical-rule check reports<br>• the pin-by-pin mat harness map<br>• the power specification (PDF) and power budget (XLSX)<br>• the KiCad source |
| `04_Code_Calibration/` | Contents:<br>• the repository snapshot: firmware, recorder and Live page, model code with the trained model the Live page uses, and the heartbeat feasibility study<br>• a sample payload<br>• the calibration table<br>• `.env.example`<br>• the scripts that built this archive |
| `05_Empirical_Data/` | Contents:<br>• an inventory of all 25 takes<br>• three representative takes as CSV (mat pressure plus camera skeleton on the same frames)<br>• the 23 movements of the 2026-12-11 live session<br>• the model's scores on held-out people<br>• the summary's figures<br>• six interface clips (MP4) |
| `06_BOM/` | Every purchase with supplier, link and price paid (XLSX and CSV). Also a DigiKey cart for building the board by hand. |

Each folder has its own `README.md` with the details.

## Setup notes

**See it run without hardware.** On a Mac with Python 3.12 or newer, run:

```bash
cd 04_Code_Calibration/source/tools/cineremote_sync
./setup.sh --no-wifi-transfer --no-pose && ../../ml/setup.sh
.venv/bin/python session_server.py --demo --no-transfer --no-pose \
    --output ../../../sample_payload/sessions --http-port 8765
```

Then open http://127.0.0.1:8765/ for the dashboard, where take `T0024` plays back from Recent takes. Open
http://127.0.0.1:8765/live for the Live page. `04_Code_Calibration/README.md` has the details.

**Build one.**

1. Order the board from `03_Electronics_Power/pcb_layout/fabrication/`. Use the Gerber zip; for factory assembly,
   add the two JLCPCB files. Choose 2 layers, 1.6 mm FR-4, 1 oz copper and tented vias.
2. Solder by hand J5, SW1/SW2 and the two 47 µF capacitors (C20/C21).
3. Cut the fabric layers and crimp the 82 JST-XH leads to `03_Electronics_Power/mat_wiring/mat_harness_pinout.csv`.
   Quantities are in `06_BOM`.
4. Flash the firmware: `cd 04_Code_Calibration/source/firmware/mat18x64 && pio run -e pcb -t upload`.
5. Run the recorder without `--demo`, and on the dashboard's mat card choose **USB** or **Bluetooth**.

**Record and train.**

1. Calibrate the AprilTag size first: the black square, in `calibration/tags.json`.
2. Press **Record all** on the dashboard. The phones' clips are copied in and processed into a 3D skeleton.
3. Train and score the model from `04_Code_Calibration/source/ml`:

   ```bash
   .venv/bin/python -m mat2pose.train --cv subject    # leave-one-person-out, every fold
   .venv/bin/python -m mat2pose.train --all           # the model to deploy: every take trains
   .venv/bin/python -m mat2pose.evaluate runs/<run>/model.pt
   ```

   The Live page starts `python -m mat2pose.stream --model runs/<run>/model.pt` by itself.

## Technical appendix

### Electronics

The board is 126 × 92 mm with 2 layers, assembled by JLCPCB and received 2026-11-25. The mat's harness plugs into
21 JST-XH headers.

- **MCU.** ESP32-S3-WROOM-1-N16R2 (16 MB flash, 2 MB PSRAM), with the antenna flush to the top edge.
- **Row drive.** 3 × 74HC595 through 220 Ω arrays, about 270 Ω with the driver's own resistance. That limits a row
  to about 12 mA.
- **Column sense.** 4 × CD74HC4067 into ADC1 (IO4–IO7). Each column has a 4.7 kΩ pulldown, so it carries under
  1 mA. A 100 pF C0G capacitor at each ADC pin (C22–C25) gives a time constant of about 0.5 µs, well inside the
  multiplexer's 20 µs settle.
- **Other parts:**
  - an RV-3032 real-time clock with a CR1220 backup cell
  - a microSD slot (4-bit SDMMC)
  - a socket for a BME280 breakout
  - a status LED: solid when powered, one blink at boot, a flash when a take starts or stops
- **Checks.** ERC: 0 errors, 0 warnings. DRC: 0 errors, 0 unconnected, 0 schematic-parity issues. The three DRC
  warnings that remain are expected; they are explained in `03_Electronics_Power/README.md`.

### Power integrity

Leva is tethered: it runs from USB-C at 5 V, so the risks are brownouts and noise, not battery life. The power
path is:

1. USB-C input with 5.1 kΩ CC resistors
2. a 0.5 A PTC fuse
3. USBLC6 ESD protection on the data lines
4. an XC6220 3.3 V / 1 A LDO
5. a net tie that splits the 3.3 V output into two rails:
   - `+3V3` for the module, microSD and clock
   - `+3.3VA` for the shift registers and multiplexers only

**Trace widths** follow IPC-2221 for a 10 °C rise on 1 oz copper: 0.2 mm ≈ 0.7 A, 0.4 mm ≈ 1.2 A and
0.6 mm ≈ 1.6 A. Each is well above its net's load.

**Ground** is poured on both layers and tied with 230 stitching vias.

**Load and heat.** The supply current is estimated part by part from the schematic and the datasheets; it has not
been measured. The board draws about 80 mA (0.4 W from USB) whether it streams over Bluetooth or USB or logs to the
SD card, and at most about 120 mA. The ESP32-S3 is four-fifths of that; driving the mat costs about 1.5 mA,
calculated from the recorded column voltages. At 120 mA the regulator's junction reaches about 64 °C, against its
125 °C limit. The firmware has no Wi-Fi mode. One would draw an estimated 150–190 mA (about 88 °C), so the current
SOT-25 regulator would still do; it reaches its limit at about 0.31 A sustained.

**Radio noise.** Bluetooth's current bursts corrupted the readings: about 31 cells per frame while advertising at
+9 dBm, and about 120 with a viewer connected. Three changes bring this back down:
- transmitting at −12 dBm
- not advertising while USB reads the frames
- the 100 pF capacitors at the ADC pins

The estimate, with every datasheet figure, source and assumption, is in
`03_Electronics_Power/power/power_budget.xlsx`. Its yellow "Measured" column takes a USB power-meter reading, which
then replaces the estimate in the thermal check. The full analysis is in
`03_Electronics_Power/power/power_specification.pdf`.

### Mechanical durability

We have not yet run compression-cycling, cleaning or material-safety tests. The fabric layers lie under a
waterproof mattress protector, so a person never touches the electrodes.

A fold in the fabric can short a row to a column. That cell then reads about 3,000 mV for a median of 2 frames,
in 4–9% of frames. These shorts are detected and masked before the model sees them.

### Firmware

`firmware/mat18x64` is a PlatformIO project (Arduino, C++).

- **Frames.** Each frame carries the 1,152 cell voltages in mV with the board's frame number, clock and scan
  time. Every second a status line (`I`) reports the scan time, skipped frames, the clock and the SD card. Room
  temperature and humidity come on their own lines about every 2 s.
- **Offline logging.** It writes 35 kB/s to the card, about 125 MB an hour, in hourly files. A 56-frame RAM
  buffer (about 3.7 s) rides through card pauses; the longest measured was 0.68 s.
- **Protocol.** The USB protocol and the command list are in its README.

### Data format and timing

- **Take folders.** Each take is a folder named by its ID, such as `T0024_20261130_173910`. It holds:
  - the raw mat frames (`pressure.bin`) and their sample times (`pressure_time.csv`)
  - the manifest (`take.json`)
  - events, room data and device status
  - after processing, the 3D skeleton

  Every file is described in `04_Code_Calibration/source/docs/session_format.md`. The archived takes in
  `05_Empirical_Data/takes` are the same data as plain CSV.
- **Timing.** The board stamps every frame, and the recorder pings the board's clock once a second. That places
  each frame on the take clock to a median of ±11 ms (3–127 ms) over the 18 takes with board timing. The 7 earlier
  takes have rebuilt, approximate timing.
- **Camera scale.** It depends on the AprilTag's black square (181 mm). An earlier setting of 140.8 mm had shrunk
  all 3D data to 0.778×. It was corrected on 2026-11-29 and every take was reprocessed.

### Model

`ml/mat2pose` learns pressure → 3D skeleton, with the camera skeleton as the label, following Intelligent Carpet
(Luo et al., CVPR 2021). The network works in four steps:

1. A 2D encoder reads the window of pressure frames, together with a mask of suspected fold shorts.
2. A 3D grid of voxels in and around the bed samples those features.
3. The network predicts a heatmap for each joint over that grid.
4. Each joint is the heatmap-weighted average position.

The target pose is 4 frames before the end of the 13-frame window. Data is always split by person, never by frame,
so near-identical neighbouring frames can't leak into the test set.

- **Contact gate.** The model only runs while someone touches the mat: at least 20 cells and 8,000 mV above the
  empty bed. With blankets alone, the empty bed reaches at most 16 cells and 6,000 mV.
- **Postures.** These come from the skeleton:
  - lying: trunk under 20°
  - upright: trunk at 60° or more
  - standing: hips 20 cm or more above the mattress
  - sitting at the edge: an ankle 15 cm or more below the mattress

  These thresholds sit in gaps in the camera data.
- **Speed.** 1.7 ms per frame.

### Results, in brief

The model was tested on each of the 14 people after training on the other 13. All results are from
`05_Empirical_Data/model_results`.

| Result | Value |
|---|---|
| Posture agreement with the cameras | **81.7%** of 134,942 frames: back 90%, sitting at the edge 84%, standing 82%, stomach 19% |
| Sit-ups found | **93%** (425 of 456), duration within 0.52 s (median) |
| Stand-ups found | **89%** (381 of 430), lean phase within 0.13 s (median) |
| Mean joint error | **158 mm** (range 120–210 mm across people), against 377 mm for always guessing the average pose |
| Live session, 2026-12-11, mat only | 23 movements in about 10 minutes, 8 of them bed-exit alerts. Not scored, because there were no cameras. |

The Empirical Summary discusses these, with figures.

### Bill of materials

The team spent **$585.33** on purchases, from its finances sheet.

| Group | Full price |
|---|---|
| Final system | $506.32 |
| Tools | $32.93 |
| Breadboard prototype | $46.08 |

Of that, $50.54 was paid with Amazon rewards, so the team's **out-of-pocket cost was $534.79**.

The largest items:

| Item | Cost | What it covers |
|---|---|---|
| JLCPCB board order | $196.17 | 2 assembled boards, 3 bare spares, shipping and taxes |
| Faraday Fiber fabrics | $145.50 | Zebra fabric 2 m², piezoresistive fabric 3 m², shipping |

Building the board by hand from DigiKey parts would cost $31.49 in parts. Details are in `06_BOM`.

### Privacy

- **Pseudonyms.** Participants are S01–S14 everywhere in this archive. The key to their names is not included.
- **Left out:**
  - camera video of people
  - heart rate
  - heights and weights
- **No credentials.** Phone passwords go to the macOS Keychain, and `.env.example` holds placeholders only.

### Open items

1. Measure the board's supply current in each mode, to check the estimate of about 80 mA. Repeat the radio-noise
   test on the PCB; it was done on the breadboard.
2. Run durability tests: compression cycling, washing or wiping the cover, and the fabric's wear.
3. Calibrate force with known weights, so loads are in newtons rather than relative millivolts.
4. Collect more side-lying, stomach-lying, turn and rise-attempt examples. Lying on the stomach agrees only 19% of
   the time, and only 4 rise attempts were on the mat.
5. Score a live session against cameras.
