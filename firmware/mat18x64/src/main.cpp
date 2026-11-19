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
//   P,<dBm>                                       reply to a P command (below)
// Input on USB: "P,<dBm>" sets the Bluetooth transmit power (-24..+21 dBm).
//
// The radio's bursts corrupt ~1 ms of readings each (the breadboard's analog
// wires pass the antenna), so Bluetooth transmits at -12 dBm and stops
// advertising while a USB host is reading the stream.
//   T,<deg_C>                                     every 2 s: BME280 temperature
//   H,<%RH>                                       every 2 s: BME280 relative humidity
// ../demo/viewer/index.html reads M, C, T and H lines and ignores the rest.
#include <Arduino.h>
#include <Wire.h>
#include <driver/adc.h>
#include <esp_adc_cal.h>
#include <hal/adc_ll.h>

#include "ble_link.h"
#include "bme280.h"
#include "board.h"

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

// "M,18,64,3191" + ",dddd" per cell + "\n". Static: too big for the loop task's stack.
char line[16 + ROWS * COLS * 5 + 1];

uint32_t lastScanUs = 0, framesSent = 0, framesDropped = 0, lastStatusAt = 0, lastEnvAt = 0;
uint32_t lastUsbFrameAt = 0;  // millis() of the last frame a USB host took
char command[24];             // USB input line being collected
uint8_t commandLen = 0;
Bme280 bme;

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
inline int convertRaw(adc1_channel_t channel) {
  adc_ll_rtc_enable_channel(ADC_NUM_1, channel);
  adc_ll_rtc_start_convert(ADC_NUM_1, channel);
  while (!adc_ll_rtc_convert_is_done(ADC_NUM_1)) {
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

// Sends a whole line or nothing, so the scan never blocks on a host that isn't
// reading and the viewer never sees half a frame.
bool sendLine(const char* text, size_t n) {
  if (Serial.availableForWrite() < int(n)) return false;
  Serial.write(reinterpret_cast<const uint8_t*>(text), n);
  return true;
}

// Status and sensor lines go to both links.
void sendText(const char* text, int n) {
  if (n <= 0) return;
  sendLine(text, n);
  blelink::sendLine(text, n);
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
  *p++ = '\n';
  return sendLine(line, p - line);
}

void sendStatus(uint32_t now) {
  const float seconds = (now - lastStatusAt) / 1000.0f;
  char buf[160];
  int n = snprintf(buf, sizeof(buf), "C,%.2f,%lu,%lu\n", circuit::ROW_DRIVE_V,
                   static_cast<unsigned long>(circuit::PULLDOWN_OHMS),
                   static_cast<unsigned long>(circuit::ROW_OHMS));
  sendText(buf, n);
  const blelink::Stats ble = blelink::takeStats();
  n = snprintf(buf, sizeof(buf),
               "I,scan_ms=%.1f,fps=%.1f,dropped=%lu,sensor=%s@0x%02x,"
               "ble=%s,ble_fps=%.1f,ble_dropped=%lu,ble_kBps=%.1f,mtu=%u,ble_dbm=%d\n",
               lastScanUs / 1000.0f, framesSent / seconds, static_cast<unsigned long>(framesDropped),
               bme.chip(), bme.address(), ble.active ? "on" : (ble.advertising ? "adv" : "off"),
               ble.frames / seconds, static_cast<unsigned long>(ble.dropped), ble.bytes / seconds / 1000.0f,
               unsigned(ble.mtu), int(ble.dbm));
  sendText(buf, n);
  framesSent = 0;
  framesDropped = 0;
  lastStatusAt = now;
}

// Commands on the USB port, one per line:
//   P,<dBm>   Bluetooth transmit power (-24..+21, 3 dB steps); answers P,<applied dBm>
void readCommands() {
  while (Serial.available()) {
    const char ch = char(Serial.read());
    if (ch != '\n' && ch != '\r') {
      if (commandLen < sizeof(command) - 1) command[commandLen++] = ch;
      continue;
    }
    command[commandLen] = 0;
    commandLen = 0;
    if (command[0] == 'P' && command[1] == ',') {
      char buf[16];
      const int n = snprintf(buf, sizeof(buf), "P,%d\n", blelink::setTxPower(atoi(command + 2)));
      sendText(buf, n);
    }
  }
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
  Serial.setTxBufferSize(16384);  // must precede begin(); holds ~3 frames
  Serial.begin(115200);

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
  blelink::begin();
  lastStatusAt = lastEnvAt = millis();
}

void loop() {
  const uint32_t start = millis();
  const uint32_t t0 = micros();
  scanMatrix();
  lastScanUs = micros() - t0;
  if (sendFrame()) {
    ++framesSent;
    lastUsbFrameAt = millis();
  } else {
    ++framesDropped;
  }
  blelink::allowAdvertising(millis() - lastUsbFrameAt > USB_IDLE_MS);
  readCommands();
  if (blelink::active()) blelink::sendFrame(&frame[0][0], ROWS, COLS, adcCeilingMv);

  const uint32_t now = millis();
  if (now - lastStatusAt >= STATUS_INTERVAL_MS) sendStatus(now);
  if (now - lastEnvAt >= ENV_INTERVAL_MS) {
    sendEnvironment();
    lastEnvAt = now;
  }

  const uint32_t elapsed = millis() - start;
  if (elapsed < FRAME_INTERVAL_MS) delay(FRAME_INTERVAL_MS - elapsed);
}
