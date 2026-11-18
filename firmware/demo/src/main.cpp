// 3x5 pressure-matrix demo for the ESP32-S3-N16R8 devboard.
//
// Hardware (wiring table in README.md):
//   rows     74LVC595 QA..QC, each through 220R to a row line
//   columns  CD74HC4067 I0..I4, each with a 10k pulldown; COM -> ADC
// This is the top-left 3x5 corner of the bed_exit_v2 matrix on the PCB's GPIOs
// (include/pins.h): rows = DRV1..3 from U4, columns = COL1..5 into U14.
//
// The scan drives one row high at a time (the others sit low) and reads each
// column through the mux. An open intersection reads ~0; the lower the
// resistance between a row and a column, the higher the reading.
//
// Every frame goes out over native USB serial as one line of column voltages in
// millivolts (eFuse-calibrated), row-major, after the ADC's ceiling in mV:
//   M,<rows>,<cols>,<sat_mV>,<r0c0>,<r0c1>,...,<r2c4>
// viewer/index.html renders the stream as a heatmap and, with "Decouple" on,
// solves the resistor network to recover each cell's own resistance. The solve
// needs real voltages, which is why the firmware sends mV instead of counts.
#include <Arduino.h>
#include <esp_adc_cal.h>

#include "pins.h"

namespace {

constexpr uint8_t ROWS = 3;  // 74LVC595 QA..QC
constexpr uint8_t COLS = 5;  // CD74HC4067 I0..I4
static_assert(ROWS <= 8, "the demo drives a single 74LVC595");
static_assert(COLS <= 16, "the demo reads a single CD74HC4067");

constexpr uint32_t FRAME_INTERVAL_MS = 16;  // ~60 frames/s
constexpr uint32_t ROW_SETTLE_US = 20;      // after latching a new row
constexpr uint32_t MUX_SETTLE_US = 10;      // after switching the mux channel
constexpr uint8_t ADC_SAMPLES = 16;         // averaged per cell, after one discarded read

constexpr uint8_t MUX_SELECT[] = {pins::MUX_S0, pins::MUX_S1, pins::MUX_S2, pins::MUX_S3};

uint16_t frame[ROWS][COLS];  // millivolts
uint16_t adcCeilingMv;       // what a saturated (4095) reading converts to

esp_adc_cal_characteristics_t adcCal;

// Shift a byte into the 595 and latch it. MSB-first, so bit 0 lands on QA.
void driveRows(uint8_t bits) {
  shiftOut(pins::ROW_SER, pins::ROW_SRCLK, MSBFIRST, bits);
  digitalWrite(pins::ROW_RCLK, HIGH);
  digitalWrite(pins::ROW_RCLK, LOW);
}

void selectColumn(uint8_t channel) {
  for (uint8_t bit = 0; bit < 4; ++bit) {
    digitalWrite(MUX_SELECT[bit], (channel >> bit) & 1);
  }
}

uint16_t toMillivolts(uint32_t raw) {
  return esp_adc_cal_raw_to_voltage(raw, &adcCal);
}

uint16_t readColumnMv() {
  analogRead(pins::ADC_A);  // discard: lets the ADC sample cap settle on the new channel
  uint32_t sum = 0;
  for (uint8_t i = 0; i < ADC_SAMPLES; ++i) {
    sum += analogRead(pins::ADC_A);
  }
  return toMillivolts((sum + ADC_SAMPLES / 2) / ADC_SAMPLES);
}

void scanMatrix() {
  for (uint8_t r = 0; r < ROWS; ++r) {
    driveRows(1u << r);
    delayMicroseconds(ROW_SETTLE_US);
    for (uint8_t c = 0; c < COLS; ++c) {
      selectColumn(c);
      delayMicroseconds(MUX_SETTLE_US);
      frame[r][c] = readColumnMv();
    }
  }
  driveRows(0);  // all rows low between frames
}

// Sends one frame line, or drops it whole if the USB TX buffer can't take it
// (nothing on the host is reading). Never blocks the scan.
void sendFrame() {
  char line[24 + ROWS * COLS * 6];
  int n = snprintf(line, sizeof(line), "M,%u,%u,%u", unsigned(ROWS), unsigned(COLS),
                   unsigned(adcCeilingMv));
  for (uint8_t r = 0; r < ROWS; ++r) {
    for (uint8_t c = 0; c < COLS; ++c) {
      n += snprintf(line + n, sizeof(line) - n, ",%u", unsigned(frame[r][c]));
    }
  }
  line[n++] = '\n';
  if (Serial.availableForWrite() >= n) {
    Serial.write(reinterpret_cast<const uint8_t*>(line), n);
  }
}

}  // namespace

void setup() {
  Serial.setTxBufferSize(2048);  // must precede begin(); holds ~20 frames
  Serial.begin(115200);

  // Clear the shift register with its outputs disabled, then enable them.
  pinMode(pins::ROW_OE_N, OUTPUT);
  digitalWrite(pins::ROW_OE_N, HIGH);
  pinMode(pins::ROW_SER, OUTPUT);
  pinMode(pins::ROW_SRCLK, OUTPUT);
  pinMode(pins::ROW_RCLK, OUTPUT);
  digitalWrite(pins::ROW_SRCLK, LOW);
  digitalWrite(pins::ROW_RCLK, LOW);
  driveRows(0);
  digitalWrite(pins::ROW_OE_N, LOW);

  for (uint8_t pin : MUX_SELECT) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, LOW);
  }

  analogReadResolution(12);
  analogSetPinAttenuation(pins::ADC_A, ADC_11db);  // ~0-3.1 V full scale
  analogRead(pins::ADC_A);                         // configures ADC1 and the pad

  // Characterize once (analogReadMilliVolts() redoes this on every call). The
  // S3 stores two-point + curve-fit calibration in eFuse; chips without it fall
  // back to a default reference, which is less accurate but still usable.
  esp_adc_cal_characterize(ADC_UNIT_1, ADC_ATTEN_DB_12, ADC_WIDTH_BIT_12, 1100, &adcCal);
  adcCeilingMv = toMillivolts(4095);
}

void loop() {
  const uint32_t start = millis();
  scanMatrix();
  sendFrame();
  const uint32_t elapsed = millis() - start;
  if (elapsed < FRAME_INTERVAL_MS) {
    delay(FRAME_INTERVAL_MS - elapsed);
  }
}
