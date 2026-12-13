# bed_exit_v2 firmware

PlatformIO project for the ESP32-S3-N16R8 devboard. The board has 16 MB of QIO flash and 8 MB of octal PSRAM. The bed_exit_v2 PCB uses the same module (U1, ESP32-S3-WROOM-1-N16R8), so firmware built here also runs on the PCB.

## Layout

| Path | Contents |
|---|---|
| `platformio.ini` | Build environments. `devkit` is the default. |
| `boards/esp32-s3-devkitc-1-n16r8.json` | Custom board definition. Stock PlatformIO only ships the N8 (no PSRAM) DevKitC-1. |
| `include/pins.h` | GPIO map from the KiCad netlist, plus the matrix geometry (77 rows × 19 cols). |
| `src/main.cpp` | Bring-up sketch. It prints chip, flash, and PSRAM info and blinks the onboard RGB LED. |
| `demo/` | Standalone 3 × 5 matrix demo (one 595 + one 4067) with a browser heatmap viewer. See `demo/README.md`. |
| `mat18x64/` | Standalone scanner for the 18 × 64 breadboard build (`../breadboard_18x64`). Streams over USB and Bluetooth LE to the demo's viewer. See `mat18x64/README.md`. |

## Build / flash / monitor

```sh
cd firmware
pio run                  # build
pio run -t upload        # flash
pio device monitor       # serial @ 115200
```

You can also open the `firmware/` folder directly in VS Code with the PlatformIO IDE extension.

**Use the devboard's native USB port** (labeled `USB`, not `UART`/`COM`). `ARDUINO_USB_CDC_ON_BOOT=1` routes `Serial` to native USB, the same as on the PCB. UART0 is still available as `Serial0`. If an upload won't start, hold BOOT, tap RST, then release BOOT.

On boot you should see `Flash: 16 MB` and roughly `PSRAM: 8192 KB`. A PSRAM warning means the board definition's `memory_type` isn't `qio_opi`.

## Breadboarding with the devboard

Wire peripherals to the GPIOs in `include/pins.h` so the same code runs on the PCB. Watch for these devboard conflicts:

- **GPIO35–37** are used by the octal PSRAM on N16R8 modules. Don't use them (the PCB doesn't).
- **GPIO38 (SYNC_LED)** drives the onboard RGB LED on DevKitC-1 **v1.0** boards. v1.1 boards and most clones put the RGB LED on GPIO48. If yours is v1.0, set `DEVBOARD_RGB_PIN=38` and don't wire SYNC_LED.
- **GPIO0** is the BOOT button and **GPIO43/44** go to the devboard's USB-UART bridge. Both match the PCB's usage.

## Toolchain

Pinned to `espressif32@7.0.1`, which uses the Arduino-ESP32 core 2.0.17 (ESP-IDF 4.4). Moving to Arduino core 3.x requires the community `pioarduino` platform and some API changes (for example, `neopixelWrite` becomes `rgbLedWrite`).
