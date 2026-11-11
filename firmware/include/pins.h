// GPIO map for bed_exit_v2, taken from the KiCad netlist (U1 = ESP32-S3-WROOM-1-N16R8).
// Wire the devboard to match when breadboarding so the same firmware runs on the PCB.
//
// Reserved on N16R8 modules, do not use: GPIO26-32 (flash), GPIO35-37 (octal PSRAM).
// Strapping pins left unconnected on the PCB: GPIO3, GPIO45, GPIO46.
#pragma once

#include <stdint.h>

namespace pins {

// --- Row drive: 10x 74LVC595 chain (U4 -> U13), outputs DRV1..DRV77 ---------
constexpr uint8_t ROW_SER   = 8;   // U4 SER
constexpr uint8_t ROW_SRCLK = 9;   // shift clock, all '595s
constexpr uint8_t ROW_RCLK  = 10;  // latch, all '595s
constexpr uint8_t ROW_OE_N  = 11;  // output enable, active low, all '595s

// --- Column readout: 2x CD74HC4067, shared selects, enables tied low --------
constexpr uint8_t MUX_S0 = 4;
constexpr uint8_t MUX_S1 = 5;
constexpr uint8_t MUX_S2 = 6;
constexpr uint8_t MUX_S3 = 7;
constexpr uint8_t ADC_A  = 1;      // U14 COM: COL1..COL16 on I0..I15  (ADC1_CH0)
constexpr uint8_t ADC_B  = 2;      // U15 COM: COL17..COL19 on I0..I2  (ADC1_CH1)

// --- microSD (J4) ---------------------------------------------------------
constexpr uint8_t SD_CS   = 15;
constexpr uint8_t SD_SCK  = 12;
constexpr uint8_t SD_MOSI = 13;
constexpr uint8_t SD_MISO = 14;

// --- I2C: BME280 (U16), SDO tied to GND -> address 0x76 ----------------------
constexpr uint8_t I2C_SDA = 17;
constexpr uint8_t I2C_SCL = 18;
constexpr uint8_t BME280_ADDR = 0x76;

// --- Power / indicators ----------------------------------------------------
constexpr uint8_t PERIPH_EN_N = 21; // Q1 AO3401A P-FET gate: LOW = +3.3VP rail on
constexpr uint8_t STAT_LED    = 39; // green LED D1 via R15, active high
constexpr uint8_t SYNC_LED    = 38; // Q2 AO3400A N-FET low-side, active high (J5)

// --- Fixed-function (no pinMode needed) ------------------------------------
constexpr uint8_t BOOT_BTN = 0;     // SW2, strapping
constexpr uint8_t UART_TX  = 43;    // TXD0 -> J6 debug header
constexpr uint8_t UART_RX  = 44;    // RXD0 <- J6
constexpr uint8_t USB_DN   = 19;    // native USB (Serial with CDC_ON_BOOT=1)
constexpr uint8_t USB_DP   = 20;

}  // namespace pins

// --- Matrix geometry -------------------------------------------------------
namespace matrix {

constexpr uint8_t NUM_ROWS = 77;
constexpr uint8_t NUM_COLS = 19;
constexpr uint8_t NUM_595  = 10;    // 80 outputs, last 3 of U13 (QF..QH) unused
constexpr uint8_t MUX_A_COLS = 16;  // COL1..16 on ADC_A, COL17..19 on ADC_B

// Row r (1-based) is driven by chip (r-1)/8 counting from U4, output Q[(r-1)%8]
// (QA = bit 0). When shifting MSB-first, the first byte sent ends up in U13.

}  // namespace matrix
