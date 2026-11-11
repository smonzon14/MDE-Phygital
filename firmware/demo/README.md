# 3 × 6 pressure-matrix demo

This demo uses one 74LVC595 to drive 3 rows (QA–QC) and one CD74HC4067 to read 6 columns (I0–I5), giving 18 cells. The ESP32-S3-N16R8 devboard scans the matrix at about 60 frames/s and streams it over USB. `viewer/index.html` draws each cell as a square that brightens as its reading rises.

It uses the same ICs and GPIOs as the bed_exit_v2 PCB (`../include/pins.h`). Electrically it is the top-left corner of the real matrix: rows DRV1–3 (U4) and columns COL1–6 (U14).

## Wiring

Power both ICs from the devboard's **3V3** pin, not 5V. The ESP32-S3's GPIOs and ADC are 3.3 V only, so a mux powered from 5 V could put 5 V on GPIO1. Put a 100 nF capacitor from VCC to GND at each IC.

### 74LVC595 (rows)

| 595 pin | Signal | Connect to |
|---|---|---|
| 14 | SER (DS) | GPIO8 |
| 11 | SRCLK (SHCP) | GPIO9 |
| 12 | RCLK (STCP) | GPIO10 |
| 13 | OE (active low) | GPIO11 |
| 10 | SRCLR (MR, active low) | 3V3 |
| 16 | VCC | 3V3 |
| 8 | GND | GND |
| 15 | QA | 220 Ω → **row A** |
| 1 | QB | 220 Ω → **row B** |
| 2 | QC | 220 Ω → **row C** |
| 3–7, 9 | QD–QH, QH′ | not connected |

### CD74HC4067 (columns)

| 4067 pin | Signal | Connect to |
|---|---|---|
| 10 | S0 | GPIO4 |
| 11 | S1 | GPIO5 |
| 14 | S2 | GPIO6 |
| 13 | S3 | GPIO7 (held low by the demo) |
| 1 | COM (SIG) | GPIO1 (ADC1_CH0) |
| 15 | E (EN, active low) | GND |
| 24 | VCC | 3V3 |
| 12 | GND | GND |
| 9, 8, 7, 6, 5, 4 | I0–I5 | **columns 0–5**, each with 10 kΩ to GND |
| 2, 3, 16–23 | I6–I15 | not connected |

The pin numbers are for the DIP/SSOP-24 4067 and the DIP/TSSOP-16 595, which share pinouts. On breakout boards, match by signal name (SIG, EN, C0–C15, etc.).

GPIO11 floats during boot until `setup()` runs, so the 595 may briefly drive random rows. The 220 Ω resistors make this harmless. If you want the outputs off during boot, add a 10 kΩ pull-up from OE to 3V3.

## Simulating pressure without the piezoresistive layer

With no piezoresistive layer, every intersection is open and reads about 0. To "press" a cell, bridge its row line to its column line. The column voltage is 3.3 V × 10k / (10k + 220 + R<sub>bridge</sub>):

| Bridge | Column voltage | Approx. reading |
|---|---|---|
| Jumper wire | 3.23 V | 4095 (saturated) |
| 10 kΩ | 1.63 V | ~2100 |
| 47 kΩ | 0.58 V | ~750 |
| 100 kΩ | 0.30 V | ~400 |
| Finger across both wires | tens of mV | small; lower **Full scale** in the viewer |

A 10–100 kΩ potentiometer between a row and a column sweeps one cell smoothly through the color range. These readings are uncalibrated estimates, since the ESP32-S3 ADC is nonlinear near both ends of its range.

Expect some crosstalk. Only the scanned row is driven high; the others sit at 0 V behind their 220 Ω resistors. If you bridge two cells in the **same column**, each one reads about half. This comes with a passive matrix that has grounded rows. Real piezo cells (kΩ–MΩ) cause far less of it than jumper wires do.

## Run it

```sh
cd firmware/demo
pio run -t upload
```

Plug the devboard in by its **USB** (native) port. Then:

1. Open `viewer/index.html` in Chrome or Edge on desktop. Safari and Firefox don't support Web Serial.
2. Click **Connect board** and pick **USB JTAG/serial debug unit**.
3. Bridge a row and a column, and that square lights up.

Only one program can hold the port at a time, so close `pio device monitor` first. After you approve the board once, the viewer reopens it on page reload and reconnects after a reset or replug.

Viewer controls:
- **Full scale** sets the reading that maps to the brightest color.
- **Tare** subtracts the current readings, which is useful once a real piezo layer gives a nonzero baseline.
- **Show values** toggles the numbers.

To preview the viewer without hardware, open `viewer/index.html?sim`.

## Stream format

Each frame is one line on the USB serial port: 12-bit ADC counts, row-major. The viewer ignores any other lines.

```
F,<rows>,<cols>,<r0c0>,<r0c1>,...,<r2c5>
F,3,6,4,0,12,4095,8,3,0,5,9,2,0,1,7,3,0,0,2,1
```

To log data, run `pio device monitor` and grep for `^F,`.

## Tuning

The constants at the top of `src/main.cpp` control the scan:

| Constant | Controls |
|---|---|
| `ROWS`, `COLS` | Matrix size: up to 8 × 16 with one chip of each. The viewer resizes itself to match the frames. |
| `FRAME_INTERVAL_MS` | Frame rate. |
| `ROW_SETTLE_US`, `MUX_SETTLE_US` | Settling time after switching a row or mux channel. |
| `ADC_SAMPLES` | ADC reads averaged per cell. |
