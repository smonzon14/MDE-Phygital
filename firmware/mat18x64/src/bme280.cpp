#include "bme280.h"

#include <Arduino.h>

namespace {
constexpr uint8_t REG_CALIB_T = 0x88;   // dig_T1..dig_T3, little-endian
constexpr uint8_t REG_CALIB_H1 = 0xA1;  // dig_H1
constexpr uint8_t REG_CALIB_H2 = 0xE1;  // dig_H2..dig_H6, 7 bytes (BME280 only)
constexpr uint8_t REG_ID = 0xD0;        // 0x60 BME280, 0x58 BMP280
constexpr uint8_t REG_RESET = 0xE0;     // write 0xB6 to reset
constexpr uint8_t REG_CTRL_HUM = 0xF2;  // BME280 only; takes effect at the next CTRL_MEAS write
constexpr uint8_t REG_STATUS = 0xF3;    // bit 0: copying calibration from NVM
constexpr uint8_t REG_CTRL_MEAS = 0xF4;
constexpr uint8_t REG_CONFIG = 0xF5;
constexpr uint8_t REG_DATA = 0xF7;      // press[3], temp[3], hum[2]: one burst = one measurement
}  // namespace

bool Bme280::readRegs(uint8_t reg, uint8_t* buf, uint8_t n) {
  wire_->beginTransmission(addr_);
  wire_->write(reg);
  if (wire_->endTransmission(false) != 0) return false;
  if (wire_->requestFrom(addr_, n) != n) return false;
  for (uint8_t i = 0; i < n; ++i) buf[i] = wire_->read();
  return true;
}

bool Bme280::write(uint8_t reg, uint8_t value) {
  wire_->beginTransmission(addr_);
  wire_->write(reg);
  wire_->write(value);
  return wire_->endTransmission() == 0;
}

bool Bme280::begin(TwoWire& wire) {
  wire_ = &wire;
  for (uint8_t a : {0x76, 0x77}) {
    addr_ = a;
    uint8_t id = 0;
    if (!readRegs(REG_ID, &id, 1) || (id != 0x60 && id != 0x58)) continue;
    id_ = id;
    // Reset so the config write below lands in sleep mode (it can be ignored in
    // normal mode, e.g. after an ESP32 reset that didn't power-cycle the sensor).
    if (!write(REG_RESET, 0xB6)) break;
    delay(3);
    uint8_t status = 1;
    for (int i = 0; i < 10 && (status & 0x01); ++i) {
      delay(2);
      if (!readRegs(REG_STATUS, &status, 1)) status = 1;
    }
    uint8_t c[7];
    if (!readRegs(REG_CALIB_T, c, 6)) break;
    t1_ = uint16_t(c[0] | (c[1] << 8));
    t2_ = int16_t(c[2] | (c[3] << 8));
    t3_ = int16_t(c[4] | (c[5] << 8));
    if (id_ == 0x60) {
      if (!readRegs(REG_CALIB_H1, &h1_, 1) || !readRegs(REG_CALIB_H2, c, 7)) break;
      h2_ = int16_t(c[0] | (c[1] << 8));
      h3_ = c[2];
      h4_ = int16_t((int16_t(int8_t(c[3])) * 16) | (c[4] & 0x0F));  // 0xE4 << 4 | 0xE5[3:0]
      h5_ = int16_t((int16_t(int8_t(c[5])) * 16) | (c[4] >> 4));    // 0xE6 << 4 | 0xE5[7:4]
      h6_ = int8_t(c[6]);
    }
    const bool ok = (id_ != 0x60 || write(REG_CTRL_HUM, 0x01))  // humidity x1
                    && write(REG_CONFIG, 0xA0)                  // 1000 ms standby, no filter
                    && write(REG_CTRL_MEAS, 0x27);              // temp x1, pressure x1, normal mode
    if (ok) return true;
    break;
  }
  addr_ = id_ = 0;
  return false;
}

bool Bme280::read(Reading& out) {
  if (!addr_) return false;
  uint8_t b[8];
  if (!readRegs(REG_DATA, b, sizeof(b))) {
    addr_ = id_ = 0;  // gone: begin() again later
    return false;
  }
  const int32_t adcT = (int32_t(b[3]) << 12) | (int32_t(b[4]) << 4) | (b[5] >> 4);
  if (adcT == 0x80000) return false;  // reset value: no measurement yet
  const int32_t var1 = (((adcT >> 3) - (int32_t(t1_) << 1)) * int32_t(t2_)) >> 11;
  const int32_t d = (adcT >> 4) - int32_t(t1_);
  const int32_t var2 = (((d * d) >> 12) * int32_t(t3_)) >> 14;
  const int32_t tFine = var1 + var2;
  out.centiC = (tFine * 5 + 128) >> 8;

  out.hasHumidity = false;
  const int32_t adcH = (int32_t(b[6]) << 8) | b[7];
  if (id_ == 0x60 && adcH != 0x8000) {
    // Datasheet 4.2.3, bme280_compensate_H_int32: %RH in Q22.10.
    int32_t v = tFine - 76800;
    v = (((((adcH << 14) - (int32_t(h4_) << 20) - (int32_t(h5_) * v)) + 16384) >> 15) *
         (((((((v * int32_t(h6_)) >> 10) * (((v * int32_t(h3_)) >> 11) + 32768)) >> 10) + 2097152) *
               int32_t(h2_) + 8192) >> 14));
    v = v - (((((v >> 15) * (v >> 15)) >> 7) * int32_t(h1_)) >> 4);
    v = v < 0 ? 0 : v > 419430400 ? 419430400 : v;
    out.humidityQ10 = uint32_t(v) >> 12;
    out.hasHumidity = true;
  }
  return true;
}
