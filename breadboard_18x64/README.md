# 18 × 64 mat: breadboard build

Breadboard version of the bed-exit scanner for an 18-row × 64-column mat, on the ESP32-S3-N16R8 devboard. Same scan as `firmware/demo`: one row driven high through 220 Ω while the others sit low, each column read across a 4.7 kΩ pulldown through a mux.

| File | What it is |
|---|---|
| `design.py` | The source of truth: netlist, GPIO map, and every part and wire placed on a breadboard hole. On each run it rebuilds the connections from the breadboard (strips, rails, jumpers) and checks them against the netlist. |
| `gen_schematic.py` | Writes the KiCad schematic from `netlist.json`. `--check` runs ERC, compares KiCad's netlist with `netlist.json`, and exports the PDF and SVG. |
| `bed_exit_18x64_breadboard.kicad_sch` / `.pdf` | The schematic (A2, one sheet). ERC: 0 errors, 0 warnings. |
| `build_viewer.py` → `viewer/index.html` | Self-contained 3D build guide (three.js from jsDelivr). Includes build steps, layer toggles, hover-to-identify for any hole, a wiring checklist, the schematic, the GPIO map and the parts list. |

Regenerate after editing `design.py`:

```sh
python3 design.py && python3 gen_schematic.py --check && python3 build_viewer.py
```

## Architecture

- **Rows (18) are driven** by 3× SN74HC595N in a chain. Row r is U((r−1)/8+1), bit (r−1)%8, with QA = bit 0. U3 QC–QH are unused.
- **Columns (64) are sensed** by 4× CD74HC4067 breakout modules. S0–S3 are shared, EN is tied low, and each SIG goes to its own ADC1 pin. Column c is mux (c−1)/16, channel (c−1)%16. Every channel of every mux is used, so there is no room for more columns without a fifth mux.
- Driving 18 rows and sensing 64 columns needs 7 ICs instead of 10 for the other orientation, and fewer jumpers. Each sensed column also crosses only 18 rows, so pressed cells on grounded rows load it far less. The cost is 4 ADC pins instead of 2.

## GPIO map (all on the devboard's J1 header)

| GPIO | J1 pin | Signal |
|---|---|---|
| 4, 5, 6, 7 | 4–7 | ADC_A–ADC_D (mux SIG, ADC1 ch 3–6) |
| 15, 16, 17, 18 | 8–11 | MUX_S0–S3 |
| 8 | 12 | ROW_SER |
| 9 | 15 | ROW_SRCLK |
| 10 | 16 | ROW_RCLK |
| 11 | 17 | ROW_OE_N (10 kΩ pull-up keeps rows off during boot) |
| 12 | 18 | I2C_SCL (BME280) |
| 13 | 19 | I2C_SDA (BME280) |

The 595 pins match `firmware/include/pins.h`. The mux selects and ADC pins differ from the 77×19 PCB, so this board has its own firmware: `firmware/mat18x64` (it streams to the demo's viewer). On the current PCB, GPIO15/17/18 are SD_CS and I2C.

## Breadboards

- **B1, half-size, on its side at the left:** the devboard. J1 sits in row b, so row a stays free for wires. The other header lands in row j and needs no wires. The BME280 breakout (U8) stands upright in row c, columns 26–29 (VIN GND SCL SDA), past the devboard's antenna end; its wires leave from row a. GPIO12/13 were picked because GPIO3 and GPIO46, the other free J1 pins, are strapping pins.
- **B2, full-size:** U1–U3, R1–R18 (each straddles the channel from row d to row g), the OE pull-up, and mux D at the right end. The 18 mat row leads go in row i under each 220 Ω.
- **B3, full-size:** muxes A–C. Each channel strip takes a 4.7 kΩ from row a to a top GND rail, plus its mat column lead in row b. Mux D on B2 is wired the same way. Both top rails on B2 and B3 are GND, so the strips next to a rail gap (every 6th column) can still drop straight into GND.

Mux breakouts: the 3D view assumes the C15…C0 header (left to right) in row c and the SIG S3 S2 S1 S0 EN VCC GND header centred in row g, 0.6″ apart. If your module's order differs, keep the same rows and wire each strip by its printed name.

Add a 100 nF ceramic per IC (C1–C7). Run everything from 3V3, never 5 V, because each SIG pin connects straight to an ADC pin.
