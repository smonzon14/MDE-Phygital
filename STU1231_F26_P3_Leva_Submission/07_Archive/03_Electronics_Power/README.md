# 03 Electronics and Power: Leva mat controller

The electronics read an 18 × 64 piezoresistive pressure mat (160 × 45 cm, 2.5 cm cells) and stream frames at
about 15 frames/s. The board is `pcb_18x64_jst`, rev A-JST: 126 × 92 mm, 2 layers, assembled by JLCPCB, received
2026-11-25. Every take in `05_Empirical_Data` was recorded with this board.

## Contents

| Path | What it is |
|---|---|
| `schematic/Leva_mat_controller_schematic_revA-JST.pdf` | **Annotated circuit schematic**, one A1 page. Each block is titled: Power (USB-C, fuse, ESD, 3.3 V LDO, star point), MCU, I2C (RTC with CR1220 backup, BME280 socket), microSD, Row drive, Column sense, and the two Mat harness blocks. A NOTES block explains the design choices. ERC: 0 errors, 0 warnings. |
| `schematic/lineage/breadboard_18x64_schematic.pdf` | Schematic of the breadboard prototype that the PCB was drawn from (same circuit, same GPIO map). |
| `pcb_layout/renders/` | 3D renders (top, bottom) and copper-layer PDFs: the **PCB layout**. |
| `pcb_layout/fabrication/` | Files as sent to the fab: the Gerber + drill zip, drill maps, and `jlcpcb_assembly/` (assembly BOM + placement file). |
| `pcb_layout/checks/` | `drc_final.json` (0 errors, 0 unconnected, 0 schematic-parity issues; 3 warnings, listed below) and `erc.rpt`. |
| `mat_wiring/mat_harness_pinout.csv` | **Wiring diagram as a table**: all 82 mat leads, from header and pin to mat row/column and the circuit path. Every row was checked against the netlist. |
| `mat_wiring/pcb_gpio_map.csv` | ESP32-S3 GPIO assignments. |
| `power/power_specification.pdf` | **Power specification** (4 pages): power tree, rails, supply-current estimate, regulator thermal check, power and signal integrity, RTC backup, open items. |
| `power/power_budget.xlsx` | The current estimate (every datasheet figure, source and assumption) and the thermal check, as live formulas. Inputs are blue, assumptions yellow; the yellow "Measured" column takes a USB power-meter reading. |
| `kicad_source/` | KiCad 10 project and the Python scripts that generate it (see "Regenerating"). |

## How the circuit reads the mat

- **Rows.** Three daisy-chained 74HC595 shift registers (U4–U6) drive the 18 row electrodes one at a time to
  3.3 V through 220 Ω arrays.
- **Columns.** Each of the 64 column electrodes has a 4.7 kΩ pulldown. Four CD74HC4067 16:1 multiplexers (U7–U10)
  connect one column each to ADC1 pins IO4–IO7, so four columns are read at once.
- **Sensing.** Pressure lowers the textile's resistance where a row crosses a column. Each cell is a voltage
  divider (textile against the 4.7 kΩ pulldown), read by the ESP32-S3's 12-bit ADC.
- **Radio noise.** A 100 pF C0G capacitor at each ADC pin (C22–C25) and Bluetooth transmitting at −12 dBm keep
  the radio's current bursts out of the readings.
- **Supply.** USB-C (5.1 kΩ CC resistors) → 0.5 A PTC fuse F1 → USBLC6 ESD protection → XC6220 3.3 V / 1 A LDO.
  The net tie NT1 splits the LDO output into two separately routed rails:
  - `+3V3` feeds the module, microSD and RTC.
  - `+3.3VA` feeds only the shift registers and multiplexers.
- **Other parts.**
  - RV-3032 RTC with a CR1220 backup cell, used for clock-stamped frames when logging offline.
  - microSD slot (4-bit SDMMC).
  - 1 × 4 socket for a BME280 temperature and humidity breakout.
  - 21 vertical JST-XH headers for the mat harness: 10 × 5-pin, 10 × 3-pin, 1 × 2-pin.
- **Hand-fitted parts.** C20 and C21 are 47 µF footprints, fitted by hand after assembly.

## Power

The board is powered from USB at 5 V.

The supply current has not been measured. It is estimated part by part from the schematic, the firmware's
settings, the recorded takes and the datasheets (the *Current estimate* sheet of `power/power_budget.xlsx`):

| Mode | Typical | High | LDO junction at high, VBUS 5.25 V | Fuse margin at 40 °C |
|---|---|---|---|---|
| Live over Bluetooth (every take) | 80 mA | 114 mA | 62 °C | 0.33 A |
| Live over USB (advertising paused) | 80 mA | 107 mA | 60 °C | 0.33 A |
| Offline, logging to the SD card | 82 mA | 120 mA | 64 °C | 0.32 A |
| Wi-Fi + SD logging (not in the firmware) | 150 mA | 193 mA | 88 °C | 0.25 A |

- **Where it goes.** The ESP32-S3 running one core flat out at 240 MHz is about 66 mA of the 80, from Espressif's
  WROOM-1 datasheet. The Bluetooth radio adds about 5 mA at −12 dBm. Driving the mat costs about 1.5 mA, calculated
  from the recorded column voltages; the busiest single row drew 5.9 mA.
- **Heat.** The SOT-25 regulator reaches its 125 °C limit at about 0.31 A sustained. Every mode, Wi-Fi included,
  stays well under that. The SOT-89-5 version (XC6220B331PR-G) is needed only if a measurement comes close to 0.3 A.
- **To check it,** put an inline USB power meter on the cable and type the reading into the yellow "Measured" column.
  The thermal check then uses it in place of the estimate.

## Mat harness

The mat ends in JST-XH plugs:

- Rows: plugs of 5 + 3 pins per shift register, with a 2-pin plug for rows 17–18.
- Columns: plugs of 5, 3, 3, 5 pins per multiplexer.

On every header, **pin 1 (square pad) carries the highest-numbered line of that plug**, to match the existing
harness. The row and column numbers are printed beside each pin on the board.

The full pin-by-pin map is in `mat_wiring/mat_harness_pinout.csv`. The header table and the reasoning are in
`kicad_source/README.md` ("Mat harness"). If a plug turns out mirrored, remap its lines in firmware; no rework is
needed.

## Checks

- **ERC:** 0 errors, 0 warnings.
- **DRC:** 0 errors, 0 unconnected items, 0 schematic-parity issues. Three warnings remain, all expected:
  - Two: the module's silkscreen outline touches the board edge, because the antenna sits flush with the edge.
  - One: U1 differs from the library footprint, because its ground-pad vias were widened to a 0.3 mm drill.
- **Fab limits:** the design rules are OSH Park's 2-layer limits (6/6 mil), which are stricter than JLCPCB's.

## Regenerating and ordering

Open `kicad_source/bed_exit_18x64_jst.kicad_pro` in KiCad 10.

The design is generated from code, and `netlist.json` (written by `design.py`) is the source of truth. The full
pipeline is in `kicad_source/README.md`:

1. `design.py` writes the netlist.
2. `gen_schematic.py` draws the schematic.
3. `build_pcb.py` builds the board and does the placement.
4. Freerouting routes it.
5. `finish_pcb.py` adds the ground pours and `stitch.py` the stitching vias.
6. `osh_audit.py` checks the result against the fab limits.

That README was written for the working folder, and some of the files it mentions were moved in this archive:

| `kicad_source/README.md` mentions | In this archive |
|---|---|
| `renders/`, `drc_final.json`, `erc.rpt` | `pcb_layout/renders/`, `pcb_layout/checks/` |
| `gerbers/`, `bed_exit_18x64_jst_gerbers.zip`, `jlcpcb/` | `pcb_layout/fabrication/` (only the zip, the drill maps and the assembly files) |
| `bom_digikey.csv`, `digikey_cart_link.txt` | `06_BOM/` |
| `../pcb_18x64` (the earlier socket-header version) | not archived; same circuit |
| `bed.step` (3D model of the board) | not here, because it is a CAD deliverable: `pcb_18x64_jst/bed.step` in the repository (8.8 MB), for `02_CAD` |

**To order:** upload `pcb_layout/fabrication/bed_exit_18x64_jst_gerbers.zip` to JLCPCB with these options:

- 2 layers, 1.6 mm FR-4, 1 oz copper.
- Via covering: tented.
- Optionally Economic PCBA, with the two files in `jlcpcb_assembly/`.

After assembly, solder by hand J5, SW1, SW2 and the two 47 µF capacitors. Costs are in `06_BOM`.

## Open items

1. Measure the supply current in each mode, to check the estimate (about 80 mA), and type it into the yellow
   "Measured" column of `power/power_budget.xlsx`.
2. Repeat the radio-on/off noise A/B test on the PCB. It was done on the breadboard only, which is where the
   100 pF capacitors came from.
3. Test the RTC with USB unplugged: check that it keeps time on the CR1220 cell.
