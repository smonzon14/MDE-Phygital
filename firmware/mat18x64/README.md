# 18 × 64 mat scanner

Firmware for the breadboard build in `../../breadboard_18x64`: 3× SN74HC595N drive the 18 rows through 220 Ω, and 4× CD74HC4067 breakouts read the 64 columns across 4.7 kΩ pulldowns. It streams every frame over USB to the same browser viewer as the demo (`../demo/viewer/index.html`).

## Run it

```sh
cd firmware/mat18x64
pio run -t upload
```

Use the devboard's **USB** (native) port. Then open `../demo/viewer/index.html` in Chrome or Edge, click **Connect board**, and pick **USB JTAG/serial debug unit**. Close `pio device monitor` first; only one program can hold the port.

The viewer shows the BME280's temperature and humidity in its header. Next to the devboard the sensor reads a little warm, and so humidity a little low; move it a few cm away for room values. Its **Noise floor** (50 mV by default, ≈ 300 kΩ in Decouple) hides at-rest noise; the mat read up to 25 mV at rest here, in brief spikes on the columns with leads attached: cells below it count as not pressed, in Decouple mode too.

The board tells the viewer its circuit values (4.7 kΩ pulldown, 270 Ω row = 220 Ω + ~50 Ω inside the 74HC595), so **Decouple** works without typing anything. If you change resistors, update `circuit::` in `include/board.h`.

## First power-up

1. **Empty mat, or no mat connected:** every cell should read near 0 mV. A whole column of noise means its pulldown or its mux SIG wire is missing. A column that reads high in every row is shorted to a row or to 3V3.
2. **Bridge a row lead to a column lead** with a jumper: that one cell lights up, at roughly 3.3 V × 4.7k / (4.7k + 270) ≈ 3.1 V, the ADC's ceiling. A 10 kΩ resistor instead of the jumper reads about 1 V, and Decouple shows about 10k.
   - The wrong cell lights up: check that row's 595 output or that column's mux channel against the guide's wiring checklist.
   - A whole row block of 8 is dead: check that 595's power, OE and its SER input (the previous chip's QH′).
   - Columns 1–16, 17–32, 33–48 or 49–64 are all dead: check that mux's SIG, VCC, GND and EN.

## Serial output

One line each, on native USB:

```
M,18,64,<sat_mV>,<r1c1>,...,<r18c64>   every frame: column voltages in mV, row-major
C,3.30,4700,270                        every second: row drive V, pulldown Ω, row Ω
I,scan_ms=..,fps=..,dropped=..,sensor=BME280@0x76   every second: diagnostics
T,22.84                                every 2 s: BME280 temperature, °C
H,41.3                                 every 2 s: BME280 relative humidity, % (not on a BMP280)
```

`dropped` counts frames skipped because nothing was reading the port. `sensor` is `none@0x00` until a BME280 answers at 0x76 or 0x77; the firmware looks again every 2 s, so it can be plugged in while running. A BMP280 sold as a BME280 shows as `BMP280` and gives temperature only. To log, run `pio device monitor` and grep for `^M,`.

## Tuning

Constants at the top of `src/main.cpp`:

| Constant | Controls |
|---|---|
| `FRAME_INTERVAL_MS` | Frame-rate cap (33 ms = 30 frames/s). The scan itself takes ~66 ms (15 frames/s) with 4 samples: ~57 ms was measured on the breadboard with 54 columns, and 64 adds ten more reads per row. The `I` line's `scan_ms` shows the real figure. |
| `ROW_SETTLE_US` | Wait after switching rows (100 µs). Every column moves when the row changes, so a large mat with a lot of capacitance may need more: raise it until readings stop changing. |
| `MUX_SETTLE_US` | Wait after switching the mux channel, before the first ADC pin is read (20 µs). The other three pins are read 50+ µs later. Raise it if a pressed column bleeds into the next column on the same mux; a large mat's capacitance slows that settling. |
| `ADC_SAMPLES` | ADC conversions averaged per cell (4). Each takes ~12.6 µs, which is the ADC's own speed, so a scan is about 1152 × samples × 12.6 µs + 8 ms of settling: 2 samples ≈ 27 frames/s, 8 ≈ 8. Fewer samples mean more noise for Decouple to amplify. |

## Pins

All on the devboard's 3V3/GPIO4…GND header; the source of truth is the `GPIO` table in `breadboard_18x64/design.py`, copied into `include/board.h`.

| GPIO | Signal |
|---|---|
| 4, 5, 6, 7 | mux A–D SIG (ADC1 ch 3–6) |
| 15, 16, 17, 18 | S0–S3, shared by all four muxes |
| 8, 9, 10, 11 | 595 SER, SRCLK, RCLK, OE (OE has a 10 kΩ pull-up) |
| 12, 13 | BME280 SCL, SDA (I2C, 100 kHz) |

This is not the PCB's map (`../include/pins.h`). On the PCB, GPIO15/17/18 are SD_CS and I2C, and the mux selects are GPIO4–7.
