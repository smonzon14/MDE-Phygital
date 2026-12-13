# mat2pose: 3D skeleton from the bed mat

Train and test models that take the mat's pressure frames (18 × 64) and output a 3D skeleton, using the takes MDE Capture records (`tools/cineremote_sync`): mat frames with board timing, and a 3D skeleton triangulated from the two iPhones. The approach follows MIT's Intelligent Carpet (Luo et al., CVPR 2021): camera pose is the label, pressure alone is the input.

## Setup

```sh
cd ml
./setup.sh          # ml/.venv: numpy + PyTorch (Apple GPU via MPS)
.venv/bin/python -m unittest discover -s tests
```

## Use

```sh
.venv/bin/python -m mat2pose.inventory                         # how much paired data, per take and subject
.venv/bin/python -m mat2pose.train                              # configs/baseline.json (voxel); last ~20% of takes = test
.venv/bin/python -m mat2pose.train --split subject --test Ana   # hold out a person
.venv/bin/python -m mat2pose.train --cv subject                 # leave-one-subject-out, every fold
.venv/bin/python -m mat2pose.train --all                        # the model to use: every take trains, no test set
.venv/bin/python -m mat2pose.train --cv subject --config configs/cnn.json   # the CNN, the default until 2026-12-02
.venv/bin/python -m mat2pose.train --cv subject --set 'data.mat_align={}'   # each take's mat, aligned in the bed plane
.venv/bin/python -m mat2pose.train --cv subject --set train.support_weight=0.1 \
    --set 'train.joint_weights={"left_wrist":2,"right_wrist":2}'   # hand-contact output, wrists weighted x2
.venv/bin/python -m mat2pose.train --set augment.fold_short.p=0.3 --set train.epochs=60
.venv/bin/python -m mat2pose.evaluate runs/<run>/model.pt --predictions preds.csv
```

Each run writes `runs/<time>_<name>/` (gitignored): the config as used, `model.pt`, `metrics.json` and `log.txt`. Test metrics always sit next to the **mean-pose baseline**: always predicting the average training pose. A model that doesn't clearly beat it has learned nothing.

## Watching a model next to the cameras

Every run writes its predictions for the takes it was tested on, in `runs/<run>/[fold_<x>/]predictions/`. For a model trained earlier, `python -m mat2pose.evaluate runs/<run>/model.pt --playback` writes them.

Open the take on the dashboard (**▶** in Recent takes) and pick the run under **Model**, top right. The held-out run is picked by default; "trained on this take" marks a run that saw the take during training.
- **3D view:** **Side by side** (the default) shows the cameras' skeleton and the model's (violet) in two views that turn and zoom together; the video columns shrink to the clips' width to make room. **Overlay** draws the model's skeleton over the cameras' in one view. The choice is remembered in the browser.
- **Readout:** the bottom-right corner shows the error at the playhead and over the whole take.
- **Timeline:** the `error` lane shows the error per moment (height and colour: green under 10 cm, amber under 20 cm, red above), so the moments the model gets wrong are easy to find. Hovering over the timeline shows the error at that time. The timeline has only the posture and error lanes; hovering also says how complete the camera skeleton is and where the mat skipped frames.
- **Synced:** the videos and the mat play alongside, on the same clock.

`python -m mat2pose.train --cv take` holds each take out once, so every take gets a held-out prediction to watch.

## Live, on the recorder's Live page

`python -m mat2pose.stream --model runs/<run>/model.pt` is the live version of the above: the recorder (tools/cineremote_sync/live_infer.py) starts it and feeds it every mat frame; it answers with the model's skeleton for each frame (the same predictions as `evaluate.py`: same input encoding, contact gate and bridging of skipped frames), its posture and the movement events, as JSON lines. See the Live page in tools/cineremote_sync/README.md. A model trained in a `tag:<id>` frame needs a mat registration measured from that tag; a `mat` frame model works with any.

## Postures and movement events

`mat2pose.posture` turns a skeleton into what the person was doing, with no labelled data: every label is a geometric definition, measured in the take's fitted mat frame.

```bash
.venv/bin/python -m mat2pose.posture                  # camera skeletons -> <take>/posture.json, a table per take
.venv/bin/python -m mat2pose.posture --check          # where the data puts the thresholds; pressure footprint per posture
.venv/bin/python -m mat2pose.posture --run runs/<run> # also a model's skeletons, scored against the camera's labels
```

- **Postures:** from the trunk's angle above the mattress (lying under 20°, upright from 60°, reclined between), the hips' height (standing from 20 cm), and the lowest ankle (sitting at the edge when it is 15 cm below the mattress).
  - **Lying side:** from the torso's roll about its own axis, in 45° sectors: back, left side, right side, stomach. This is the convention of chest-worn sensors in sleep studies.
  - **Swapped sides:** the pose detector sometimes swaps left and right, which turns a back into a stomach. The nose is always in front of the chest, so when it is behind the chest the sides are taken as swapped (0–1% of frames per take; 6.6% for one person).
  - **Thresholds sit in the data's gaps:** on the 2026-11/12 takes, lying and upright form two clusters with a thin spread between 20° and 60° (fewest frames at 28°). With the trunk upright, the hips are within 6 cm of the mattress (sitting) or 30–56 cm above it (standing beside the bed), fewest at 16 cm. Sitting, the lowest ankle is 30–40 cm below the mattress in 90% of frames. `--check` re-measures these.
- **Events:**
  - turns between lying sides;
  - sit-ups: trunk from 20° to 60°, then on to sitting at the edge; peak trunk speed, whether the person rolled onto a side first, hands and forearms on the mattress;
  - partial sit-ups, and lie-downs;
  - bouts of sitting at the edge, with trunk sway;
  - stand-ups: anchored on the mat. A stand-up is any break in contact of at least 0.5 s while the person was sitting or reclined, with seat-off when the load falls under 20% of the sitting load. The skeleton splits the movement the way clinical sit-to-stand timing does: forward lean (onset to seat-off), then rise (seat-off to upright). Also the peak forward lean, the posture before, and the hands and forearms on the mattress around seat-off (see Arms below);
  - sit-downs: contact back after a stand-up, with how long the person stood and the posture they settled into. "Left the mat" is added when contact is gone for 3 s or more. Time off the mat after a stand-up runs evenly from 2 to 20 s in these takes, so no natural gap separates standing beside the bed from stepping away;
  - rise attempts: while sitting at the edge, the hips lift 5 cm or more AND the mat's load falls 30% or more, after a forward lean of at least 10°, then everything comes back. Also counted: the body leaves the mat briefly but the skeleton shows the hips never reached standing height. Only one of the two sensors agreeing makes it "possible". The clinical counterpart is the Tinetti balance item "attempts to arise".
- **Pressure check:** lying footprints spread about 39 cm along the mat and sitting at the edge about 18 cm, so the lying and sitting labels match what the mat sees. The mat is only 45 cm wide, so its footprint can't tell back from side-lying; checking those needs the video.
- **Measured on 2026-12-01:** the camera labels against those from the models' predicted skeletons, held-out people, 23 takes, 135k frames. The voxel model is in `tag:1`, the CNN is the step 1+2 run.

  | | CNN | voxel |
  |---|---|---|
  | posture, same label | 78.3% | 81.7% |
  | back / left side / right side / stomach | 91 / 46 / 25 / 10% | 90 / 69 / 55 / 3% |
  | sitting at the edge / in bed / standing | 82 / 32 / 79% | 84 / 70 / 82% |
  | sit-ups found (timing, median difference) | 418/461 (0.46 s) | 425/461 (0.52 s) |
  | stand-ups found (lean phase) | 389/440 (0.13 s) | 386/440 (0.13 s) |
  | hands at stand-ups, same of both / left / right / none | 67% | 68% |
  | hands / forearms at sit-ups, same | 63% / 70% | 59% / 69% |
  | sit-downs found (settled into the same posture) | 381/422 (80%) | 382/422 (84%) |
  | turns found (and to the same side) | 49/134 (96%) | 71/134 (93%) |
  | rise attempts found | 4/7, 34 extra | 4/7, 28 extra |

  - **Camera events over all 23 takes:** 477 sit-ups, 440 stand-ups, 425 sit-downs, 350 times off the mat for 3 s or more, 239 lie-downs, 138 turns, 15 rise attempts (4 more possible).
  - **Usable from the mat now:** back, left side, sitting at the edge, sitting in bed, sit-ups, lie-downs, stand-ups (timed by the mat itself), sitting back down, leaving the mat.
  - **Arms:** each arm is classified per frame, with no limit on how far from the body; sides are swapped back where the nose check says the pose detector swapped them.
    - A hand pushes when its wrist is at the mattress surface (from 20 cm below it to 7 cm above) and the forearm points into the bed at 40° or steeper.
    - A forearm is pressed into the mattress when the wrist and elbow are both at the surface and the forearm is flatter, as when propping on it or with the arm along the mattress in a roll.
    - Lower than 20 cm below the surface is an arm hanging off the side. Wrist heights while someone is on the bed tail off there, with under 0.5% of frames lower.
    - At seat-off, 96% of planted hands point down steeper than 45°, with the elbow 16–19 cm up.
    - An event reports `hands` and `forearms`, each both / left / right / none.
  - **What the cameras show:**
    - Stand-ups: hands both 276, left 54, right 34, none 76; forearms almost never.
    - Sit-ups: hands both 66, left 68, right 34, none 309; forearms left 121, right 11, both 8 (propping on the left elbow, which fits left-side lying being more common).
  - **What the model gets:** the voxel model's skeleton finds two-handed pushes (232 of 246) but calls most one-handed ones both (38 of 49 left, 23 of 32 right). So it can tell hands from no hands, not which hand yet. Its wrists are its least accurate joints (right 237 mm, left 191 mm, hips 88 mm). Part of the reason is the labels: both cameras see the right wrist in 46% of frames (left 62%, hips 98%).
  - **Not yet:** right side and stomach (few examples, and stomach is partly the cameras' left-right swaps), turns (half are missed), and attempts (few, unverified, and too many false alarms from a model's skeleton).
- **Playback:** the timeline gets a `posture` lane (the camera skeleton) and, for a model with a `<take>.posture.json` beside its predictions, a `model pos` lane. Ticks mark sit-ups and stand-ups (white), sitting back down (grey), rise attempts (red) and possible ones (amber). Hovering shows the posture and the event's measures.
  - Each 3D view also labels the current posture and how long it has lasted ("sitting at the edge for 4.2 s"). Below that are the events while they happen, and for 2.5 s after: the camera's in the camera view, the model's in the model view. In **Overlay** both appear in the one view, marked `cameras` and `model`. A stand-up's label appears from the onset of its forward lean.
  - Training and `evaluate --playback` write a model's posture labels beside its predictions (`<take>.posture.json`). For runs made before that, run `python -m mat2pose.posture --run runs/<run>`; until then the model view says it has none.

Metrics are in millimetres:
- `mpjpe_mm`: mean joint position error (Intelligent Carpet reports this, under 10 cm).
- `pa_mpjpe_mm`: the same after aligning each frame by rotation, translation and scale, so it measures pose shape only.
- `pck@50/100/150mm`: the share of joints within that distance.
- `per_axis_mm`, `per_joint_mm`.

## Data

- **Which takes:** every take folder directly in the recorder's `sessions/` (not `sessions/backup`) that has a 3D skeleton. `--sessions`, `--takes` and `--exclude` change that.
- **Subject:** who was on the mat comes from `take.json` `subject`. Set it on the dashboard: the Subject box beside Record all for new takes, or **+ subject** under a take in Recent takes for past ones. Splits by subject need every take labelled.
- **Height and weight:** `subjects.json` in the sessions folder, keyed by the same names (case and spaces ignored): `{"Sam": {"height_cm": 172, "weight_kg": 68}}`. It is personal data, so it lives with the takes (`sessions/` is not in git). `mat2pose.inventory` shows who has them. Only used when `model.body` asks for them.
- **Pairing:** a frame's 18 rows are read one after another over about 65 ms. So each mat frame is paired with the skeleton at the middle of its scan, `t_sample_ns + scan_ns / 2` from `pressure_time.csv`, interpolated from the 24 fps skeleton.
  - A joint is missing (weight 0) where either neighbouring skeleton frame lacks it.
  - Label weights follow how the joint was placed: two cameras 1.0, one camera 0.5, interpolated 0.25.
  - **Partial skeletons:** validation, test and the reported metrics use frames where the camera skeleton has at least `data.min_joint_fraction` of the joints (default 0.8, 14 of 17). Training can take more: `data.train_min_joint_fraction` (default 0.3; null = the same 0.8) keeps frames with a partial skeleton, and the loss learns from the joints they have. About 8% of on-mat frames are partial, mostly with the far-side leg out of view.
    - With the CNN at 0.3 over the 14-person leave-one-out (2026-11-30): no change on full-skeleton frames (152.9 vs 152.6 mm) and worse on the partial frames themselves (183 to 193 mm), so `configs/cnn.json` keeps it off.
    - The voxel default has it on because that is the configuration measured best on posture labels (see Model). Right side and sitting in bed, the postures the cameras most often see only partly, depend on it most.
  - Takes recorded before board timing have approximate mat times (±15 ms frame to frame, ±40 ms overall over Bluetooth). That is small next to how fast a lying body moves, but `time_jitter` can train for it.
- **Windows:** M consecutive frames (`data.window`, default 13, about 0.8 s), never across a gap where the board skipped frames. Short skips are bridged first: `data.bridge_frames` (default 2, from 2026-11-30) fills a skip of up to that many frames with copies of the frame before (what `frame_drop` trains on), so windows span it. 80% of skips are one frame and 17% two; without bridging about 9% of on-mat frames had no usable window, with it under 1%. `data.target` sets which frame's pose is the target:
  - a number k (default 4): the frame k frames before the end of the window, so k frames of future and the rest past. The default is 8 frames before the target and 4 after (about 0.5 s and 0.25 s);
  - `last`: causal, which is what a live bed-exit system can use (`--set data.window=9 --set data.target=last` was the default before 2026-11-30);
  - `center`: as much future as past.

  Measured on 2026-11-30 (leave-one-person-out, same frames): 4 frames of future brought the error from 169.5 to 167.1 mm. Most of the gain was while the hips move (179.5 to 173.7 mm, every person better), where the next quarter second tells the model which way the person is going. 8 frames of future gave nothing more (167.3 mm), and 3 more frames of past gave nothing either (170.8 mm with 12 past frames).
- **Coordinates:** joints must be in a frame every take shares, or absolute positions won't carry over between takes. `data.frame` picks it:
  - `tag:1` (the default): AprilTag 1 is the origin (x towards its right edge, y towards its top edge, z out of its face). Tag 1 stayed put relative to the mat while the other tags were rearranged between sessions, so every take that saw it shares this frame. Takes that never saw tag 1 are skipped.
    - Measured on 2026-11-27: testing on T0007, tag 1's frame gave 127 mm against 497 mm in the take's own world frame; testing on T0003, 136 mm against 673 mm.
  - `mat` / `auto`: the mat frame, from a registration (described below).
  - `world` behaviour (`auto` without a registration): the take's own tag world frame, which moved whenever the world tag did. `mat2pose.inventory` numbers the tag layouts, and training warns when takes from different layouts are mixed.
  - **Mat alignment** (`data.mat_align`, on top of `tag:1`; off by default): the mat slides a few centimetres under its cover between takes, and each take's fitted `mat.json` says where. Alignment moves each take within the bed plane only, by its fitted rotation, all of its fitted offset across the bed, and `along` (default 0.5) of its offset along the bed. Up and height stay the same for every take: those of the training takes' average mat, which is saved with the model so `evaluate` frames new takes the same way. Turn it on with `--set data.mat_align={}`, or `{"along": 1.0}` for the whole fitted offset. Measured on 2026-12-01 (14-person leave-one-out, CNN, same frames as the `tag:1` model):

    | frame | people mean | all frames | partial skeletons |
    |---|---|---|---|
    | `tag:1` | 166.1 mm | 152.6 mm | 193.5 mm |
    | `mat` (each take's own fit, height and tilt too) | 163.7 | 152.8 | 178.3 |
    | aligned, `along` 1.0 | 164.3 | 154.7 | 178.8 |
    | aligned, `along` 0.5 | **162.4** | **150.3** | **175.5** |

    - The `mat` frame fixed offsets across the bed but added 4–6 cm height offsets for some people (the fit's up and height come from how people stood and lay). Fixing up and height kept the first and removed the second.
    - Along the bed, about half of a fitted offset is real: the `tag:1` model's error follows the fitted offset with slope −0.5 and the full-shift model's with +0.5. With half, neither does. The half was measured on the same takes it was tested on.
    - **With the voxel model** (2026-12-01, 14 people, same frames; `along` 0.5, partial-skeleton training off):

      | | people mean | all frames | partial skeletons | posture agreement |
      |---|---|---|---|---|
      | CNN, `tag:1` | 166.1 mm | 152.6 mm | 193.5 mm | 78.3% |
      | voxel, `tag:1` | 158.1 | 145.2 | 184.7 | **81.7%** |
      | voxel, aligned | **154.7** | **144.1** | 186.3 | 80.9% |

      - Against the CNN, all 14 people are better (one only by 1 mm). Against voxel in `tag:1`, 8 are better and 6 worse (by 2–7 mm). The placement part of the error (the skeleton's centre) drops from 88 to 83 mm, and the posture part barely changes.
      - Posture labels got worse for right side (55% → 25%) and sitting in bed (70% → 50%). This run also had partial-skeleton training off and the `tag:1` voxel run had it on. Those are the two postures the cameras most often see only partly: only 59% and 30% of their frames have 80% of the joints, so training without partial skeletons drops the rest.
      - Partial skeletons on top of alignment (2026-12-02, with the arm settings below also on) didn't bring them back: right side 29%, sitting in bed 39%, posture agreement 81.0%, people mean 154.8 mm. So alignment stays off, and the default is voxel in `tag:1`.

  More on the mat frame, which depends on whether the mat's position is registered:
  - A registration is the take's own `mat.json` (in its folder), else `tools/cineremote_sync/calibration/mat.json`: the mat's corners relative to an AprilTag (see `matreg.py`). `python -m mat2pose.matfit --write` fits one per take from the pressure and the camera skeleton (below).
  - With a registration and `data.frame` `mat` or `auto`, joints are in the **mat frame**:
    - origin at the outer corner by cell r1c1;
    - x along the columns, y along the rows, z up;
    - metres.
  
    That frame follows the mat, wherever it lay in each take.
  - In any frame, a registered take gets the mirror and shift augmentations: they move the skeleton in mat coordinates and bring it back. Takes without a registration skip them.
  - **Fitted placement** (`mat2pose.matfit`, nothing measured yet): the mattress plane comes from people lying flat (all takes pooled), the bed's long axis from tag 1's x axis. Each take's mat pose (4 orientations, -10° to +5° rotation, 1 cm steps) is the one whose pressure images best match where the camera skeleton touches the mattress, over up to 300 frames. Fitting each half of a take separately gives the precision: about ±3 cm and ±3° on the 2026-11 takes. A tape-measured `mat.json` is better and is never overwritten.
- **Only while someone touches the mat:** once a person has fully left the mat, the pressure image holds nothing about their pose, so those frames are neither trained on, tested on, nor predicted (`data.contact`, `contact.py`). Two levels, each on the cells reading over 100 mV and the summed pressure (cells over 30 mV, each capped at 1,500 mV so a fold short can't count). **Touch**, the model's gate: at least 20 cells and 8,000 mV. With nobody on the bed, blankets light up at most 16 such cells and 6,000 mV (99th percentile over the 2026-11 takes). A hand on the mattress while standing beside the bed counts: the model's skeleton for it is a person standing there, turned the way the hand says. **On the bed**, for the movement events (stand-ups, exits, sit-downs): contact starts at a frame with at least 80 cells and 25,000 mV (a body, which touches never reach: up to 69 cells and 22,900 mV on the live page) and lasts while frames keep the touch level. When touches counted as someone on the bed, the live page logged false sit-down / stand-up / exit cycles for them; over the 23 takes this also matches the camera's stand-ups and sit-downs slightly better and finds 13 exits that touches had hidden. Both are measured above the empty bed's own reading: the per-cell minimum of the last 150 frames (~10 s) without contact, held while someone is on the bed and started afresh when they get up, and never taken from a frame that could be a body (25,000 mV or more). The mat keeps reading some pressure after people get up, and that creeps up over a session: on the live page it grew to 30-40 cells and 8,000-10,000 mV along the edge people sit on, with nobody on the bed, which kept contact and the skeleton on for 4 s after a stand-up. Now what a person leaves behind is the empty bed from then on, and a touch held perfectly still for 10 s (or a pillow) stops counting (numbers in `contact.py`). A window is used when any of its frames has a touch, so the model follows a person out for about half a second after the last touch: contact ends when the buttocks lift, and the hips are almost upright a median 0.33 s later. Metrics are over these windows; training logs how many were left out. Hovering over playback's timeline says "off the mat" in those stretches. `--set data.contact=null` turns the gate off.
- **Splits:** by take or by subject, never by frame. Neighbouring frames are near-copies, so a frame-level split would leak the test set into training. Validation is the last 10% of each training take.

## Cleanup and augmentation

What the mat does wrong, measured in the 2026-11-25 takes:

- **Fold shorts ("spikes"):** when the mat folds onto itself, a row conductor touches a column conductor, bypassing the fabric. That cell reads near the ADC ceiling: about 3.3 V × 4.7k / (4.7k + 270 Ω) ≈ 3.1 V, minus any contact resistance.
  - **How they stand out:** body pressure stays under about 1,000 mV (99.9th percentile, median about 120 mV), while these cells read 3,000–3,080 mV.
  - **How often and how long:** they appear in 4–9% of frames, usually one cell at a time, lasting 2 frames median, 8 at the 75th percentile, 157 at the longest.
  - **Their column:** at a spike's onset, the rest of its column drops to about 0 (median ratio 0.00, against 1.0 for random cells). While other rows are read, the shorted row is held low and drags the column down with it.
  - **Their row:** the rest of the row drops too (median 0.02). A plain short doesn't explain that one; the crease may lift that strip of mat.
  - **The practical consequence:** a spike makes its whole row and column unreliable, not just one cell.
- **Crosstalk:** a cell reads less when other cells on its column are pressed. Each pressed cell also connects the column to the rows held low, in parallel with the 4.7 kΩ pulldown, so readings aren't absolute.
  - **Not modelled yet.** The dashboard's Decouple mode solves this resistor network, which makes a decoupled input a natural option later.
  - The `conductance` transform is a per-cell step in that direction.

Cleanup is in `clean.py` and configured in the config's `clean` section. It's applied to every sample after augmentation:

| option | default | |
|---|---|---|
| `floor_mv` | 20 | zero below this; Bluetooth already zeroes cells under 20 mV, so USB and Bluetooth takes look alike |
| `spike_mv` | 1500 | a cell at or above this is a suspected short (between the two measured populations) |
| `spikes` | `keep` | `keep`: the model learns to ignore them, helped by the mask. Also `clip`, `zero`, `median` (3 × 3 median of the non-spike neighbours) |
| `spike_mask` | `lines` | an extra input channel per frame: 1 at suspects. `lines` also marks the spike's row and column; `cells` marks only the cell; `none` adds no channel |
| `transform` | `linear` | mV / saturation; also `sqrt`, `conductance` (V / (Vdd − V)) |

Augmentation is in `augment.py` and configured in the config's `augment` section. Each one runs with probability `p`; `p = 0` turns it off.

| name | p | what it simulates |
|---|---|---|
| `fold_short` | 0.15 | a short where the mat folds, from the circuit: one or two cells near the ceiling through a contact resistance of 0–400 Ω. The rest of the column is shunted to ground as the circuit predicts, and (70% of the time) the rest of the row drops, as observed. It lasts the whole window or starts/ends inside it |
| `gain`, `line_gain` | 0.5, 0.3 | sensitivity drift overall and per row/column |
| `noise` | 0.5 | Gaussian noise on pressed cells, plus rare one-frame blips |
| `dead_line` | 0.05 | a broken row or column trace |
| `frame_drop` | 0.1 | a frame the board skipped (Bluetooth) |
| `mirror` | 0 | needs a registration: reflect the pressure and the skeleton and swap left/right joints. `flips` picks from `ends` (head and foot ends swap, the exit side stays) and `sides` (the long sides swap). Off: it made the model worse (below) |
| `shift` | 0.5 | needs a registration: move by whole cells (up to 2 rows, 6 columns), with the skeleton moved by as many cell pitches (only shifts that push no pressure off the mat) |
| `time_jitter` | 0 | the target taken up to ±30 ms off (sync error) |

Shift and mirror, measured on 2026-11-30 (leave-one-person-out over the four people of the 2026-11-25/29 takes, each take's fitted mat, same frames):

| | per person (mm) | mean |
|---|---|---|
| neither | 172.7, 133.0, 208.7, 154.5 | 167.2 mm |
| mirror (`ends`) | 189.6, 148.1, 198.3, 151.7 | 171.9 mm |
| mirror + shift | 176.7, 134.1, 186.9, 141.1 | 159.7 mm |
| **shift** (the default) | 160.5, 124.1, 195.0, 145.7 | **156.3 mm** |

Shift helped everyone: people lie at different places, and the mat itself moves a cell or two between sessions. The head-to-foot mirror cost 4–5 mm with or without shift. A mirrored person lies with their head at the foot end, which never happens on this bed, so the model loses the prior that the head is at the pillow end. The fitted mat's ±3 cm also counts double on a mirrored sample.

## Model

Two models: `voxel` (the default from 2026-12-02) and `cnn` (the default before, `--config configs/cnn.json`). Each `model.pt` carries its own config, so evaluation, playback and the Live page load either kind whatever the default is.

- **Why voxel:** over the 14-person leave-one-out (the table under Coordinates), its error is 158 mm per person against the CNN's 166, and lower for all 14 people. Its posture labels agree with the cameras' more often: 81.7% against 78.3%, and much more for left side, right side and sitting in bed.
- **Speed:** 1.7 ms per frame on a laptop CPU, against the CNN's 0.5 ms, with a mat frame every 65 ms, so either runs live. Training takes about 5 times as long per step, so the default is 25 epochs instead of 40. `configs/cnn.json` keeps the CNN's 40, with partial-skeleton training off.

`cnn` (`model.py`) is the first model:
- **Input:** the window's frames and their suspect masks, stacked as channels.
- **Network:** three conv blocks over the 18 × 64 grid, then a fully connected head.
- **Output:** each joint's x, y and z, as an offset from the training mean pose, so it starts at the baseline.
- **Loss:** Smooth L1 per joint, weighted by label quality, plus Intelligent Carpet's limb-length penalty (predicted bones outside the training set's 3rd–97th percentile).
- **Height and weight (optional):** `--set 'model.body=["height", "weight"]'` gives the model the subject's height and weight, so it can size the skeleton to the person instead of averaging over everyone. They join the pressure features at the head, scaled as (cm − 170) / 10 and (kg − 70) / 15. During training they get Gaussian noise (`augment.body_jitter`: 2 cm, 3 kg), so with a handful of people the exact numbers can't act as a name tag. Held out, the shortest or heaviest person is outside what training saw, so expect less help for them. The model file keeps only which features it uses, not anyone's numbers; evaluating it needs `subjects.json` for the takes evaluated.

The baseline's fully connected head throws away where on the mat the pressure is, so it has to learn, spot by spot, that pressure here means a body above here. Its error is largely placement: across 14 people, 167 mm, against 107 mm once each predicted skeleton is aligned to the camera's.

`voxel` (`voxel.py`, `--set model.name=voxel`) follows Intelligent Carpet's 3D voxel decoder instead:
- **Volume:** a grid of 10 cm voxels (`model.voxel_m`) laid out along the mat's axes and placed by the training takes' average mat registration (it needs `mat.json`, from `matfit`). It covers where the training joints were, 0.1–99.9th percentile plus 10 cm (about 2.4 × 1.8 × 1.9 m), well beyond the mat: feet hang off the edge and reach the floor, and heads rise a metre when sitting.
- **Network:** the baseline's 2D encoder at 5 cm cells. Each voxel column samples the features of the mat under it (zero off the mat), plus where it is (x, y, height, on or off the mat) and a summary of the whole window. Dilated convolutions let pressure under the mat reach about 50 cm past its edge, then one heatmap per joint.
- **Output:** each joint is the heatmap-weighted average of the voxel centres (spatial softmax), so answers aren't rounded to the voxels. A learnable per-joint prior volume starts as a Gaussian (15 cm) around the training mean pose, so like the baseline it starts at the mean pose.
- **Loss:** the baseline's (Smooth L1 on the positions, plus the limb-length penalty), plus Intelligent Carpet's heatmap supervision: a KL divergence between each joint's heatmap and a Gaussian blob at the true joint (`model.heatmap_weight`, default 1). Without it the model learns very slowly, because the position loss only moves voxels that already hold some of the heatmap.
- **Decoder:** `model.decoder` `2d` (the default) makes the heatmaps with 2D convolutions over the bed plane, the heights being output channels: about 70 ms per training step on a laptop GPU (the baseline: 13 ms). `3d` uses 3D convolutions over the volume, as the paper does: 0.6–0.8 s per step, which is days for a cross-validation on a laptop, so it is for a big GPU.

Other differences from the paper: positions get the baseline's loss as well as the heatmaps (the paper uses mean squared error on the heatmaps and the positions only for the limb-length penalty), and there is a single person per take, so a joint is one weighted average rather than a search for several peaks.

**Arm weights and hand contact** (both models, both off by default):
- `train.joint_weights`, e.g. `{"left_wrist": 2, "right_wrist": 2}`, multiplies those joints' weight in the losses (positions, and the voxel heatmaps). The wrists are the least accurate joints, and the arm calls in posture.py hang on them.
- `train.support_weight` (e.g. 0.1): the model also says, per frame, whether each hand is pushing on the mattress and each forearm is pressed into it (`posture.SUPPORT`). The targets are the rule posture.py applies to the camera skeleton, computed from each training target after augmentation, with no hand labelling. The loss is binary cross-entropy times that weight, over frames where the cameras saw that side's wrist and elbow.
  - The CNN reads these calls off its hidden layer. The voxel model averages its decoder features under where its own wrist and elbow heatmaps put each arm, so the call can come from the pressure under the hand. The heatmaps are detached there, so this never moves the joints.
  - Test metrics add `support`: for each of the four, the hit rates, balanced accuracy and F1 of the model's output, next to the same rule applied to the model's predicted skeleton (what you get without the output).
  - Predictions get `<take>.support.npy` (probabilities per frame), and the model's posture labels use it for the arms. `posture --run` scores both ways, per frame and at stand-ups.
- **Measured on 2026-12-02** (voxel, aligned, 14 people, same frames as the aligned run without them): wrists ×2, elbows ×1.5, and the hand-contact output at 0.1.
  - Joint error was unchanged: 154.7 → 154.4 mm per person, and the wrists and elbows didn't improve (per-person mean: left wrist 188 → 188 mm, right 234 → 235, elbows the same).
  - The output was no better than the rule on the predicted skeleton. Balanced accuracy, output against rule: left hand 0.82 / 0.85, right hand 0.75 / 0.72, left forearm 0.69 / 0.71, right forearm 0.61 / 0.61. At stand-ups the hands were the same as the cameras' 69% of the time, against 67–69% without the output.
  - Sitting in bed dropped to 29%, mostly called reclined. So both stay off. The wrists are limited by their labels (seen by both cameras 46–62% of the time), not by the loss.

## Data compared with Intelligent Carpet

`python -m mat2pose.inventory` prints the current numbers. Intelligent Carpet (paper, section 3):
- 9,216 sensors at 0.375 in spacing over 36 ft², 14 Hz;
- over 1.8M synchronized tactile and visual frames, about 36 h at 14 Hz if those are frame pairs;
- 10 people, 15 actions;
- 21 keypoints from two cameras.

**Their results:**
- seen people and actions: about 7 cm error per axis;
- unseen actions: 10–13 cm;
- unseen people: a "negligible" increase.

Accuracy dropped as they reduced the sensor resolution. Their augmentation was rotating and shifting the carpet frame together with its skeleton.

Bed-specific datasets for scale:
- **SLP** (Liu et al.): 109 people, 13,770 + 945 static samples per modality, including pressure.
- **PressurePose** (Clever et al., CVPR 2020): 206K simulated pressure images plus 1,051 real ones from 20 people. Their model trained on simulation alone and worked on real data.
