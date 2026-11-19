# 18 x 64 mat controller PCB, JST-XH harness variant (rev A-JST)

A copy of `../pcb_18x64` (same circuit, parts and GPIO map) where the mat plugs into the existing
JST-XH harness instead of the 2x9 / 2x32 sockets. 126 x 92 mm, 2 layers.
Open `bed_exit_18x64_jst.kicad_pro` in KiCad 10.

| | |
|---|---|
| Schematic | `bed_exit_18x64_jst.kicad_sch` (+ PDF). ERC: 0 errors, 0 warnings. |
| Board | `bed_exit_18x64_jst.kicad_pcb`. DRC: 0 errors, 0 unconnected, 0 schematic-parity issues (`drc_final.json`). |
| Renders | `renders/top_3d.png`, `renders/bottom_3d.png`, copper PDFs |
| DigiKey cart | `bom_digikey.csv` / `digikey_cart_link.txt`: the original cart minus the two sockets (S7100-ND, S7112-ND), plus the four 100 pF ADC bypass caps (C22-C25): 25 lines, $31.49 before shipping/tax |

## Mat harness
21 vertical JST-XH headers (B2B/B3B/B5B-XH-A footprints, 2.50 mm pitch; the user already has them, so they
are marked "not in BOM").

- Rows (74HC595 outputs), down the left edge, row 1 at the top: plugs of 5, 3, 5, 3, 2 pins
  (5+3 per shift register, 2 on the last).
- Columns (CD74HC4067 inputs), two rows along the bottom edge: columns 1-32 in the back row and 33-64 in the
  front row, left to right; plugs of 5, 3, 3, 5 per mux.
- Pin order matches the harness: with the plug's latch side facing you and the wires up, the lowest number is on
  the left. So **header pin 1 (square pad) carries the highest number of each plug**.
- Every header pin has its row/column number printed next to it.

| Header | Lines | Pins | Pin 1 ... pin n |
|---|---|---|---|
| J11 | Rows 1-5 | 5 | R5, R4, R3, R2, R1 |
| J12 | Rows 6-8 | 3 | R8, R7, R6 |
| J13 | Rows 9-13 | 5 | R13, R12, R11, R10, R9 |
| J14 | Rows 14-16 | 3 | R16, R15, R14 |
| J15 | Rows 17-18 | 2 | R18, R17 |
| J21 | Columns 1-5 | 5 | C5, C4, C3, C2, C1 |
| J22 | Columns 6-8 | 3 | C8, C7, C6 |
| J23 | Columns 9-11 | 3 | C11, C10, C9 |
| J24 | Columns 12-16 | 5 | C16, C15, C14, C13, C12 |
| J25 | Columns 17-21 | 5 | C21, C20, C19, C18, C17 |
| J26 | Columns 22-24 | 3 | C24, C23, C22 |
| J27 | Columns 25-27 | 3 | C27, C26, C25 |
| J28 | Columns 28-32 | 5 | C32, C31, C30, C29, C28 |
| J29 | Columns 33-37 | 5 | C37, C36, C35, C34, C33 |
| J30 | Columns 38-40 | 3 | C40, C39, C38 |
| J31 | Columns 41-43 | 3 | C43, C42, C41 |
| J32 | Columns 44-48 | 5 | C48, C47, C46, C45, C44 |
| J33 | Columns 49-53 | 5 | C53, C52, C51, C50, C49 |
| J34 | Columns 54-56 | 3 | C56, C55, C54 |
| J35 | Columns 57-59 | 3 | C59, C58, C57 |
| J36 | Columns 60-64 | 5 | C64, C63, C62, C61, C60 |

If a plug turns out mirrored, the board still works: remap that plug's lines in firmware.
The plug sizes and the pin order are set in one place, `ROW_PLUGS` / `COL_PLUGS` / `jst_plugs()` in `design.py`.

## ADC input bypass (C22-C25)
On the breadboard every 2.4 GHz transmit burst corrupted about 1 ms of readings (roughly 130 mV on readings of
100-400 mV), and Espressif recommends a capacitor right at each ADC input pad. Each ADC pin therefore has its own
100 pF C0G/NP0 0603 to GND (KEMET C0603C101J5GACTU, DigiKey 399-C0603C101J5GACTUCT-ND):

| Cap | Net | U1 pin |
|---|---|---|
| C22 | ADC_A | 4 (IO4) |
| C23 | ADC_B | 5 (IO5) |
| C24 | ADC_C | 6 (IO6) |
| C25 | ADC_D | 7 (IO7) |

- They sit in a column right beside pins 4-7, ADC pad facing the pin, each joined pad to pad by a ~1.8 mm straight
  track, with the GND pad going to its own via into the bottom GND pour (both pre-routed and locked in `build_pcb.py`).
  To make room, the module's 3V3 decoupling moved into one row level with pins 1/2: C5 (100 nF) closest, then
  C4 (10 uF), then C3 (47 uF, now horizontal).
- The source is the 4.7 k column pulldown through the mux, so 100 pF gives tau ~0.5 us: settled well inside the
  firmware's 20 us mux settle, no firmware change needed.
- The value can be changed. Up to ~1 nF works, but then the firmware needs a longer mux settle (~50 us at 1 nF).

## Everything else
Same as `../pcb_18x64`: ESP32-S3-WROOM-1-N16R2 with the antenna flush to the top edge, USB-C top-left, microSD on
the right edge, RV-3032 RTC + CR1220 and the BME280 socket on the right, NT1 star point (+3V3 for the module/SD/RTC,
+3.3VA for the 595s and muxes), C20/C21 footprints for your 47 uF capacitors.

Trace widths (1 oz outer copper; IPC-2221, 10 C rise: 0.2 mm ~ 0.7 A, 0.4 mm ~ 1.2 A, 0.6 mm ~ 1.6 A):

| Net class | Nets | Width | Load |
|---|---|---|---|
| Power_IN | VBUS, +5V | 0.6 mm | <= 0.5 A (fuse) |
| Power | +3V3, +3.3VA, GND | 0.4 mm | ESP32 Wi-Fi peaks ~0.5 A; GND also poured on both layers |
| USB | D+, D- | 0.25 mm | 12 Mbit/s |
| Default | rows, columns, logic | 0.2 mm | rows <= ~12 mA, columns < 1 mA |

## How it is generated
```
python3 design.py                 # netlist.json (source of truth)
python3 gen_schematic.py --check  # schematic, ERC, netlist comparison, PDF
python3 make_project.py           # .kicad_pro: net classes and DRC rules
KP=/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3
$KP build_pcb.py --no-zones       # placement, nets, outline, silkscreen, locked USB-C VBUS bridge and ADC-cap links
# KiCad MCP: export_dsn -> Freerouting (route/) -> import_ses
python3 make_project.py           # again: the MCP's import_ses rewrites the DRC rules in .kicad_pro (0.15/0.3 mm)
$KP finish_pcb.py                 # GND pours on both layers
kicad-cli pcb drc --refill-zones --save-board bed_exit_18x64_jst.kicad_pcb
$KP stitch.py                     # GND stitching vias (keepouts respected; >= 0.2 mm from every pad's mask opening;
                                  # add --replace to redo them on an already stitched board)
python3 make_project.py           # once more: KiCad open on this project can also save loose rules back
kicad-cli pcb drc --refill-zones --save-board --schematic-parity bed_exit_18x64_jst.kicad_pcb
$KP osh_audit.py bed_exit_18x64_jst.kicad_pcb   # fab limits, and that .kicad_pro still has the strict rules
```

## Before ordering / bring-up
Same notes as `../pcb_18x64/README.md`: N16R2 needs a qio-PSRAM board definition; RTC BSM = 10, TCM = 00,
NCLKE = 1 stored to EEPROM.

## Status
- Routed in one Freerouting run via the KiCad MCP (`export_dsn` -> Freerouting 2.4.1 -> `import_ses`): 0 unrouted.
- Every net at its class width except short neckdowns where the router passed fine-pitch pads: 15 mm of row
  drive at 0.16 mm (DRV4, DRV10, DRV15, DRV9; the router made them 0.15 mm and `finish_pcb.py` widens them for
  OSH Park's 6 mil minimum). Power nets have no neckdowns.
- Vias: 19 power vias at 0.8/0.4 mm, 190 signal vias at 0.6/0.3 mm, 230 GND stitching vias, plus the locked
  pre-routed ones (4 GND vias for C22-C25, 2 for the VBUS bridge), all 0.6/0.3 mm.
- All 445 vias are tented (solder mask over them on both sides), and none is in or touching a pad: every via's
  copper is at least 0.2 mm from the nearest pad's solder-mask opening, so the mask covers it completely and
  solder can't run from a pad into a hole. 63 vias sit under part bodies (module, muxes, 595s), which is fine
  when tented. The only holes inside a pad are U1's 12 ground-pad (EPAD) holes, on purpose: with an iron you can
  solder the module's ground pad from the back through them.
  `finish_pcb.py` turns any via with an annular ring under 0.15 mm into 0.6/0.3 (none needed in this run).
- ADC nets: ADC_B and ADC_D leave from the module pins and drop to the bottom layer under the module, as before.
  ADC_A and ADC_C leave from their caps' pads instead: ADC_A runs between the pads of C23, and ADC_C drops through
  a tented via between C24 and C25 (both DRC-clean at the 0.2 mm class clearance).
- Remaining DRC warnings (same as the original board): the module's silkscreen outline touches the board edge
  (antenna flush with the edge), and U1 differs from the library footprint because its EPAD vias were widened to
  0.3 mm drill.
- Helpers: `widths.py` (track widths vs. net class), `drcsum.py` (summarises a kicad-cli DRC JSON),
  `osh_audit.py` (track width, drill, annular ring and slot width against OSH Park's limits, plus a check that
  `.kicad_pro` still holds the strict DRC rules: KiCad has twice saved looser ones over it).

## Ordering (JLCPCB)
Upload `bed_exit_18x64_jst_gerbers.zip` (not the .kicad_pcb: it is a KiCad 10 file). The zip holds the Gerbers from
`gerbers/` (Protel extensions, X2, silkscreen clipped at the solder mask, F.Paste for an optional stencil) and
separate PTH/NPTH Excellon drills (mm, decimal, absolute origin, alternate oval-hole mode), as in JLCPCB's KiCad 9
guide; the drill maps in that folder are for reference only.

Order options: 2 layers, 126 x 92 mm, 1.6 mm FR-4, 1 oz, **Via Covering: Tented** (the cheapest; quoted
2026-11-19 at $9.60 for 5 boards before shipping, vs $26.24 plugged and $65.55 epoxy-filled). Since May 2026
JLCPCB prints no order number unless asked.

The design rules are OSH Park's 2-layer limits, which are stricter than JLCPCB's (6 mil trace/space vs 4 mil,
0.4 mm copper-to-edge vs 0.2 mm), so the same files suit either fab. `make_project.py` sets them as the DRC rules
(min track/clearance 0.16 mm, copper-to-edge 0.4 mm, via ring 0.13 mm) and `osh_audit.py` reports: narrowest
track 6.3 mil, smallest drill 11.8 mil, thinnest ring 5.9 mil, narrowest slot 23.6 mil (USB-C shell).
JLCPCB asks for silkscreen text >= 1.0 mm tall and lines >= 0.15 mm; the row/column numbers are 0.8 mm and
KiCad's footprint outlines 0.12 mm, so those may print a little soft.
Drill files: 551 plated hits (445 vias + 106 pins, 4 of them slots) and 6 unplated (4 M3 + 2 USB-C pegs).

Regenerate:
```
kicad-cli pcb export gerbers -o gerbers -l F.Cu,B.Cu,F.Mask,B.Mask,F.Silkscreen,B.Silkscreen,F.Paste,Edge.Cuts \
    --subtract-soldermask --check-zones bed_exit_18x64_jst.kicad_pcb
kicad-cli pcb export drill -o gerbers/ --format excellon --drill-origin absolute \
    --excellon-zeros-format decimal --excellon-oval-format alternate -u mm --excellon-separate-th \
    --generate-map --map-format pdf bed_exit_18x64_jst.kicad_pcb
cd gerbers && zip -FS ../bed_exit_18x64_jst_gerbers.zip *.gtl *.gbl *.gts *.gbs *.gto *.gbo *.gtp *.gm1 \
    *-PTH.drl *-NPTH.drl *-job.gbrjob
```

## Assembly at JLCPCB (optional)
`$KP jlcpcb.py` writes `jlcpcb/bom_jlcpcb.csv` (Comment, Designator, Footprint, LCSC Part #) and
`jlcpcb/cpl_jlcpcb.csv` (Designator, Mid X, Mid Y, Layer, Rotation) from `netlist.json` and the board. Upload
them with the Gerber zip and pick **Economic PCBA** (all parts are on the top side; minimum 2 boards assembled).

Parts were matched on 2026-11-19 against JLCPCB's parts search (stock at the time):
- 22 BOM lines, 74 parts, 499 solder joints per board. 10 lines are Basic parts (all resistors and
  capacitors, the LED); 12 are Extended, at $3.07 each per order (module, USB-C, ESD, LDO, fuse, 595, 4067,
  both resistor arrays, microSD, RTC, coin-cell holder).
- Substitutions: USBLC6-2SC6 (C7519) for USBLC6-2SC6Y (same part without the automotive grade);
  KT-0603R **red** LED (C2286, Basic) for the green LTST-C191KGKT (no green LED is stocked as Basic: green
  NCD0603G1, C84267, costs $3.07 more); 4D03WGJ0221T5E (C29719) for the 220R arrays and YC164-FR-074K7L
  (C700514, 1%) for the 4.7k arrays; Basic 10 uF 25 V, 1 uF 50 V and 47 uF 10 V caps (higher voltage than the
  DigiKey parts); RV-3032-C7 in its -TA-QA reel instead of -TA-QC (same part).
- Low stock: CD74HC4067SM96 (C98457) had 90 pieces; 2 boards need 8.
- Not assembled, solder by hand: J5 (1x4 through-hole socket) and SW1/SW2 (TL3342F160QG is out of stock at
  JLCPCB; the one stocked TL3342 variant has a 13-piece minimum with 7 in stock). The ESP32-S3 flashes and
  resets over native USB, so the buttons can wait. The CR1220 cell just clips in.
- Estimate for 2 assembled boards: PCB $9.60 + setup $8.18 + stencil $1.53 + joints $1.60 + loading fees
  $36.84 + parts $34.20 (with JLCPCB's spares/minimums) = about $92 before shipping. Confirm in their quote.

Placement: positions are in the Gerbers' frame (absolute origin, Y up, mm). Rotations are KiCad's,
uncorrected, because JLCPCB's zero angle differs for some packages. In the placement preview, check every
polarised part against the board's pin-1 marks: U1 (antenna at the top edge), U2, U3, U4-U6, U7-U10, U11,
D1 (cathode), J1 and J2 (openings at the board edges), BT1. Rotate any that are off in the preview before
ordering.
