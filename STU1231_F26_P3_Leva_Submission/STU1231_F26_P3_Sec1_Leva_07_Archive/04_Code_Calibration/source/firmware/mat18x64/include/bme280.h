// Minimal BME280 / BMP280 temperature + humidity reader over I2C (no library needed).
// Bosch BME280 datasheet: register map (section 5) and the integer compensation
// formulas (section 4.2.3). BMP280 boards sold as "BME280" use the same registers
// and formula for temperature but have no humidity sensor.
#pragma once

#include <Wire.h>
#include <stdint.h>

class Bme280 {
 public:
  struct Reading {
    int32_t centiC;        // temperature, hundredths of a degree C
    uint32_t humidityQ10;  // relative humidity in %RH x 1024 (BME280 only)
    bool hasHumidity;
  };

  // Looks for the sensor at 0x76, then 0x77 (set by the module's SDO pin), resets
  // it, reads its calibration and starts continuous measurements (one per second).
  bool begin(TwoWire& wire);

  // Latest measurement. False if the sensor stopped answering (call begin()
  // again) or has no measurement yet.
  bool read(Reading& out);

  uint8_t address() const { return addr_; }      // 0 = not found
  const char* chip() const { return id_ == 0x60 ? "BME280" : id_ == 0x58 ? "BMP280" : "none"; }

 private:
  bool readRegs(uint8_t reg, uint8_t* buf, uint8_t n);
  bool write(uint8_t reg, uint8_t value);

  TwoWire* wire_ = nullptr;
  uint8_t addr_ = 0, id_ = 0;
  uint16_t t1_ = 0;
  int16_t t2_ = 0, t3_ = 0;
  uint8_t h1_ = 0, h3_ = 0;
  int16_t h2_ = 0, h4_ = 0, h5_ = 0;
  int8_t h6_ = 0;
};
