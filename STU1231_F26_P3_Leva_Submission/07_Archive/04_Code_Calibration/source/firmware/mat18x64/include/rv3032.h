// Micro Crystal RV-3032-C7 real-time clock: U11 on the 18x64 PCB, I2C 0x51 on
// the BME280's bus, with a CR1220 backup cell (BT1) on VBACKUP.
//
// From the factory its backup switchover is off (PMU register 0xC0 = 0x00), so
// the clock stops the moment USB power goes away, whatever the cell. begin()
// makes sure the chip's EEPROM holds PMU = 0x60 (level switching to the cell
// below 2.0 V, trickle charge off since a CR1220 must never be charged, CLKOUT
// off since pin 7 is unconnected). The EEPROM is written only when it differs,
// so normally once in the chip's life.
//
// Registers and the EEPROM procedure: RV-3032-C7 Application Manual rev 1.3.
#pragma once

#include <Wire.h>
#include <stdint.h>

class Rv3032 {
 public:
  static constexpr uint8_t ADDRESS = 0x51;
  static constexpr uint8_t PMU_TARGET = 0x60;

  // What begin() found in the EEPROM's PMU byte.
  enum class Backup : uint8_t {
    unknown,   // no chip, or the EEPROM could not be read
    on,        // the EEPROM already held PMU_TARGET
    written,   // it didn't; written and read back this boot
    failed,    // writing it failed (EEF set, or the read-back differs)
  };

  struct Reading {
    uint32_t unix;        // UTC seconds since 1970
    uint8_t hundredths;   // and 1/100 s within that second
    bool valid;           // false after a power loss with no cell (PORF) or a voltage drop (VLF): set the time
    bool ranOnBattery;    // BSF: switched to the cell since the time was last set
    int16_t temp16;       // the chip's temperature sensor, 1/16 degC (it sits on the board, so above room)
  };

  // Finds the chip and checks (and if needed writes) the backup configuration.
  // Call at least 66 ms after power-up (the chip's own EEPROM refresh).
  bool begin(TwoWire& wire);
  bool present() const { return present_; }
  Backup backup() const { return backup_; }
  static const char* backupName(Backup b);

  bool read(Reading& out);
  // Sets the time (UTC, 2000-2099) and clears PORF, VLF and BSF.
  bool setUnix(uint32_t unix);
  // "2026-11-25T18:04:05Z"; out needs 21 bytes.
  static void formatUtc(uint32_t unix, char* out);

 private:
  bool readRegs(uint8_t reg, uint8_t* buf, uint8_t n);
  bool writeRegs(uint8_t reg, const uint8_t* buf, uint8_t n);
  bool writeReg(uint8_t reg, uint8_t value) { return writeRegs(reg, &value, 1); }
  bool setEerd(bool on);
  bool eepromCommand(uint8_t cmd);      // starts it, waits for EEbusy to clear; false on timeout or EEF
  bool eepromRead(uint8_t addr, uint8_t& value);
  bool eepromWrite(uint8_t addr, uint8_t value);
  bool ensureBackup();

  TwoWire* wire_ = nullptr;
  bool present_ = false;
  Backup backup_ = Backup::unknown;
};
