# 05 Empirical Data: Leva

Leva is a pressure mat under the bed sheet. A model turns its pressure image into a 3D skeleton, and from the
skeleton into postures and bed-exit alerts.

The data was collected in two parts:

- **Recorded takes** (2026-11-25 to 11-30): 25 takes with 14 people, 204 minutes. Each person lay, turned, sat
  up, sat at the edge, stood up and left the bed while the mat recorded at ~15 frames/s and two iPhones filmed.
  The cameras' 3D skeleton is the ground truth that the mat model was trained and scored against.
- **A live session** (2026-12-11): the finished system running on its own, mat only, with no cameras. The Live
  page detected and replayed 23 movements.

This folder keeps a synthesis, not the raw dump: one inventory of every take, three representative takes in
plain CSV, the live session's movements, the model's scores, the figures of the Empirical Summary, and six short
clips.

## Contents

| Path | What it is | Size |
|---|---|---|
| `dataset_inventory.csv` | One row per take (25): who (pseudonym), duration, frames, frame rate, timing quality, share of time lying, sitting and standing, and the movement events | 8 kB |
| `takes/` | Three representative takes, cleaned, as CSV: the mat pressure and the camera skeleton on the same frames, postures and movements | 35 MB |
| `live_movements_20261211/` | The 23 movements from the live session: the model's 3D skeleton, the mat pressure, and a trace of each | 13 MB |
| `model_results/` | How well the mat model does against the cameras, testing on people it never saw: joint error, postures, movements | 28 kB |
| `figures/` | The six figures of the Empirical Summary (PNG at 300 dpi, and SVG), and `fig01_frames.csv`, the four frames Figure 1 draws | 0.8 MB |
| `clips/` | Six interface clips (MP4) of the Live page's replays: the mat, its pressure and the model's skeleton | 129 MB |

## Coordinates and units

All 3D data is in the **mat frame**, in metres:

- The origin is the centre of the mat's top surface.
- **x** runs along the mat, from column 1 (the head end) to column 64.
- **z** points up, away from the bed.
- **y** = z × x, across the bed.

The mat's sensing area is 1.60 × 0.45 m, so its corners are at x = ±0.80 and y = ±0.225.
`live_movements_20261211/mat_frame.json` gives the transform from the camera world (AprilTag 1).

**Mat cells** are named `rRRcCC`: row 1–18 (the row the board drives first is row 1), column 1–64.

- Each value is the voltage, in mV, across the column's 4.7 kΩ pulldown. More pressure gives a higher voltage.
- Over Bluetooth the board sends cells under 20 mV as 0.
- A fold in the mat can short a row to a column, which reads ~3000 mV in a single cell. These are left in the
  data; `ml/mat2pose/clean.py` (in 04) removes them for training.

**Skeleton joints** are the 17 joints of MediaPipe Pose's body (head reduced to the nose): nose, shoulders,
elbows, wrists, hips, knees, ankles, heels and toes (`foot_index`), each as `<joint>_x/_y/_z`. Left and right are
the person's own.

**Time.**

- `t_s` is seconds since the take started, at the middle of the frame's scan.
- `t_unix` is the same instant as a Unix time.
- `time_quality` is `precise` when the board stamped the frame and the recorder pinged its clock (offset typically
  ±3–5 ms in these three takes). It is `approximate` when the timing was rebuilt from arrival times (the first 7
  takes, before the firmware stamped frames).

## `takes/`: three representative takes

| Folder | Person | Length | Mat frames | Movements | Why this take |
|---|---|---|---|---|---|
| `T0013_20261129_165206_S04` | S04 | 6.1 min | 5,618 | 148 | The longest take: many repetitions of every movement |
| `T0016_20261130_135321_S05` | S05 | 3.3 min | 2,993 | 61 | Includes failed attempts to rise and to sit up |
| `T0024_20261130_173910_S12` | S12 | 2.6 min | 2,349 | 28 | A short take with a bit of everything. It is also the raw sample payload in `04/sample_payload`, so the same take can be seen in the interface |

All three have precise mat timing, a fitted mat registration, and lying, sitting and standing in similar shares
(34–47% lying, 12–27% sitting, 29–33% standing). Each folder holds:

| File | One row per | Columns |
|---|---|---|
| `mat_frames.csv` | mat frame | `frame, t_s, t_unix, time_quality, board_seq` (the board's frame counter; gaps are frames it skipped), `on_bed` (1 when someone is on the bed: the contact gate), `mat_load_mv` (summed pressure), then the 1,152 cells `r01c01 … r18c64` |
| `skeleton_3d.csv` | mat frame (same rows) | `frame, t_s, posture, n_joints`, then the 17 joints × x, y, z. This is the **camera** skeleton (two iPhones, MediaPipe, triangulated), interpolated to the mat frame's time. It is empty where the cameras had no joint within 90 ms. |
| `postures.csv` | posture bout | `start_s, end_s, posture`: back, stomach, left side, right side, reclined, sitting in bed, sitting at edge, standing |
| `movements.csv` | movement | `type, t_s, end_s, duration_s, from, to, hands, details`. Types: sit_up, edge_sit, stand_up, exit, return, sit_down, lie_down, turn, rise_attempt, sit_up_attempt. `details` is JSON (e.g. peak trunk speed, forward lean). |
| `take.json`, `mat.json` | — | The take's manifest (pseudonymized) and the mat's registration in the camera world |

Postures and movements in `takes/` are computed from the camera skeleton (`ml/mat2pose/posture.py`). They are
geometric definitions, not hand labels.

## `live_movements_20261211/`: the system on its own

On 2026-12-11 the recorder's Live page ran the trained model on the mat with no cameras and caught 23 movements in
about 10 minutes (13:06–13:16): rising attempts, sitting up, leaving the bed, sitting back down, lying down and
turning. Where one action fired several labels at once (e.g. sit up → edge sit → stand up → exit), they were
merged into one movement; `merged` lists what was combined.

- `movements.csv` has one row per movement: `id, type, title, detail, alert` (1 = an alert a carer would want:
  standing up, leaving the bed, trying to stand), `merged`, the event and clip times, the frame counts, the
  `folder`, and `clip` (the matching video in `../clips/`, where there is one).
- `movements/<time>_<type>_id<N>/` holds:
  - `skeleton_3d.csv`: per mat frame, the posture, contact, load, trunk angle, hip height and the **model's**
    skeleton (17 joints × x, y, z, mat frame). The model has no skeleton while nobody is on the mat.
  - `mat_pressure.csv`: the 1,152 cells per frame.
  - `trace.csv`: the trunk angle, hip height, mat load, and hands and forearms on the mattress over the replay.
  - `replay.json`: the movement's measurements as the Live page shows them.
- `session/timeline_skeleton_3d.csv` merges all the replays into one timeline (3,136 frames). `session/segments.csv`
  lists the stretches of continuous replay.

## `model_results/`: how good is the mat's skeleton, posture and movement detection?

The voxel mat2pose model was trained with leave-one-subject-out folds: train on 13 people, test on the 14th, and
repeat for all 14. That gives 126,750 test frames in total: every frame where someone touches the mat and the cameras have the skeleton.

| Metric | Mean over the 14 people | Range | Mean-pose baseline |
|---|---|---|---|
| MPJPE, mean joint error | 158 mm (frame-weighted 145 mm) | 120–210 mm | 377 mm |
| PA-MPJPE, after aligning scale and rotation | 106 mm | 84–144 mm | — |
| Joints within 100 mm (PCK@100) | 40% | 25–56% | — |
| Joints within 150 mm (PCK@150) | 60% | 44–74% | — |

- `loso_by_subject.csv` has one row per held-out person. `err_tag1_x/y/z_mm` is the error along each axis of the
  camera world (AprilTag 1).
- `loso_per_joint_mm.csv` gives the error per joint and person. The hips are best (~90 mm), then the shoulders
  and knees; the wrists and feet are worst (190–240 mm).
- `live_model_training_curve.csv` is the training curve of the model the Live page uses. That model was trained on
  all 23 usable takes, with a best validation error of 111 mm at epoch 17 of 23. It is
  `04/source/ml/runs/20261202-055044_all_takes_voxel_20261202`.

**Postures and movements.** The same 14 held-out runs were scored on 2026-12-12 with the archived code
(`python -m mat2pose.posture --no-write --run <folder of the 14 runs>`). This compares the postures and movements
computed from the model's skeleton with those computed from the cameras' skeleton.

| File | What it holds |
|---|---|
| `posture_agreement.csv` | Per camera posture: frames, how often the mat gives the same posture, and what it is most often mistaken for. Over all 134,942 frames the labels agree **81.7%** of the time: lying on the back 90%, sitting at the edge 84%, standing 82%, lying on the stomach 19%. |
| `posture_confusion.csv` | The full 8 × 8 table: rows are the camera's posture, columns the mat's, in % of the row. |
| `movement_detection.csv` | Per movement: events the cameras saw, how many the mat also found, and extra mat-only events. It also gives timing and agreement for the matched pairs: the median difference, with the median absolute difference in bars, and how often the hands, side or posture agree. Sitting up: 425 of 456 found (93%). Standing up: 381 of 430 (89%). Sitting down: 379 of 414 (92%). Turns: 70 of 132 (53%). |
| `standup_hands.csv` | Hands used at stand-ups: rows are the cameras' call, columns the mat's (counts). |

These counts differ slightly from the table in `04/source/ml/README.md`, which was scored on 2026-12-01 before the
last changes to the event rules. For example, the README has stand-ups 386 of 440 and lying on the stomach 3%. The
files here are the current code's numbers.

## `figures/`

The figures of the Empirical Summary (`STU1231_F26_P3_Sec1_Leva_05_EmpiricalSummary.pdf`), each as a 300 dpi PNG
and an SVG:

| Figure | Shows | Data |
|---|---|---|
| `fig01_mat_vs_skeleton` | Four postures seen from above: the mat's pressure with the cameras' skeleton on top. Each is the frame of that posture the cameras reconstructed most cleanly (S04, S07, S08) | `figures/fig01_frames.csv`: the four frames, cut from takes T0013 (in `takes/`), T0018, T0019 and T0008 |
| `fig02_posture_agreement` | How often the mat gives the cameras' posture, per posture | `model_results/posture_agreement.csv` |
| `fig03_movements_found` | Share of camera-seen movements the mat also found | `model_results/movement_detection.csv` |
| `fig04_joint_error` | Joint error per held-out person against the mean-pose baseline, and per joint | `model_results/loso_by_subject.csv`, `loso_per_joint_mm.csv` |
| `fig05_standup_trace` | One stand-up split into forward lean and rise: trunk tilt, hip height and mat load | `takes/T0013_20261129_165206_S04` |
| `fig06_live_page` | A frame of the Live page during the 2026-12-11 session | `clips/03_left_the_bed_full_sequence_id207.mp4` |

## `clips/`: the interface in action

These are H.264 MP4s, 1920 × 1080 at 30 fps, 7–10 s each, in real time. Each is the Live page's own 3D replay
view, rendered frame by frame: the mat with its pressure and the model's skeleton (violet). A title bar shows the
movement, its measurements, the time relative to the event, and the time of day. They contain no camera video of
anyone.

| Clip | Movement (id in `movements.csv`) |
|---|---|
| `01_tried_to_stand_id193.mp4` | Tried to stand: hips lifted, the load dropped, then came back (alert) |
| `02_stood_up_id224.mp4` | Stood up: 0.5 s lean, 36° forward, pushed with both hands (alert) |
| `03_left_the_bed_full_sequence_id207.mp4` | Sat up → to the edge → stood up → left the bed (alert) |
| `04_sat_back_down_id216.mp4` | Sat back down after 70 s standing, lowered with both hands |
| `05_lay_down_id199.mp4` | Lay down in 1.1 s |
| `06_turned_stomach_to_back_id200.mp4` | Turned from lying on the stomach to lying on the back |

## Privacy and what is not here

- **Pseudonyms.** People are S01–S14, numbered in order of their first take. Their names are replaced everywhere,
  including folder names. Phone names, IP addresses, device ids and clip names are removed. The key stays on the
  recording computer and is not in this archive. Every file here was checked for names, device ids, IP addresses,
  e-mail addresses and local paths (`export_takes.py`'s check, in 04).
- **Left out on purpose:**
  - The iPhone videos (faces).
  - Heart rate (health data).
  - Heights and weights.
  - The per-camera 2D keypoints.
  - The other 22 takes, which are summarised in `dataset_inventory.csv`. The full pseudonymized export (all 25
    takes, ~1.2 GB) can be made with `tools/cineremote_sync/export_takes.py`.

## How it was built

- `takes/` comes from `04/archive_tools/build_take_dataset.py`, run on a pseudonymized `export_takes.py` export.
  It converts the camera skeleton from AprilTag 1's frame into the mat frame using each take's `mat.json`.
- `live_movements_20261211/` comes from `04/source/tools/cineremote_sync/export_live_replays.py` (snapshot, then
  export), with the duplicate labels merged and the video columns replaced by links to `clips/`.
- `dataset_inventory.csv` and the joint-error files in `model_results/` were read from the takes and from the ML
  runs' `metrics.json` files.
- The posture and movement files in `model_results/` were made by `04/archive_tools/score_to_csv.py` from the
  scorer's printout.
- `figures/` comes from `04/archive_tools/make_figures.py --data 05_Empirical_Data --out figures`. Figure 1's
  frames were chosen by scoring every frame of each posture in 17 takes (steady joints, bone lengths close to that
  person's own, the skeleton over the pressure), then checked by eye; `--fig01-takes` cuts `fig01_frames.csv` again
  from full take folders.
