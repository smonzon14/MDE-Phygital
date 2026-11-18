# 18 x 64 mat controller PCB (rev A)

The proven breadboard circuit (`../breadboard_18x64`) as a 114 x 80 mm, 2-layer board, built
from the DigiKey cart in `bom_digikey.csv`. Open `bed_exit_18x64_pcb.kicad_pro` in KiCad 10.

| | |
|---|---|
| Schematic | `bed_exit_18x64_pcb.kicad_sch` (+ PDF). ERC: 0 errors. |
| Board | `bed_exit_18x64_pcb.kicad_pcb`. DRC: 0 errors, 0 unconnected, 0 schematic-parity issues. |
| Renders | `renders/top_3d.png`, `renders/bottom_3d.png`, copper PDFs |

## Layout
- J3 (2x32 socket, mat columns, pin n = column n) on the bottom edge; J4 (2x9, rows) on the left edge.
- ESP32-S3-WROOM-1 with the antenna flush to the top edge; its keepout has no copper on either layer.
- USB-C top-left, microSD (4-bit SDMMC) on the right edge, RTC + CR1220 holder and the BME280 socket on the right.
- C20 / C21: footprints for your own 47 uF capacitors, one at the row-driver end and one at the mux end (not in the BOM).
- NT1 (net tie) is the 3.3 V star point at the LDO output: `+3V3` feeds the module, SD and RTC; `+3.3VA` feeds only
  the 595s and muxes, so module current never flows in the mat's supply copper.

## Trace widths (sized for current; 1 oz outer copper)
| Net class | Nets | Width | Load |
|---|---|---|---|
| Power_IN | VBUS, +5V | 0.6 mm | <= 0.5 A (fuse) |
| Power | +3V3, +3.3VA, GND | 0.4 mm | ESP32 Wi-Fi peaks ~0.5 A; GND also poured on both layers |
| USB | D+, D- | 0.25 mm | 12 Mbit/s |
| Default | rows, columns, logic | 0.2 mm | rows <= ~12 mA, columns < 1 mA |

For reference (IPC-2221, 10 C rise): 0.2 mm ~ 0.7 A, 0.4 mm ~ 1.2 A, 0.6 mm ~ 1.6 A.
The autorouter necked a few short pieces down where it passed fine-pitch pads: 1.4 mm of +3.3VA at 0.3 mm and
22 mm of signal traces at 0.15 mm (rows/columns/logic only).

## How it is generated
```
python3 design.py                 # netlist.json: every part, pin and net (source of truth)
python3 gen_schematic.py --check  # schematic, ERC, netlist comparison, PDF
python3 make_project.py           # .kicad_pro: net classes and DRC rules
KP=/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3
$KP build_pcb.py --no-zones       # placement, nets, outline, locked USB-C VBUS bridge
# KiCad MCP: export_dsn -> Freerouting (route/) -> import_ses
$KP finish_pcb.py                 # GND pours on both layers
kicad-cli pcb drc --refill-zones --save-board bed_exit_18x64_pcb.kicad_pcb
$KP stitch.py                     # GND stitching vias (respects the antenna and microSD keepouts)
$KP silk.py                       # silkscreen tidy-up
kicad-cli pcb drc --refill-zones --save-board --schematic-parity bed_exit_18x64_pcb.kicad_pcb
```
GND must be routed as a normal net (no pours during `export_dsn`): with pours present Freerouting treats GND as a
plane and leaves pads stranded in islands of the top pour.

## Before ordering / bring-up
- U1 is the N16R2 (quad PSRAM): the PCB firmware needs a board definition with qio PSRAM (the devboard is opi).
- RTC (I2C 0x51): set BSM = 10 (level switching), TCM = 00 (trickle charger off, CR1220 is not rechargeable),
  NCLKE = 1 (CLKOUT off), and store to EEPROM.
- GPIO: ADC_A-D IO4-7, MUX_S0-3 IO15-18, rows SER/SRCLK/RCLK/~OE IO8-11, I2C IO12/13 (same as the breadboard);
  SD CMD/CLK/D0/D1/D2/D3/CD IO38/39/40/41/42/2/1, LED IO48, RTC ~INT IO14 (internal pull-up), USB IO19/20.
- Remaining DRC warnings: the module's silkscreen outline touches the board edge (antenna flush with the edge),
  and U1 differs from the library footprint because its EPAD vias were widened to 0.3 mm drill.
