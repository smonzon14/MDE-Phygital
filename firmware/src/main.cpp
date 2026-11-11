// Bring-up sketch for the ESP32-S3-N16R8 devboard: confirms flash/PSRAM sizes
// over native USB serial and blinks the onboard RGB LED as a heartbeat.
#include <Arduino.h>
#include <esp_chip_info.h>

#include "pins.h"

static void printChipInfo() {
  esp_chip_info_t info;
  esp_chip_info(&info);

  Serial.println();
  Serial.println("=== bed_exit_v2 firmware ===");
  Serial.printf("Chip:   %s rev %d, %d cores @ %lu MHz\n", ESP.getChipModel(),
                info.revision, info.cores, (unsigned long)ESP.getCpuFreqMHz());
  Serial.printf("Flash:  %lu MB\n", (unsigned long)(ESP.getFlashChipSize() / (1024 * 1024)));
  Serial.printf("PSRAM:  %lu KB total, %lu KB free\n",
                (unsigned long)(ESP.getPsramSize() / 1024),
                (unsigned long)(ESP.getFreePsram() / 1024));
  Serial.printf("Heap:   %lu KB free\n", (unsigned long)(ESP.getFreeHeap() / 1024));
  Serial.printf("SDK:    %s\n", ESP.getSdkVersion());

  if (!psramFound()) {
    Serial.println("WARNING: PSRAM not detected. Check memory_type (qio_opi) in the board JSON.");
  }
}

void setup() {
  Serial.begin(115200);
  // Native USB CDC: wait briefly for a host so the boot banner isn't lost.
  const uint32_t start = millis();
  while (!Serial && millis() - start < 3000) {
    delay(10);
  }
  printChipInfo();
}

void loop() {
  static bool on = false;
  on = !on;

#ifdef DEVBOARD_RGB_PIN
  neopixelWrite(DEVBOARD_RGB_PIN, 0, on ? 32 : 0, 0);
#endif

  delay(500);
}
