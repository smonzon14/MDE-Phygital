// 18 x 64 pressure-mat scanner for the ESP32-S3-N16R8 devboard (breadboard build).
//
// Hardware (breadboard_18x64/; GPIO map in include/board.h):
//   rows     3x SN74HC595N chained U1 -> U2 -> U3, each output through 220R to a
//            mat row
//   columns  4x CD74HC4067 breakouts with shared S0-S3 and EN tied low; every
//            column has a 4.7k pulldown; each mux SIG goes to its own ADC1 pin
//
// Same scan as firmware/demo: drive one row high (the others sit low) and read
// every column. The muxes share their selects, so one channel switch puts four
// columns (c, c+16, c+32, c+48) on the four ADC pins at once.
//
// Output, on native USB serial and on Bluetooth LE (include/ble_link.h; the BLE
// side sends the same lines, with frames compressed). One line each:
//   M,<rows>,<cols>,<sat_mV>,<r0c0>,...,<r17c63>  every frame: column voltages in
//                                                 mV (eFuse-calibrated), row-major
//   C,<row_V>,<pulldown_ohms>,<row_ohms>          every second: the circuit values
//                                                 the viewer's Decouple solve needs
//   I,scan_ms=..,fps=..,dropped=..,sensor=..,ble=..  every second: diagnostics
//                                                 (also adc_stalls: ADC conversions that never
//                                                 finished since boot; reset: why it last booted)
//   P,<dBm>                                       reply to a P command (below)
//   R,<unix>                                      reply to an R command: the clock's new time
//   L,start / L,stop                              reply to an L command
// Input on USB: "P,<dBm>" sets the Bluetooth transmit power (-24..+21 dBm);
// "R,<unix seconds, UTC>" sets the PCB's real-time clock; "L,start" / "L,stop"
// flash the PCB's LED (MDE Capture sends them when a take starts and stops).
//
// PCB build only (BOARD_PCB, env:pcb): the status LED D1 is solid while the
// board is powered. It blinks once (300 ms) when the board has finished booting,
// once quickly (100 ms) on L,start and twice quickly on L,stop; nothing else.
// The I line adds the RV-3032 clock (include/rv3032.h):
//   rtc=ok|unset|none   unset = lost power with no backup cell: send an R command
//   rtc_utc=...         its time, UTC
//   rtc_backup=on|written|failed|unknown   switchover to the CR1220 cell, saved in
//                       the clock's EEPROM (written = this boot did it)
//   rtc_on_battery=0|1  it ran on the cell since its time was last set
//   rtc_temp=...        the clock chip's temperature sensor, degC (board temperature:
//                       the module and regulator warm it above the room)
//
// The radio's bursts corrupt ~1 ms of readings each (the breadboard's analog
// wires pass the antenna), so Bluetooth transmits at -12 dBm and stops
// advertising while a USB host is reading the stream.
//   T,<deg_C>                                     every 2 s: BME280 temperature
//   H,<%RH>                                       every 2 s: BME280 relative humidity
// ../demo/viewer/index.html reads M, C, T and H lines and ignores the rest.
#include <Arduino.h>
#include <atomic>
#include <Wire.h>
#include <driver/adc.h>
#include <driver/periph_ctrl.h>
#include <esp_adc_cal.h>
#include <esp_system.h>
#include <esp_timer.h>
#include <hal/adc_ll.h>

#include "ble_link.h"
#include "bme280.h"
#include "board.h"
#include "rv3032.h"
#include "sdcard.h"

namespace {

using matrix::COLS;
using matrix::ROWS;

constexpr uint32_t FRAME_INTERVAL_MS = 33;   // at most 30 frames/s; the scan takes longer
constexpr uint32_t ROW_SETTLE_US = 100;      // after latching a new row: every column moves
// After switching the mux channel, before the first ADC pin is read. The pins
// read after it get 50+ us more for free. Raise this if a pressed column bleeds
// into the next column on the same mux.
constexpr uint32_t MUX_SETTLE_US = 20;
constexpr uint8_t ADC_SAMPLES = 4;           // averaged per cell
constexpr uint32_t STATUS_INTERVAL_MS = 1000;
constexpr uint32_t ENV_INTERVAL_MS = 2000;   // BME280 lines
// Bluetooth stops advertising while a USB host reads the frames, and starts again
// this long after it stops (see blelink::allowAdvertising).
constexpr uint32_t USB_IDLE_MS = 2000;

constexpr uint8_t MUX_SELECT[] = {pins::MUX_S0, pins::MUX_S1, pins::MUX_S2, pins::MUX_S3};
constexpr uint8_t NUM_MUX = sizeof(matrix::ADC_PINS);
static_assert(ROWS * COLS <= blelink::MAX_CELLS, "frame too big for the BLE buffer");

uint16_t frame[ROWS][COLS];  // millivolts
uint16_t adcCeilingMv;       // what a saturated (4095) reading converts to
esp_adc_cal_characteristics_t adcCal;
adc1_channel_t adcChannel[NUM_MUX];  // ADC1 channel behind each mux's SIG pin
uint16_t mvFromRaw[4096];  // eFuse calibration, precomputed (it costs ~4 us per call)

// "M,18,64,3191" + ",dddd" per cell + ",seq=..,t_us=..,scan_us=.." + "\n". Static: too
// big for the loop task's stack.
char line[16 + ROWS * COLS * 5 + 64 + 1];

// The current frame's timing on the board's clock, sent with it on both links so a
// recorder can rebuild when each frame was scanned however late it arrives.
uint32_t frameSeq = 0;      // frames scanned since boot; the first is 1
int64_t frameStartUs = 0;   // esp_timer_get_time() when its scan started

uint32_t lastScanUs = 0, framesSent = 0, framesDropped = 0, lastStatusAt = 0, lastEnvAt = 0;
// The longest frame period (scan start to scan start) and scan in the current status interval: a frame-rate
// dip from anything (radio, SD card, a slow host) shows here, on every link.
uint32_t periodMaxUs = 0, scanMaxUs = 0;
uint32_t logMaxUs = 0, logSumUs = 0, logCount = 0;   // time the loop spends handing a frame to the recorder
int64_t prevFrameStartUs = 0;
uint32_t lastUsbFrameAt = 0;  // millis() of the last frame a USB host took
char command[48];             // USB input line being collected (D,get,<from>,<to> is ~28)
uint8_t commandLen = 0;
Bme280 bme;
#ifdef BOARD_PCB
Rv3032 rtc;
#endif

// Latch `row` (0-based) high and every other output low; row < 0 turns all off.
// The chain is U1 -> U2 -> U3, so U3's byte goes in first. MSB-first, so bit 0
// of each byte lands on QA.
void driveRow(int row) {
  for (int chip = matrix::NUM_595 - 1; chip >= 0; --chip) {
    const uint8_t bits = (row >= 0 && row / 8 == chip) ? uint8_t(1u << (row % 8)) : 0;
    shiftOut(pins::ROW_SER, pins::ROW_SRCLK, MSBFIRST, bits);
  }
  digitalWrite(pins::ROW_RCLK, HIGH);
  digitalWrite(pins::ROW_RCLK, LOW);
}

void selectChannel(uint8_t channel) {
  for (uint8_t bit = 0; bit < 4; ++bit) {
    digitalWrite(MUX_SELECT[bit], (channel >> bit) & 1);
  }
}

// ADC reads, measured on this board (Arduino core 2.0.17 / ESP-IDF 4.4.7):
//   analogRead     ~60 us  (redoes pinMode and the attenuation setup every call)
//   adc1_get_raw   ~22 us  (locks, power and calibration setup around each conversion)
//   convertRaw     ~12.6 us, the conversion itself; same values as adc1_get_raw to ~1 count
// convertRaw is adc1_get_raw's own conversion steps (IDF 4.4 adc_hal_convert plus
// the FSM reset after it) without the per-call setup. armAdc() runs that setup
// once per row: RTC controller, calibration code for our attenuation (all four
// pins share it). setup() keeps the ADC powered with adc_power_acquire().
//
// Both waits have a time limit. A conversion that never finishes would otherwise
// hang the scan for good (seen once on the PCB, right after a flash: the ADC's
// RTC-side controller stays stuck through the reboots that follow a crash).
constexpr uint32_t ADC_TIMEOUT_CYCLES = 240 * 200;  // 200 us at 240 MHz; a conversion takes ~12.6 us
uint32_t adcStalls = 0;                             // since boot, on the I line

int unstickAdc() {
  ++adcStalls;
  SENS.sar_meas1_ctrl2.meas1_start_sar = 0;
  adc_ll_rtc_reset();
  return 0;
}

inline int convertRaw(adc1_channel_t channel) {
  adc_ll_rtc_enable_channel(ADC_NUM_1, channel);
  const uint32_t t0 = ESP.getCycleCount();
  // adc_ll_rtc_start_convert(), with a limit on its wait for the controller
  while (HAL_FORCE_READ_U32_REG_FIELD(SENS.sar_slave_addr1, meas_status) != 0) {
    if (ESP.getCycleCount() - t0 > ADC_TIMEOUT_CYCLES) return unstickAdc();
  }
  SENS.sar_meas1_ctrl2.meas1_start_sar = 0;
  SENS.sar_meas1_ctrl2.meas1_start_sar = 1;
  while (!adc_ll_rtc_convert_is_done(ADC_NUM_1)) {
    if (ESP.getCycleCount() - t0 > ADC_TIMEOUT_CYCLES) return unstickAdc();
  }
  const int raw = adc_ll_rtc_get_convert_value(ADC_NUM_1);
  adc_ll_rtc_reset();
  return raw;
}

void armAdc() { adc1_get_raw(adcChannel[0]); }

// No discarded read: switching straight from a pin at ~0.3 V to one at 0 V read
// 0.0-0.4 counts, the same as reading the 0 V pin on its own.
uint16_t readMv(adc1_channel_t channel) {
  uint32_t sum = 0;
  for (uint8_t i = 0; i < ADC_SAMPLES; ++i) {
    sum += convertRaw(channel);
  }
  return mvFromRaw[(sum + ADC_SAMPLES / 2) / ADC_SAMPLES];
}

void scanMatrix() {
  for (uint8_t r = 0; r < ROWS; ++r) {
    driveRow(r);
    armAdc();
    delayMicroseconds(ROW_SETTLE_US);
    for (uint8_t ch = 0; ch < matrix::MUX_CHANNELS; ++ch) {
      selectChannel(ch);
      delayMicroseconds(MUX_SETTLE_US);
      for (uint8_t m = 0; m < NUM_MUX; ++m) {
        const uint8_t c = m * matrix::MUX_CHANNELS + ch;
        if (c < COLS) frame[r][c] = readMv(adcChannel[m]);
      }
    }
  }
  driveRow(-1);  // all rows low between frames
}

char* appendUint(char* p, uint32_t v) {
  char digits[10];
  int n = 0;
  do {
    digits[n++] = char('0' + v % 10);
    v /= 10;
  } while (v);
  while (n) *p++ = digits[--n];
  return p;
}

char* appendUint64(char* p, uint64_t v) {
  char digits[20];
  int n = 0;
  do {
    digits[n++] = char('0' + v % 10);
    v /= 10;
  } while (v);
  while (n) *p++ = digits[--n];
  return p;
}

char* appendText(char* p, const char* text) {
  while (*text) *p++ = *text++;
  return p;
}

// USB output runs entirely on core 0: the driver's interrupt and every write. The USB driver touches the
// port's hardware buffer from the writing side as well as from its interrupt, and when those are on different
// cores it loses data (measured 2026-11-29: interrupt on core 0 + writes from the scan loop on core 1 missed
// ~20 frames a minute; interrupt on core 1 + SD downloads written from core 0 corrupted them). So the scan loop
// only copies each line into a buffer here (a few us), and a task on core 0 writes it out; core 1 just scans,
// and USB traffic (live frames, or an SD download at ~0.7 MB/s) never slows the scan.
namespace usbout {
constexpr size_t CAPACITY = 24 * 1024;      // ~4 frames
uint8_t buffer[CAPACITY];
std::atomic<uint32_t> head{0}, tail{0};     // single producer (the scan loop), single consumer (the task)
std::atomic<bool> hostReading{false};       // a USB host is taking what we send (from the driver, on core 0)
TaskHandle_t task = nullptr;

// All or nothing, never waits: a host that can't keep up loses whole lines, never half of one.
bool push(const char* text, size_t n) {
  const uint32_t h = head.load(std::memory_order_relaxed);
  if (CAPACITY - (h - tail.load(std::memory_order_acquire)) < n) return false;
  const size_t at = h % CAPACITY, first = min(n, CAPACITY - at);
  memcpy(buffer + at, text, first);
  memcpy(buffer, text + first, n - first);
  head.store(h + uint32_t(n), std::memory_order_release);
  xTaskNotifyGive(task);
  return true;
}

bool empty() { return head.load(std::memory_order_acquire) == tail.load(std::memory_order_acquire); }

void run(void* starter) {
  Serial.setTxBufferSize(16384);  // must precede begin(); holds ~3 frames
  Serial.begin(115200);           // here, so the driver's interrupt is on core 0 with its only writers
  xTaskNotifyGive(static_cast<TaskHandle_t>(starter));
  for (;;) {
    ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(5));
    hostReading = HWCDC::isConnected();   // false once the host stops reading (the driver's 100 ms timeout)
    uint32_t t = tail.load(std::memory_order_relaxed);
    const uint32_t h = head.load(std::memory_order_acquire);
    while (t != h) {
      const size_t at = t % CAPACITY, n = min<size_t>(h - t, CAPACITY - at);
      const size_t w = Serial.write(buffer + at, n);   // waits while the host reads slower than we write
      t += uint32_t(w ? w : n);                        // nothing taken (no host): drop it, never stall
      tail.store(t, std::memory_order_release);
    }
  }
}

void begin() {
  xTaskCreatePinnedToCore(run, "usb_out", 4096, xTaskGetCurrentTaskHandle(), 3, &task, 0);
  ulTaskNotifyTake(pdTRUE, portMAX_DELAY);   // Serial is up
}
}  // namespace usbout

// Sends a whole line or nothing, so the scan never blocks on a host that isn't
// reading and the viewer never sees half a frame. True if it's on its way to a host that is reading.
bool sendLine(const char* text, size_t n) {
#ifdef BOARD_PCB
  if (sdcard::usbBusy()) return false;   // a D,get owns the USB port
#endif
  if (!usbout::hostReading) return false;
  return usbout::push(text, n);
}

// Status and sensor lines go to both links.
void sendText(const char* text, int n) {
  if (n <= 0) return;
  sendLine(text, n);
  blelink::sendLine(text, n);
#ifdef BOARD_PCB
  sdcard::logLine(text, size_t(n));      // into the recording's .txt as well
#endif
}

bool sendFrame() {
  char* p = line;
  *p++ = 'M';
  *p++ = ',';
  p = appendUint(p, ROWS);
  *p++ = ',';
  p = appendUint(p, COLS);
  *p++ = ',';
  p = appendUint(p, adcCeilingMv);
  for (uint8_t r = 0; r < ROWS; ++r) {
    for (uint8_t c = 0; c < COLS; ++c) {
      *p++ = ',';
      p = appendUint(p, frame[r][c]);
    }
  }
  p = appendText(p, ",seq=");
  p = appendUint(p, frameSeq);
  p = appendText(p, ",t_us=");
  p = appendUint64(p, uint64_t(frameStartUs));
  p = appendText(p, ",scan_us=");
  p = appendUint(p, lastScanUs);
  *p++ = '\n';
  return sendLine(line, p - line);
}

#ifdef BOARD_PCB
// The I line's clock fields, appended at `out`. A clock that didn't answer at
// boot is looked for again each time.
int formatRtc(char* out, size_t size) {
  if (!rtc.present() && !rtc.begin(Wire)) return snprintf(out, size, ",rtc=none");
  Rv3032::Reading r;
  const int64_t before = esp_timer_get_time();
  if (!rtc.read(r)) return snprintf(out, size, ",rtc=none");
  sdcard::clock(r.unix, r.hundredths, (before + esp_timer_get_time()) / 2, r.valid);   // names / times recordings
  char utc[21];
  Rv3032::formatUtc(r.unix, utc);
  return snprintf(out, size, ",rtc=%s,rtc_utc=%s,rtc_backup=%s,rtc_on_battery=%d,rtc_temp=%.1f",
                  r.valid ? "ok" : "unset", utc, Rv3032::backupName(rtc.backup()), r.ranOnBattery ? 1 : 0,
                  r.temp16 / 16.0f);
}

// Status LED D1: rests on while the board is powered; a pattern turns it off
// `count` times. A small task plays them, so their timing doesn't depend on the
// ~66 ms scan loop, and queues them, so a quick start + stop shows both.
namespace led {
struct Pattern {
  uint8_t count;
  uint16_t offMs;
  uint16_t onMs;  // between blinks
};
constexpr Pattern BOOT = {1, 300, 0};           // setup() finished
constexpr Pattern RECORD_START = {1, 100, 0};   // L,start
constexpr Pattern RECORD_STOP = {2, 100, 150};  // L,stop
constexpr uint32_t GAP_MS = 300;                // on, after each pattern
QueueHandle_t queue = nullptr;

void run(void*) {
  Pattern p;
  for (;;) {
    if (xQueueReceive(queue, &p, portMAX_DELAY) != pdTRUE) continue;
    for (uint8_t i = 0; i < p.count; ++i) {
      if (i) vTaskDelay(pdMS_TO_TICKS(p.onMs));
      digitalWrite(pins::STATUS_LED, LOW);
      vTaskDelay(pdMS_TO_TICKS(p.offMs));
      digitalWrite(pins::STATUS_LED, HIGH);
    }
    vTaskDelay(pdMS_TO_TICKS(GAP_MS));
  }
}

void begin() {
  pinMode(pins::STATUS_LED, OUTPUT);
  digitalWrite(pins::STATUS_LED, HIGH);
  queue = xQueueCreate(4, sizeof(Pattern));
  xTaskCreatePinnedToCore(run, "led", 2048, nullptr, 1, nullptr, 0);
}

void play(const Pattern& p) {
  if (queue) xQueueSend(queue, &p, 0);
}
}  // namespace led
#endif

const char* resetName(esp_reset_reason_t r) {
  switch (r) {
    case ESP_RST_POWERON: return "power_on";
    case ESP_RST_EXT: return "pin";
    case ESP_RST_SW: return "software";
    case ESP_RST_PANIC: return "panic";
    case ESP_RST_INT_WDT: return "int_wdt";
    case ESP_RST_TASK_WDT: return "task_wdt";
    case ESP_RST_WDT: return "wdt";
    case ESP_RST_BROWNOUT: return "brownout";
    case ESP_RST_DEEPSLEEP: return "deep_sleep";
    default: return "other";
  }
}

void sendStatus(uint32_t now) {
  const float seconds = (now - lastStatusAt) / 1000.0f;
  char buf[352];
  int n = snprintf(buf, sizeof(buf), "C,%.2f,%lu,%lu\n", circuit::ROW_DRIVE_V,
                   static_cast<unsigned long>(circuit::PULLDOWN_OHMS),
                   static_cast<unsigned long>(circuit::ROW_OHMS));
  sendText(buf, n);
  const blelink::Stats ble = blelink::takeStats();
  n = snprintf(buf, sizeof(buf),
               "I,scan_ms=%.1f,fps=%.1f,dropped=%lu,sensor=%s@0x%02x,"
               "ble=%s,ble_fps=%.1f,ble_dropped=%lu,ble_kBps=%.1f,mtu=%u,ble_dbm=%d,adc_stalls=%lu,reset=%s,"
               "period_max_ms=%.1f,scan_max_ms=%.1f",
               lastScanUs / 1000.0f, framesSent / seconds, static_cast<unsigned long>(framesDropped),
               bme.chip(), bme.address(), ble.active ? "on" : (ble.advertising ? "adv" : "off"),
               ble.frames / seconds, static_cast<unsigned long>(ble.dropped), ble.bytes / seconds / 1000.0f,
               unsigned(ble.mtu), int(ble.dbm), static_cast<unsigned long>(adcStalls),
               resetName(esp_reset_reason()), periodMaxUs / 1000.0f, scanMaxUs / 1000.0f);
  periodMaxUs = scanMaxUs = 0;
#ifdef BOARD_PCB
  if (n > 0 && n < int(sizeof(buf))) n += formatRtc(buf + n, sizeof(buf) - n);
  if (n > 0 && n < int(sizeof(buf))) {
    const sdcard::State sd = sdcard::state();
    const sdcard::LogStats log = sdcard::logStats();
    n += sd == sdcard::State::Ready
             ? snprintf(buf + n, sizeof(buf) - n, ",sd=ok,sd_free_mb=%lu,sd_log=%s,sd_q=%lu,sd_drop=%lu,log_us=%lu/%lu",
                        static_cast<unsigned long>(sdcard::freeMb()),
                        !log.on ? "off" : log.live ? "live" : log.writing ? "on" : "wait",
                        static_cast<unsigned long>(log.buffered), static_cast<unsigned long>(log.dropped),
                        static_cast<unsigned long>(logCount ? logSumUs / logCount : 0), static_cast<unsigned long>(logMaxUs))
             : snprintf(buf + n, sizeof(buf) - n, ",sd=%s", sdcard::stateName(sd));
    logMaxUs = logSumUs = logCount = 0;
  }
#endif
  if (n > 0 && n < int(sizeof(buf)) - 1) {
    buf[n++] = '\n';
    buf[n] = 0;
  }
  sendText(buf, n);
  framesSent = 0;
  framesDropped = 0;
  lastStatusAt = now;
}

// Commands, one per line, on the USB port or written to the Bluetooth command
// characteristic:
//   P,<dBm>   Bluetooth transmit power (-24..+21, 3 dB steps); answers P,<applied dBm>
//   R,<unix>  PCB only: set the real-time clock (UTC seconds); answers R,<its time> or R,error
//   L,start   PCB only: one quick LED flash (a take started); L,stop: two. Answers the same line.
//   S,info | S,bench | S,mount   PCB only: the microSD card (include/sdcard.h); answers S,... lines
//   K,<token> clock ping, token = up to 20 digits: answers K,<token>,<board µs when it arrived>.
//             A recorder sends its own time as the token: the reply bounds the board's clock.
// rxUs: esp_timer_get_time() when the command arrived (BLE) or was read (USB).
void handleCommand(const char* command, int64_t rxUs, bool fromUsb) {
  if (command[0] == 'P' && command[1] == ',') {
    char buf[16];
    const int n = snprintf(buf, sizeof(buf), "P,%d\n", blelink::setTxPower(atoi(command + 2)));
    sendText(buf, n);
  } else if (command[0] == 'K' && command[1] == ',') {
    const char* token = command + 2;
    const size_t len = strlen(token);
    if (len == 0 || len > 20 || strspn(token, "0123456789") != len) return;
    char buf[48];
    char* p = appendText(buf, "K,");
    p = appendText(p, token);
    *p++ = ',';
    p = appendUint64(p, uint64_t(rxUs));
    *p++ = '\n';
    sendText(buf, p - buf);
  }
#ifdef BOARD_PCB
  else if (command[0] == 'R' && command[1] == ',') {
    Rv3032::Reading r;
    char buf[24];
    const bool ok = rtc.setUnix(strtoul(command + 2, nullptr, 10)) && rtc.read(r);
    const int n = ok ? snprintf(buf, sizeof(buf), "R,%lu\n", static_cast<unsigned long>(r.unix))
                     : snprintf(buf, sizeof(buf), "R,error\n");
    sendText(buf, n);
  } else if (command[0] == 'L' && command[1] == ',') {
    const bool start = strcmp(command + 2, "start") == 0, stop = strcmp(command + 2, "stop") == 0;
    if (start || stop) {
      led::play(start ? led::RECORD_START : led::RECORD_STOP);
      sendText(start ? "L,start\n" : "L,stop\n", start ? 8 : 7);
    }
  } else if ((command[0] == 'S' || command[0] == 'D') && command[1] == ',') {
    static const char unknown[] = "S,error,unknown command (S,info S,bench S,mount S,log,on|off D,list D,get D,abort)\n";
    if (!sdcard::request(command, fromUsb)) sendText(unknown, sizeof(unknown) - 1);
  }
#endif
}

void readCommands() {
  while (Serial.available()) {
    const char ch = char(Serial.read());
    if (ch != '\n' && ch != '\r') {
      if (commandLen < sizeof(command) - 1) command[commandLen++] = ch;
      continue;
    }
    command[commandLen] = 0;
    commandLen = 0;
    handleCommand(command, esp_timer_get_time(), true);
  }
  char fromBle[blelink::COMMAND_MAX];
  int64_t rxUs = 0;
  while (blelink::takeCommand(fromBle, sizeof(fromBle), &rxUs)) handleCommand(fromBle, rxUs, false);
}

// Temperature and humidity every ENV_INTERVAL_MS. A missing or unplugged sensor
// is looked for again each time (two quick address probes), so it can be added
// while running. A BMP280 has no humidity, so it only sends T.
void sendEnvironment() {
  if (!bme.address() && !bme.begin(Wire)) return;
  Bme280::Reading r;
  if (!bme.read(r)) return;
  char buf[24];
  int n = snprintf(buf, sizeof(buf), "T,%.2f\n", r.centiC / 100.0f);
  sendText(buf, n);
  if (r.hasHumidity) {
    n = snprintf(buf, sizeof(buf), "H,%.1f\n", r.humidityQ10 / 1024.0f);
    sendText(buf, n);
  }
}

}  // namespace

void setup() {
#ifdef BOARD_PCB
  led::begin();  // on from here while powered
#endif
  usbout::begin();   // USB on core 0 (see usbout)

  // Clear the chain with the outputs disabled, then enable them. The 10k pull-up
  // on OE has kept the rows off since power-up.
  pinMode(pins::ROW_OE_N, OUTPUT);
  digitalWrite(pins::ROW_OE_N, HIGH);
  pinMode(pins::ROW_SER, OUTPUT);
  pinMode(pins::ROW_SRCLK, OUTPUT);
  pinMode(pins::ROW_RCLK, OUTPUT);
  digitalWrite(pins::ROW_SRCLK, LOW);
  digitalWrite(pins::ROW_RCLK, LOW);
  driveRow(-1);
  digitalWrite(pins::ROW_OE_N, LOW);

  for (uint8_t pin : MUX_SELECT) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, LOW);
  }

  // The ADC's RTC-side controller keeps its state through a software reset (the
  // reboot after a crash), so start from a clean one.
  SENS.sar_meas1_ctrl2.meas1_start_sar = 0;
  adc_ll_rtc_reset();
  periph_module_reset(PERIPH_SARADC_MODULE);
  adc_power_acquire();  // keep the SAR ADC powered instead of cycling it on every read
  adc1_config_width(ADC_WIDTH_BIT_12);
  for (uint8_t m = 0; m < NUM_MUX; ++m) {
    adcChannel[m] = adc1_channel_t(digitalPinToAnalogChannel(matrix::ADC_PINS[m]));
    adc1_config_channel_atten(adcChannel[m], ADC_ATTEN_DB_12);  // ~0-3.1 V; also sets up the pad
  }

  // Characterize once; all four pins are on ADC1 at the same attenuation. The S3
  // stores two-point + curve-fit calibration in eFuse; chips without it fall back
  // to a default reference, which is less accurate but still usable.
  esp_adc_cal_characterize(ADC_UNIT_1, ADC_ATTEN_DB_12, ADC_WIDTH_BIT_12, 1100, &adcCal);
  for (uint32_t raw = 0; raw < 4096; ++raw) {
    mvFromRaw[raw] = esp_adc_cal_raw_to_voltage(raw, &adcCal);
  }
  adcCeilingMv = mvFromRaw[4095];

  Wire.begin(pins::I2C_SDA, pins::I2C_SCL, 100000);
  Wire.setTimeOut(20);  // ms; bounds the stall if the bus is ever stuck
  bme.begin(Wire);
#ifdef BOARD_PCB
  rtc.begin(Wire);  // also makes sure the backup-cell switchover is saved in its EEPROM
  {
    const uint64_t mac = ESP.getEfuseMac();   // the same name the board advertises over Bluetooth
    char name[16];
    snprintf(name, sizeof(name), "BedMat-%02X%02X", unsigned((mac >> 32) & 0xFF), unsigned((mac >> 40) & 0xFF));
    sdcard::begin(ROWS, COLS, name);   // its own task: card detect, mount, recording, commands
  }
#endif
  blelink::begin();
  lastStatusAt = lastEnvAt = millis();
#ifdef BOARD_PCB
  led::play(led::BOOT);
#endif
}

void loop() {
  const uint32_t start = millis();
#ifdef BOARD_PCB
  if (sdcard::usbBusy()) {
    if (usbout::empty()) sdcard::usbQuiet();   // everything we queued has gone out: the dump may start
    lastUsbFrameAt = millis();     // a host is reading USB: keep Bluetooth advertising off
  }
#endif
  ++frameSeq;
  frameStartUs = esp_timer_get_time();
  if (prevFrameStartUs) periodMaxUs = max(periodMaxUs, uint32_t(frameStartUs - prevFrameStartUs));
  prevFrameStartUs = frameStartUs;
  scanMatrix();
  lastScanUs = uint32_t(esp_timer_get_time() - frameStartUs);
  scanMaxUs = max(scanMaxUs, lastScanUs);
  uint8_t sent = 0;
  if (sendFrame()) {
    ++framesSent;
    lastUsbFrameAt = millis();
    sent |= 1;
  } else {
    ++framesDropped;
  }
  blelink::allowAdvertising(millis() - lastUsbFrameAt > USB_IDLE_MS);
  readCommands();
#ifdef BOARD_PCB
  char sdReply[200];
  while (sdcard::takeMessage(sdReply, sizeof(sdReply))) {
    const size_t len = strlen(sdReply);
    sdReply[len] = '\n';
    sendText(sdReply, int(len + 1));
  }
#endif
  if (blelink::active() && blelink::sendFrame(&frame[0][0], ROWS, COLS, adcCeilingMv, {frameSeq, frameStartUs, lastScanUs}))
    sent |= 2;
#ifdef BOARD_PCB
  // The card records only while no computer receives live frames: no Bluetooth viewer connected, and this frame
  // didn't go out on USB (a host that stops reading makes the very next frame offline). While live, the card
  // is never written; what it holds covers the times nothing was connected.
  const bool live = (sent & 1) || blelink::active();
  sdcard::setLive(live);
  if (!live) {
    const int64_t a = esp_timer_get_time();
    sdcard::logFrame({frameSeq, frameStartUs, lastScanUs, adcCeilingMv, sent}, &frame[0][0]);   // a copy; never waits
    const uint32_t d = uint32_t(esp_timer_get_time() - a);
    logMaxUs = max(logMaxUs, d);
    logSumUs += d;
    ++logCount;
  }
#endif

  const uint32_t now = millis();
  if (now - lastStatusAt >= STATUS_INTERVAL_MS) sendStatus(now);
  if (now - lastEnvAt >= ENV_INTERVAL_MS) {
    sendEnvironment();
    lastEnvAt = now;
  }

  const uint32_t elapsed = millis() - start;
  if (elapsed < FRAME_INTERVAL_MS) delay(FRAME_INTERVAL_MS - elapsed);
}
