# 18 × 64 mat scanner

Firmware for the breadboard build in `../../breadboard_18x64`: 3× SN74HC595N drive the 18 rows through 220 Ω, and 4× CD74HC4067 breakouts read the 64 columns across 4.7 kΩ pulldowns. It streams every frame over USB and over Bluetooth LE to the same browser viewer as the demo (`../demo/viewer/index.html`).

## Run it

```sh
cd firmware/mat18x64
pio run -t upload
```

For the 18×64 PCB (`../../pcb_18x64_jst`, ESP32-S3-WROOM-1-N16R2), use `pio run -e pcb -t upload` instead: same pins, but the module has 2 MB quad PSRAM rather than the devboard's 8 MB octal. A new board's flash is blank, so until the first upload it restarts every couple of seconds and drops off USB; the upload still catches it, no BOOT button needed. Close MDE Capture first, since it opens the port as soon as it appears.

On the PCB only:
- **Status LED (D1):** solid while the board is powered. It blinks once (300 ms) when the board has finished booting, flashes once quickly when MDE Capture starts a take and twice when it stops one. MDE Capture sends `L,start` / `L,stop` over USB for that; the board answers the same line.
- **Real-time clock (U11, RV-3032):** from the factory it doesn't switch to the CR1220 cell, so it stops whenever USB power goes. At every boot the firmware checks the clock's EEPROM and, only if needed, saves the switchover setting there (level switching to the cell, no charging). Set the time once over USB with `R,<unix seconds, UTC>`; the board answers `R,<its new time>`. The `I` line then carries `rtc=ok|unset|none`, `rtc_utc` (the clock's time, UTC), `rtc_backup` (`on` once saved; `written` on the boot that saved it) `rtc_on_battery` (1 once it has run on the cell since the time was set) and `rtc_temp` (the clock chip's temperature sensor, °C; it sits on the board, so it reads a degree or two above the room, and MDE Capture shows it on the mat card as "board … °C"). `rtc=unset` means it lost power with no working cell: set the time again.

- **microSD card (J2):** 4-bit SDMMC; insert or remove it while the board runs. The board mounts it within about a second, and the `I` line reports `sd=`:
  - `none`: no card;
  - `mounting`;
  - `ok,sd_free_mb=…`: ready;
  - `nofs`: the card answers but has no FAT volume. Format it FAT32, see below;
  - `error`: the card didn't start up. Reseat it.

  - **It records only while no computer receives live frames:** no Bluetooth viewer connected, and the frame didn't go out on USB. While anything streams live, the board never writes to the card, so live streaming pays nothing for it. That covers every stretch with nothing connected; frames a live link skips while connected are not on the card.
  - **Files:** `/mat/<YYYYMMDD>/<HHMMSS>.bin`, one per hour, named in UTC from the real-time clock. Each has a 512-byte header (with the board clock and UTC time at the RTC reading), then fixed 2,328-byte records: frame number, board µs at scan start, scan µs, ADC ceiling, which links it went out on, then 18 × 64 mV. Next to each is a `.txt` with the board's text lines. Formats: `include/sdcard.h`.
  - **Card full:** the oldest hour is deleted when free space falls below 2% (at least 16 MB).
  - **The frame buffer:** frames wait in 128 kB of internal RAM (56 frames, about 3.7 s) while the card writes in batches from core 0. Cards pause now and then (the longest measured was 0.68 s), and the buffer rides through.
  - **Getting data off happens only when you ask, over USB**, with `tools/cineremote_sync/mat_sd.py`:
    - `list`;
    - `get --from … --to …` or `--all`;
    - `show <folder>`.

    During a download the board sends no live frames on USB (Bluetooth carries on), and keeps recording if nothing else is live. About 0.65 MB/s: an hour of recording takes about 3 minutes. Every block is checksummed, and a damaged transfer keeps nothing.

  Commands, on USB or Bluetooth:
  - `S,info`: type, name, size, free space, file system, cluster size, bus clock, frame buffer, free internal RAM;
  - `S,bench`: writes and reads a 4 MB test file and reports kB/s and the longest single write, then deletes it;
  - `S,mount`: retry after an error;
  - `S,log,on` / `S,log,off`: recording on or off (kept across reboots; on by default);
  - `D,list`;
  - `D,get,<from_unix>,<to_unix>` (USB only; `0,0` = everything);
  - `D,abort`.

  `D,…` replies: see `include/sdcard.h`.

  Measured on 2026-11-29: tests, 18 × 64 PCB, SanDisk 16 GB card, empty mat.
  - **Live stream, nothing recording (the rule above):** 15.40 fps, no USB frames missed.
  - **If the board recorded while streaming** (`S,log,on` with a link up, before the rule): −0.1% frame rate. The scan loop's copy of each frame takes 14 µs; the rest is the card's DMA during the scan.
  - **During a download:** the scan slows by 1.5%.
  - **Why all USB output runs on core 0:** the USB driver loses data when the code writing to it and its interrupt are on different cores. With all USB output on core 0, the scan core does nothing but scan.

  To measure any change: `tools/fps_probe.py`. It runs A/B phases over USB and reports frame rate, frame period p50/p99/max, missed frames, scan time and Bluetooth drops.

### Formatting the microSD card

The card must be **FAT32**. The Arduino core's FAT driver has no exFAT, and cards of 64 GB and up ship as exFAT. A 16–32 GB microSDHC "High Endurance" card, made for continuous recording, is the best fit: the mat writes about 35 kB/s (about 125 MB an hour, so 32 GB lasts over a week). On the Mac:

1. Put the card in (with an adapter) and find it: `diskutil list external`. Check the size so you pick the card, not another disk. Note its `/dev/diskN`.
2. `diskutil eraseDisk FAT32 MATSD MBRFormat /dev/diskN`. **This erases the card.** The name must be 11 characters or fewer.
   - In Disk Utility instead: View ▸ Show All Devices, select the card itself (not its volume), Erase, format **MS-DOS (FAT)**, scheme **Master Boot Record**.
3. Eject it, put it in the board, and check that the `I` line says `sd=ok`.

The SD Association's SD Card Formatter is fine for cards up to 32 GB, but it formats bigger ones as exFAT, which the board can't read.

Use the devboard's **USB** (native) port. Then open `../demo/viewer/index.html` in Chrome or Edge, click **Connect USB**, and pick **USB JTAG/serial debug unit**. Close `pio device monitor` first; only one program can hold the port.

## Bluetooth

The board also advertises over Bluetooth LE as **BedMat-XXXX** (the last four hex digits of its MAC), so the laptop needs no cable and no Wi-Fi network. Power the board from any USB charger or power bank. In the viewer click **Connect Bluetooth** and pick BedMat-XXXX. The first time, macOS asks whether Chrome may use Bluetooth (System Settings → Privacy & Security → Bluetooth). If the link drops, the viewer reconnects every 2 s while the page stays open; after a reload, click the button again. If the button does nothing on a page opened as a file, serve the folder instead: `python3 -m http.server --directory ../demo/viewer` and open http://localhost:8000.

- One viewer at a time. USB keeps working alongside it, and the viewer uses one link at a time: connecting one disconnects the other.
- Frames are compressed (`include/ble_link.h`): cells under 20 mV go out as 0, so an empty mat is 14 bytes a frame and a fully pressed one ~2.3 kB. The viewer's noise floor (50 mV by default) hides those cells anyway.
- **The radio adds noise.** Each transmit burst corrupts about 1 ms of the scan: on the breadboard the analog wires pass right by the antenna. Measured with someone on the mat: with the radio off, no cell was ever more than 40 mV off; while advertising, about 31 cells per frame were, as a band of 1–2 rows sweeping from R18 to R1; with a viewer connected over Bluetooth at +9 dBm, about 120. So the firmware transmits at −12 dBm (the radio's default is +9; `BLE_TX_DBM` in `src/ble_link.cpp`, or `P,<dBm>` on the USB port at run time, −24 to +21 in 3 dB steps) and **stops advertising while a USB host is reading the frames**, resuming 2 s after it stops. So while the viewer (or `pio device monitor`) reads USB, the board can't be found over Bluetooth: disconnect USB in the viewer first.
- If the link is slower than the scan, frames are skipped, never delayed: the viewer's fps drops, and `ble_dropped` on the `I` line counts them. Expect the full scan rate at arm's length; walls and distance lower it.
- Check the at-rest noise (Empty mat, below) with Bluetooth connected: the radio's current bursts share the 3V3 supply with the mat.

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
M,18,64,<sat_mV>,<r1c1>,...,<r18c64>,seq=<n>,t_us=<µs>,scan_us=<µs>   every frame: column voltages in mV, row-major, then its timing
C,3.30,4700,270                        every second: row drive V, pulldown Ω, row Ω
I,scan_ms=..,fps=..,dropped=..,sensor=BME280@0x76,ble=on,ble_fps=..,ble_dropped=..,ble_kBps=..,mtu=..,ble_dbm=-12   every second
T,22.84                                every 2 s: BME280 temperature, °C
H,41.3                                 every 2 s: BME280 relative humidity, % (not on a BMP280)
```

Every frame carries the board's own timing, so a recorder can tell when it was scanned however late it arrives (over Bluetooth that varies by 100 ms and more): `seq` is the frame number since boot (a gap means frames were skipped), `t_us` the board's clock (µs since boot, `esp_timer_get_time()`) when the scan started, `scan_us` how long the scan took (the 18 rows are read one after another across it). Over Bluetooth the same three values come first in each frame message (`S`, see `include/ble_link.h`). MDE Capture keeps them in every take and pings the board's clock once a second during a take with `K,<number>`; the board answers `K,<number>,<its clock in µs when the ping arrived>` on the link it came from. Together these pin each frame to the take's clock within about ±3 to 4 ms (`tools/cineremote_sync/mat_time.py`). Firmware from before 2026-11-25 sends neither.

`dropped` counts frames skipped because nothing was reading the USB port. `period_max_ms` and `scan_max_ms` are the longest frame period (scan start to scan start) and the longest scan in the last second: a frame-rate dip from anything shows there, on every link. On the PCB, `sd=` is the card (`none`, `mounting`, `ok`, `nofs`, `error`), and with a card:
- `sd_free_mb`;
- `sd_log`: `on` = recording, `live` = paused because a computer is connected, `off`, `wait` = no clock or file yet;
- `sd_q`: frames waiting in RAM;
- `sd_drop`: frames lost because the buffer was full (should stay 0);
- `log_us`: the scan loop's mean/max time handing a frame to the recorder. `adc_stalls` counts ADC conversions that never finished since boot (each is skipped after 200 µs instead of hanging the scan; it should stay 0), and `reset` says why the board last started (`panic` or `int_wdt` means it crashed). `ble` is `on` while a viewer is connected over Bluetooth, `adv` while advertising, and `off` while advertising is paused for USB; `ble_dbm` is the transmit power; `ble_fps`, `ble_dropped` and `ble_kBps` are that link's frames sent, frames skipped and throughput per second, and `mtu` its packet size (bigger is faster). Over Bluetooth the same lines arrive, with frames in the compact form. `sensor` is `none@0x00` until a BME280 answers at 0x76 or 0x77; the firmware looks again every 2 s, so it can be plugged in while running. A BMP280 sold as a BME280 shows as `BMP280` and gives temperature only. To log, run `pio device monitor` and grep for `^M,`.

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
