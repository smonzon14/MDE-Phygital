// GPIO map, geometry and circuit values for the 18 x 64 breadboard build.
// Source of truth: breadboard_18x64/design.py (GPIO dict). Every signal is on the
// devboard's 3V3/GPIO4..GND header (J1), the only one reachable on a breadboard.
//
// This is NOT the PCB map (../../include/pins.h): there the mux selects are
// GPIO4-7 and the ADCs GPIO1-2, and GPIO15/17/18 are SD_CS and I2C.
#pragma once

#include <stdint.h>

namespace pins {

// --- Row drive: 3x SN74HC595N chained U1 -> U2 -> U3 (QH' -> next SER) -----
constexpr uint8_t ROW_SER   = 8;   // U1 SER
constexpr uint8_t ROW_SRCLK = 9;   // shift clock, all three
constexpr uint8_t ROW_RCLK  = 10;  // latch, all three
constexpr uint8_t ROW_OE_N  = 11;  // output enable, active low (10k pull-up to 3V3)

// --- Column sense: 4x CD74HC4067 breakouts, shared selects, EN tied low ------
constexpr uint8_t MUX_S0 = 15;
constexpr uint8_t MUX_S1 = 16;
constexpr uint8_t MUX_S2 = 17;
constexpr uint8_t MUX_S3 = 18;
constexpr uint8_t ADC_A  = 4;      // mux A SIG: COL1..16   (ADC1_CH3)
constexpr uint8_t ADC_B  = 5;      // mux B SIG: COL17..32  (ADC1_CH4)
constexpr uint8_t ADC_C  = 6;      // mux C SIG: COL33..48  (ADC1_CH5)
constexpr uint8_t ADC_D  = 7;      // mux D SIG: COL49..64  (ADC1_CH6)

// --- BME280 breakout on I2C (U8). GPIO12/13 are free and not strapping pins.
constexpr uint8_t I2C_SCL = 12;
constexpr uint8_t I2C_SDA = 13;

#ifdef BOARD_PCB
// --- 18x64 PCB only (pcb_18x64_jst/design.py); the pins above are the same there.
constexpr uint8_t STATUS_LED = 48;  // D1 (green) through R4 1k to GND: high = on
// RV-3032 RTC (U11) shares the I2C bus above, at 0x51. Its INT on GPIO14 is unused.
// microSD socket (J2), 4-bit SDMMC. CMD, D0-D3 and CD have 10k pull-ups on the board; CD reads low with a
// card in. GPIO39-42 are the pad-JTAG pins, unused while JTAG runs over USB.
constexpr uint8_t SD_CMD = 38, SD_CLK = 39, SD_D0 = 40, SD_D1 = 41, SD_D2 = 42, SD_D3 = 2, SD_CD = 1;
#endif

}  // namespace pins

namespace matrix {

constexpr uint8_t ROWS = 18;
constexpr uint8_t COLS = 64;       // every channel of all four muxes
constexpr uint8_t NUM_595 = 3;       // 24 outputs; U3 QC..QH unused
constexpr uint8_t MUX_CHANNELS = 16;

// Row r (0-based) is chip r/8 (U1 first), output Q[r%8] with QA = bit 0.
// Column c (0-based) is mux c/16 (A..D), channel C[c%16].
constexpr uint8_t ADC_PINS[] = {pins::ADC_A, pins::ADC_B, pins::ADC_C, pins::ADC_D};
static_assert(sizeof(ADC_PINS) * MUX_CHANNELS >= COLS, "not enough mux channels");
static_assert(NUM_595 * 8 >= ROWS, "not enough 595 outputs");

}  // namespace matrix

// What the viewer's Decouple solve needs to know. Sent on the C line.
namespace circuit {

constexpr float ROW_DRIVE_V = 3.3f;     // 595 supply
constexpr uint32_t PULLDOWN_OHMS = 4700; // R19..R82
// 220 R row resistor + ~50 R inside a 74HC595 output at 3.3 V (an LVC595 is ~25 R).
constexpr uint32_t ROW_OHMS = 270;

}  // namespace circuit
