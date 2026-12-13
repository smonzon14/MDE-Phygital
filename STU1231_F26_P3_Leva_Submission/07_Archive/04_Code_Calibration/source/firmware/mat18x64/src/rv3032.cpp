#include "rv3032.h"

#include <Arduino.h>

namespace {
constexpr uint8_t REG_HUNDREDTHS = 0x00;  // 1/100 s (BCD)
constexpr uint8_t REG_SECONDS = 0x01;   // 0x01-0x07: seconds, minutes, hours, weekday, date, month, year (BCD)
constexpr uint8_t REG_STATUS = 0x0D;    // bit 1 PORF, bit 0 VLF
constexpr uint8_t REG_TEMP_LSB = 0x0E;  // bits 7:4 temperature 1/16 degC, bit 3 EEF, bit 2 EEbusy, bit 0 BSF
constexpr uint8_t REG_TEMP_MSB = 0x0F;  // temperature, whole degC, two's complement
constexpr uint8_t REG_CONTROL1 = 0x10;  // bit 2 EERD
constexpr uint8_t REG_EEADDR = 0x3D;
constexpr uint8_t REG_EEDATA = 0x3E;
constexpr uint8_t REG_EECMD = 0x3F;
constexpr uint8_t REG_PMU = 0xC0;       // RAM mirror of the EEPROM byte

constexpr uint8_t STATUS_PORF = 0x02, STATUS_VLF = 0x01;
constexpr uint8_t TEMP_EEF = 0x08, TEMP_EEBUSY = 0x04, TEMP_BSF = 0x01;
constexpr uint8_t CONTROL1_EERD = 0x04;
constexpr uint8_t EECMD_WRITE_ONE = 0x21, EECMD_READ_ONE = 0x22;

constexpr uint32_t POWER_UP_MS = 70;       // the chip refreshes its RAM from EEPROM for 66 ms after power-up
constexpr uint32_t EEPROM_TIMEOUT_MS = 100;
constexpr uint32_t UNIX_2000 = 946684800, UNIX_2100 = 4102444800u;

uint8_t toBcd(uint32_t v) { return uint8_t(((v / 10) << 4) | (v % 10)); }
uint32_t fromBcd(uint8_t v) { return (v >> 4) * 10 + (v & 0x0F); }

// Days since 1970-01-01 <-> civil date (H. Hinnant's algorithms; years >= 2000 here).
uint32_t daysFromCivil(uint32_t y, uint32_t m, uint32_t d) {
  y -= m <= 2;
  const uint32_t era = y / 400, yoe = y - era * 400;
  const uint32_t doy = (153 * (m > 2 ? m - 3 : m + 9) + 2) / 5 + d - 1;
  const uint32_t doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + doe - 719468;
}

void civilFromDays(uint32_t days, uint32_t& y, uint32_t& m, uint32_t& d) {
  const uint32_t z = days + 719468, era = z / 146097, doe = z - era * 146097;
  const uint32_t yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  const uint32_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100), mp = (5 * doy + 2) / 153;
  d = doy - (153 * mp + 2) / 5 + 1;
  m = mp < 10 ? mp + 3 : mp - 9;
  y = yoe + era * 400 + (m <= 2);
}
}  // namespace

bool Rv3032::readRegs(uint8_t reg, uint8_t* buf, uint8_t n) {
  wire_->beginTransmission(ADDRESS);
  wire_->write(reg);
  if (wire_->endTransmission(false) != 0) return false;
  if (wire_->requestFrom(ADDRESS, n) != n) return false;
  for (uint8_t i = 0; i < n; ++i) buf[i] = wire_->read();
  return true;
}

bool Rv3032::writeRegs(uint8_t reg, const uint8_t* buf, uint8_t n) {
  wire_->beginTransmission(ADDRESS);
  wire_->write(reg);
  wire_->write(buf, n);
  return wire_->endTransmission() == 0;
}

// EERD = 1 stops the chip's own EEPROM-to-RAM refresh while we use the EEPROM.
bool Rv3032::setEerd(bool on) {
  uint8_t c;
  if (!readRegs(REG_CONTROL1, &c, 1)) return false;
  return writeReg(REG_CONTROL1, on ? (c | CONTROL1_EERD) : (c & ~CONTROL1_EERD));
}

bool Rv3032::eepromCommand(uint8_t cmd) {
  uint8_t t;
  // Clear a stale EEF first (flags clear by writing 0), so the check below is about this command.
  if (!readRegs(REG_TEMP_LSB, &t, 1) || !writeReg(REG_TEMP_LSB, t & ~TEMP_EEF)) return false;
  if (!writeReg(REG_EECMD, cmd)) return false;
  const uint32_t start = millis();
  do {
    delay(1);
    if (!readRegs(REG_TEMP_LSB, &t, 1)) return false;
    if (!(t & TEMP_EEBUSY)) return !(t & TEMP_EEF);
  } while (millis() - start < EEPROM_TIMEOUT_MS);
  return false;
}

bool Rv3032::eepromRead(uint8_t addr, uint8_t& value) {
  return writeReg(REG_EEADDR, addr) && eepromCommand(EECMD_READ_ONE) && readRegs(REG_EEDATA, &value, 1);
}

bool Rv3032::eepromWrite(uint8_t addr, uint8_t value) {
  return writeReg(REG_EEADDR, addr) && writeReg(REG_EEDATA, value) && eepromCommand(EECMD_WRITE_ONE);
}

// The EEPROM byte is what survives a full power loss; the RAM mirror is what the
// chip uses now. Both must hold PMU_TARGET. Only the PMU byte is written.
bool Rv3032::ensureBackup() {
  if (!setEerd(true)) return false;
  uint8_t ee = 0, ram = 0;
  bool ok = eepromRead(REG_PMU, ee);
  if (ok && ee == PMU_TARGET) {
    backup_ = Backup::on;
    if (readRegs(REG_PMU, &ram, 1) && ram != PMU_TARGET) writeReg(REG_PMU, PMU_TARGET);
  } else if (ok) {
    ok = writeReg(REG_PMU, PMU_TARGET) && eepromWrite(REG_PMU, PMU_TARGET) && eepromRead(REG_PMU, ee) &&
         ee == PMU_TARGET;
    backup_ = ok ? Backup::written : Backup::failed;
  }
  setEerd(false);
  return ok;
}

bool Rv3032::begin(TwoWire& wire) {
  wire_ = &wire;
  backup_ = Backup::unknown;
  uint8_t status;
  present_ = readRegs(REG_STATUS, &status, 1);
  if (!present_) return false;
  while (millis() < POWER_UP_MS) delay(1);
  ensureBackup();
  return true;
}

const char* Rv3032::backupName(Backup b) {
  switch (b) {
    case Backup::on: return "on";
    case Backup::written: return "written";
    case Backup::failed: return "failed";
    default: return "unknown";
  }
}

bool Rv3032::read(Reading& out) {
  // 0x00..0x0F in one burst: the time is consistent to the hundredth, and so are the temperature bytes
  uint8_t raw[REG_TEMP_MSB - REG_HUNDREDTHS + 1];
  if (!present_ || !readRegs(REG_HUNDREDTHS, raw, sizeof(raw))) return false;
  const uint8_t* r = raw + (REG_SECONDS - REG_HUNDREDTHS);   // r[k]: register REG_SECONDS + k, as before
  out.hundredths = fromBcd(raw[0]) < 100 ? fromBcd(raw[0]) : 0;
  const uint32_t sec = fromBcd(r[0] & 0x7F), min = fromBcd(r[1] & 0x7F), hour = fromBcd(r[2] & 0x3F);
  const uint32_t day = fromBcd(r[4] & 0x3F), month = fromBcd(r[5] & 0x1F), year = 2000 + fromBcd(r[6]);
  const uint8_t status = r[REG_STATUS - REG_SECONDS], temp = r[REG_TEMP_LSB - REG_SECONDS];
  const bool sane = sec < 60 && min < 60 && hour < 24 && day >= 1 && day <= 31 && month >= 1 && month <= 12;
  out.unix = sane ? daysFromCivil(year, month, day) * 86400 + hour * 3600 + min * 60 + sec : 0;
  out.valid = sane && !(status & (STATUS_PORF | STATUS_VLF));
  out.ranOnBattery = temp & TEMP_BSF;
  out.temp16 = int16_t(int8_t(r[REG_TEMP_MSB - REG_SECONDS]) * 16 + (temp >> 4));
  return true;
}

void Rv3032::formatUtc(uint32_t unix, char* out) {
  uint32_t y, m, d;
  civilFromDays(unix / 86400, y, m, d);
  const uint32_t s = unix % 86400;
  snprintf(out, 21, "%04lu-%02lu-%02luT%02lu:%02lu:%02luZ", (unsigned long)y, (unsigned long)m, (unsigned long)d,
           (unsigned long)(s / 3600), (unsigned long)(s / 60 % 60), (unsigned long)(s % 60));
}

bool Rv3032::setUnix(uint32_t unix) {
  if (!present_ || unix < UNIX_2000 || unix >= UNIX_2100) return false;
  const uint32_t days = unix / 86400, secs = unix % 86400;
  uint32_t y, m, d;
  civilFromDays(days, y, m, d);
  const uint8_t t[7] = {toBcd(secs % 60), toBcd(secs / 60 % 60), toBcd(secs / 3600),
                        uint8_t((days + 4) % 7),  // 0 = Sunday (1970-01-01 was a Thursday)
                        toBcd(d), toBcd(m), toBcd(y - 2000)};
  if (!writeRegs(REG_SECONDS, t, sizeof(t))) return false;
  uint8_t status, temp;
  return readRegs(REG_STATUS, &status, 1) && writeReg(REG_STATUS, status & ~(STATUS_PORF | STATUS_VLF)) &&
         readRegs(REG_TEMP_LSB, &temp, 1) && writeReg(REG_TEMP_LSB, temp & ~TEMP_BSF);
}
