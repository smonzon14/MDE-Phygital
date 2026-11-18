# 3 × 5 pressure-matrix demo

This demo uses one 74LVC595 to drive 3 rows (QA–QC) and one CD74HC4067 to read 5 columns (I0–I4), giving 15 cells. The ESP32-S3-N16R8 devboard scans the matrix at about 60 frames/s and streams it over USB. `viewer/index.html` draws each cell as a square that brightens as its reading rises.

It uses the same ICs and GPIOs as the bed_exit_v2 PCB (`../include/pins.h`). Electrically it is the top-left corner of the real matrix: rows DRV1–3 (U4) and columns COL1–5 (U14).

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
| 9, 8, 7, 6, 5 | I0–I4 | **columns 0–4**, each with 10 kΩ to GND |
| 4, 2, 3, 16–23 | I5–I15 | not connected |

The pin numbers are for the DIP/SSOP-24 4067 and the DIP/TSSOP-16 595, which share pinouts. On breakout boards, match by signal name (SIG, EN, C0–C15, etc.).

GPIO11 floats during boot until `setup()` runs, so the 595 may briefly drive random rows. The 220 Ω resistors make this harmless. If you want the outputs off during boot, add a 10 kΩ pull-up from OE to 3V3.

## Simulating pressure without the piezoresistive layer

With no piezoresistive layer, every intersection is open and reads about 0. To "press" a cell, bridge its row line to its column line. With only that one cell bridged, the column voltage is 3.3 V × 10k / (10k + 245 + R<sub>bridge</sub>):

| Bridge | Raw reading | Decoupled shows |
|---|---|---|
| Jumper wire | ~3190 mV (ADC ceiling, dashed outline) | unreliable: saturated |
| 10 kΩ | ~1630 mV | ~10k |
| 47 kΩ | ~580 mV | ~47k |
| 100 kΩ | ~300 mV | ~100k |

Resistors make a good check of **Decouple**. Put two 10 kΩ resistors in the same column on different rows. Each raw reading drops to about 1.1 V, but decoupled still shows about 10k for both. A 10–100 kΩ potentiometer between a row and a column sweeps one cell smoothly through the color range.

## Crosstalk and Decouple

Only the scanned row is driven high; the others sit near 0 V behind their 220 Ω resistors. That stops ghosting, but it makes every other pressed cell in a column act as an extra pulldown alongside the 10k. A raw reading is therefore that cell's share of its whole column, not its own value. Press two spots and both look dimmer and flatter. The 220 Ω resistors add to this: the driven row sags when several cells on it are pressed.

Turn on **Decouple** to undo this. Each frame measures every column with every row driven, which is enough to solve the resistor network for each cell's own resistance. The viewer does this every frame. Cells then show resistance (`2.0k`, `–` for open) and are colored by conductance, which rises roughly in proportion to force for Velostat-type material.

The solve needs the circuit values, which appear under the footer when Decouple is on:

| Setting | Default | What it is |
|---|---|---|
| Row drive | 3.3 V | The 595's supply, i.e. a driven row's voltage before its resistor. |
| Pulldown | 10 kΩ | The column pulldowns. |
| Row resistor | 245 Ω | The 220 Ω series resistor plus about 25 Ω inside the 595's output. |

Accuracy depends on ADC noise and on how heavily loaded the columns are. When the readings down one column add up to nearly the full row voltage, small errors get amplified. A saturated cell (dashed outline) makes its whole column unreliable. To turn resistance into pressure, calibrate with known weights.

## Run it

```sh
cd firmware/demo
pio run -t upload
```

Plug the devboard in by its **USB** (native) port. Then:

1. Open `viewer/index.html` in Chrome or Edge on desktop. Safari and Firefox don't support Web Serial.
2. Click **Connect USB** and pick **USB JTAG/serial debug unit**. (**Connect Bluetooth** is for the `../mat18x64` firmware; this demo is USB only.)
3. Bridge a row and a column, and that square lights up.

Only one program can hold the port at a time, so close `pio device monitor` first. After you approve the board once, the viewer reopens it on page reload and reconnects after a reset or replug.

Viewer controls:
- **Decouple** switches from raw column voltages (mV) to each cell's solved resistance (see above).
- **Full scale** sets what maps to the brightest color: a voltage in raw mode, a resistance when decoupled.
- **Tare** subtracts the current values, which is useful once a real piezo layer gives a nonzero baseline. Each mode keeps its own tare.
- **Noise floor** (50 mV by default): cells whose reading is below it count as not pressed, so at-rest noise doesn't show up as a peak. In Decouple mode it also hides cells above the matching resistance (≈ 300 kΩ with 4.7 kΩ pulldowns). On the 18 × 64 breadboard the mat read up to 25 mV at rest.
- **Show values** toggles the numbers.

To preview the viewer without hardware, open `viewer/index.html?sim`. It simulates two fingers on the demo circuit, crosstalk included, so you can compare raw with Decouple. Add `&decouple` to start with Decouple on.

## Stream format

Each frame is one line on the USB serial port: column voltages in millivolts, row-major, after the ADC's ceiling (what a saturated reading converts to). The firmware converts readings with the chip's eFuse ADC calibration. The viewer ignores any other lines, and it still accepts the older `F,` lines of raw counts. Firmware that knows its circuit (`../mat18x64`) also sends `C,<V>,<pulldown Ω>,<row Ω>`, which fills in the Decouple values, and `T,<°C>` / `H,<%RH>` from a BME280, shown in the header.

```
M,<rows>,<cols>,<sat_mV>,<r0c0>,<r0c1>,...,<r2c4>
M,3,5,3191,0,1032,1085,513,0,0,953,938,529,0,0,1057,1020,722,0
```

To log data, run `pio device monitor` and grep for `^M,`.

## Tuning

The constants at the top of `src/main.cpp` control the scan:

| Constant | Controls |
|---|---|
| `ROWS`, `COLS` | Matrix size: up to 8 × 16 with one chip of each. The viewer resizes itself to match the frames. |
| `FRAME_INTERVAL_MS` | Frame rate. |
| `ROW_SETTLE_US`, `MUX_SETTLE_US` | Settling time after switching a row or mux channel. |
| `ADC_SAMPLES` | ADC reads averaged per cell (16). More averaging means less noise for Decouple to amplify; 16 still leaves room for 60 frames/s. |
