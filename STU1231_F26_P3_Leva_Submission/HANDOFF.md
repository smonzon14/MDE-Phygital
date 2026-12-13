# Handoff: STU 1231 Project 3 submission folder (Team Leva)

Status as of 2026-12-12. A working note for agents and the team. **Not a deliverable:** don't upload it, and don't
put it in the zip (it sits outside `STU1231_F26_P3_Sec1_Leva_07_Archive/`, so zipping that folder leaves it out).

## What this folder is

The team's Canvas submission for STU 1231, Fall 2026, Project 3, **Section 1**, project name **Leva**. The brief is
"STU 1231 Project 3 Canvas Submission Protocol.pdf", kept outside the repository. Its rules:

- Every upload is named `STU1231_F26_P3_Sec1_Leva_<NN>_<Deliverable>`.
- Items 01–05 go to Canvas as separate files. 06 is only for a hosted website, which Leva doesn't have. 07 is one
  zip of at most 500 MB.
- No credentials in code: `.env.example` with placeholders only.
- Deadline in the brief: Friday 11 Dec 2026, 23:59 EST.

The folder is committed to `main` and on GitHub (2026-12-13, at the owner's request). The repo's `.gitignore` files
would skip 12 of its files: the six clips (`*.mp4`), the model run (`ml/runs/`) and the two calibration files. Those
were added with `git add -f`, and changes to them need `git add -f` again. After editing anything here, check that
`git status` shows it.

```
STU1231_F26_P3_Leva_Submission/
├── HANDOFF.md                                          this note
├── STU1231_F26_P3_Sec1_Leva_05_EmpiricalSummary.pdf    4 pages: deliverable 05, done
└── STU1231_F26_P3_Sec1_Leva_07_Archive/   223 MB: becomes STU1231_F26_P3_Sec1_Leva_07_Archive.zip
    ├── README.md            system overview, setup, GitHub URL, technical appendix
    ├── 03_Electronics_Power schematic PDF, PCB layout and fab files, power spec PDF + power_budget.xlsx, KiCad source
    ├── 04_Code_Calibration  code snapshot (commit a5c203f + model, calibration), sample payload, archive_tools/ (builders)
    ├── 05_Empirical_Data    inventory of 25 takes, 3 takes as CSV, clips, Dec 11 live session, model results, figures
    └── 06_BOM               Leva_BOM.xlsx/.csv from the team's finances sheet
```

## Status

| Item | State | Notes |
|---|---|---|
| 01 ProjectBrief, 02 Presentation, 03 Video, 04 VisualSheet | **Added 2026-12-13** | Teammates' deliverables, renamed to the upload scheme. 03 is five clips in `STU1231_F26_P3_Sec1_Leva_03_Video/`. The 02 PDF here was compressed from 550 MB to 48 MB (images resampled to at most 2,600 px) to fit GitHub's 100 MB limit; the full-size original is kept outside the repo. |
| 05 EmpiricalSummary | **Done** | Replaced another agent's draft; the original draft is kept outside the repo. |
| 07 `README.md` | **Done** | Its rows for 01 and 02 describe what those folders should hold; check them once they exist. |
| 07 `01_Media_HiRes/` | **Added 2026-12-13** | 8 images. Only 3 are tagged 300 dpi. GPS location was removed from the two phone photos' EXIF, and the training photo's file name no longer carries people's names. |
| 07 `02_CAD_Enclosure/` | **Added 2026-12-13** | Rhino assembly (`.3dm`) and an exploded-view PDF. The brief asks for a STEP (.step) assembly, so a STEP export from Rhino is still needed. The board's model is `pcb_18x64_jst/bed.step` in the repo (8.8 MB). |
| 07 `03`–`06` | **Done** | |
| Zip | Not made | Zip `STU1231_F26_P3_Sec1_Leva_07_Archive/` (renamed from `07_Archive` on 2026-12-13) to `STU1231_F26_P3_Sec1_Leva_07_Archive.zip` once 01 and 02 are in. Leave out `.DS_Store`. |
| GitHub repo | Private now; the user will make it public | See "Before the repo goes public". |

## Decisions already made (don't reopen them)

- **Section 1**, project name Leva.
- **BOM = the team's finances sheet** ("Phygital Finances - Team Leva", Google Sheets).
  - Full price $585.33. Of that, $50.54 was paid with Amazon rewards, so out of pocket was **$534.79**.
  - The five purchases whose use the repo doesn't record were **confirmed by the team on 2026-12-12**:
    - the fabric tapes and grommets were used to build the mat
    - the bungee is counted with the board accessories
    - the Velostat was for the prototype only
  - Never copy order numbers, invoice or PayPal IDs, card details, seller contacts or anyone's name from the sheet.
- **People are pseudonyms S01–S14**, everywhere in this folder.
  - The real names live only in `tools/cineremote_sync/sessions/pseudonyms.json` and the `ml/runs/` folder names.
    Both are gitignored.
  - Check any new file in the archive against that key before shipping it.
- **The board's current draw is an estimate, not a measurement.** The team couldn't measure it before submitting.
  - The estimate is built part by part from the schematic, the firmware's settings, the recorded mat voltages and
    the datasheets: about **80 mA typical in every mode the firmware has, at most about 120 mA**.
  - The ESP32-S3 is about 66 mA of that. The mat drive costs about 1.5 mA.
  - A Wi-Fi mode, which the firmware doesn't have, would draw 150–190 mA.
  - The SOT-25 regulator's limit is about 0.31 A sustained, so the earlier advice to switch to SOT-89-5 before adding
    Wi-Fi was withdrawn.
  - Everything is in `03/power/power_budget.xlsx` ("Current estimate" sheet) and `power_specification.pdf`.
- **Figure 1 panels.** "Lying on back" is S04 (T0013 frame 54). The other three panels were re-picked on 2026-12-12
  as the cleanest camera reconstructions in 17 takes:
  - Lying on left side: S07, T0018 frame 6868.
  - Sitting up in bed: S08, T0019 frame 1484.
  - Sitting at the edge: S04, T0008 frame 7955.

  Only T0013 is in `05/takes/`, so the four frames are saved as `05/figures/fig01_frames.csv`.

## Numbers that must agree everywhere

They appear in the Empirical Summary, the top README and the 03, 05 and 06 READMEs.

| What | Value |
|---|---|
| Posture agreement, held-out people | 81.7% of 134,942 frames |
| Sit-ups found | 93% (425 of 456), timed within 0.52 s |
| Stand-ups found | 89% (381 of 430), forward lean within 0.13 s |
| Mean 3D joint error | 158 mm (mean-pose baseline 377 mm) |
| Lying on stomach | 19% agreement |
| Frame timing | median ±11 ms (3–127 ms) over 18 takes; ±3–5 ms in the best |
| Data | 25 takes, 14 people, 204 min, 183,323 mat frames; scan median 15.3 frames/s |
| Dec 11 live session | 23 movements, 8 bed-exit alerts, about 10 minutes |
| Supply current (estimate) | about 80 mA typical, at most about 120 mA |
| BOM | $585.33 full price, $50.54 rewards, $534.79 out of pocket; $506.32 to rebuild |

The 2026-12-01 table in `ml/README.md` uses older movement rules: stand-ups 386 of 440, stomach 3%. The archive
uses the re-scored numbers above, and `05/README.md` explains why they differ.

## How each piece is rebuilt

Every builder is in `STU1231_F26_P3_Sec1_Leva_07_Archive/04_Code_Calibration/archive_tools/`, and each script's docstring has its usage.
They need numpy, matplotlib, opencv-python, openpyxl, pypdf, pypdfium2 and formulas.

| Output | Command (run from `archive_tools/`) |
|---|---|
| 05 figures | `python make_figures.py --data ../../05_Empirical_Data --out ../../05_Empirical_Data/figures` (add `--fig01-takes DIR` to re-cut fig01's frames from full take folders) |
| 05 `takes/` | `ml/.venv/bin/python -I build_take_dataset.py --repo REPO --export REPO/exports/takes --postures REPO/tools/cineremote_sync/sessions --key REPO/tools/cineremote_sync/sessions/pseudonyms.json --out ../../05_Empirical_Data/takes T0013_20261129_165206 ...`. It needs the pseudonymized export in `exports/takes` (gitignored). That export holds 21 takes; T0004, T0009, T0021 and T0022 can't be built (no AprilTag seen, or no 3D skeleton). |
| 05 `model_results/` posture and movement tables | `score_to_csv.py`, run on the printout of `python -m mat2pose.posture --no-write` over the 14 `20261201-*_vx_*` runs. Those run folders carry real first names, so never copy their names into the archive. |
| 06 BOM | `python build_bom_xlsx.py REPO ../../06_BOM/Leva_BOM.xlsx`, then `python cache_formula_values.py ../../06_BOM/Leva_BOM.xlsx` |
| 03 power budget | `python build_power_budget_xlsx.py ../../03_Electronics_Power/power/power_budget.xlsx`, then `cache_formula_values.py` on it |
| 03 power spec PDF and the 05 Empirical Summary PDF | Print the HTML sources (`power_specification_source.html`, `empirical_summary_source.html`) with headless Chrome: `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --no-pdf-header-footer --print-to-pdf=OUT.pdf file:///path/to/source.html`. The summary source loads its figures from `../../05_Empirical_Data/figures/`. Keep both to 4 pages; the brief allows 2–4 for 05. |

After any change, check:

- No participant names, order numbers or local paths in the folder. The pseudonym key is the reference list.
- The PDFs' fonts are embedded (pypdf).
- The workbooks have no formula errors (`formulas`). One known false positive: the literal `#` header in `Purchases!A4`.
- `du -sh STU1231_F26_P3_Sec1_Leva_07_Archive` stays well under 500 MB.

## Still open (none of it blocks the zip except 01 and 02)

1. 01 and 02 into `STU1231_F26_P3_Sec1_Leva_07_Archive`, then the zip.
2. Measure the board's supply current with an inline USB power meter. Type the readings into the yellow "Measured"
   column of `power_budget.xlsx`; the thermal check then uses them.
3. Repeat the radio-noise A/B test on the PCB; it was only done on the breadboard. Test that the RTC keeps time on
   its CR1220 cell with USB unplugged.
4. Durability (compression cycling, cleaning), a force calibration with known weights, and a live session scored
   against cameras: listed as limits in the summary.

## Before the repo goes public (github.com/smonzon14/MDE-Phygital)

Checked 2026-12-12 over every tracked file and all 31 commits. With the names removed (below), nothing blocks making it
public:

- **No credentials.** The only literal password is the simulated demo camera's `'demo'`.
- **No pseudonym key, and no subject heights or weights.** `sessions/`, `exports/` and `ml/runs/` are gitignored.
- **Data that is in the repo: this folder.** It carries 05's pseudonymized takes, clips and tables (S01–S14, no
  camera video; the clips are mat-and-skeleton renders) and the trained model. All 380 files, including the text
  inside the PDFs, workbooks and zip, were scanned on 2026-12-13 for names, home-folder paths, e-mail addresses and
  secrets: clean. (Short names match by chance inside compressed MP4/PNG bytes; those hits are noise.)
- **Two first names were removed from the history on 2026-12-12**, with the owner's go-ahead. Neither was still in
  the current files.
  - A participant's first name, used as an example in old versions of `ml/README.md`, `ml/mat2pose/takes.py` and
    `ml/mat2pose/train.py`, is now "Sam".
  - A person's Mac username, inside a folder path in old `tools/cineremote_sync/README_FIRST.txt` and the two
    `MDE Capture` launcher apps, is now `/Users/you/`.
  - Done with `git filter-repo --replace-text`, then force-pushed. `main` went from `8f24106` to `9470b35`. The final
    file tree, commit messages, authors and dates are unchanged. The 13 commits before 2026-11-24 keep their hashes;
    the 18 from then on have new ones.
  - Old clones still hold the old history. Re-clone, or `git fetch` then `git reset --hard origin/main`; that discards
    uncommitted local changes, so commit or stash them first. Don't push from an old clone: that would bring the
    names back.
  - The repo's one fork (a teammate's private test fork from 2026-11-11) holds only the first commit, which has
    neither name.
  - A backup of the old history (`git bundle`) was kept only in a temporary scratch folder, not in the repo.
- The old root schematic `bed_exit_v2.kicad_sch` has the designer's name in its title block. Every commit carries
  the author's personal email.
- **The two replay tools were committed on 2026-12-12** as `a5c203f` on `main`: `export_live_replays.py` and
  `live_replay_render.html` in `tools/cineremote_sync/`. Pushed 2026-12-13. The archive's code snapshot is that commit, file for file, plus the trained model and
  the two calibration files (git doesn't track them). After any new commit, update the hash in
  `STU1231_F26_P3_Sec1_Leva_07_Archive/README.md` and `04_Code_Calibration/README.md`.

## Things not to do without asking

- Restart the MDE Capture recorder (`tools/cineremote_sync/session_server.py`). It may be holding a live session in
  memory: the Live page's replays exist only in memory until `export_live_replays.py` saves them.
- Touch the board over USB or its SD card while it is recording.
- Delete raw session data, or anything in `tools/cineremote_sync/sessions/`.
- Zip or rename `STU1231_F26_P3_Sec1_Leva_07_Archive`, or make the repo public: the owner does these. Commit and push changes here only when
  asked.
