// Bluetooth LE link: the same stream as the USB serial port, for the viewer's
// "Connect Bluetooth" button (Web Bluetooth in Chrome/Edge). The ESP32-S3 has no
// Bluetooth Classic, so there is no Bluetooth serial port; this is a BLE GATT
// service with a notify characteristic (the stream) and a write characteristic
// (commands, the same ones as on USB: P, R, L, K).
//
// The board advertises as "BedMat-XXXX" (last 4 hex digits of its MAC) whenever
// no viewer is connected. One viewer at a time.
//
// Wire format. A message is split into notifications of at most MTU - 3 bytes:
//   [seq][index | 0x80 on the last chunk][payload...]
// seq counts messages (mod 256); index counts chunks within one (mod 128). A
// viewer that misses a chunk drops that message. Messages:
//   'L' <text>                       one text line, without the newline (C, I, T, H)
//   'S' seq t_us scan_us <'Z' message>  one frame with the board's own timing
//       (little-endian uint32 seq, int64 t_us, uint32 scan_us: see Stamp), then:
//   'Z' rows cols satLo satHi <cells>  one frame, row-major, cells in mV:
//       0x00..0x7F         a run of 1..128 cells reading 0 (below ZERO_MV)
//       0x80|hi, lo        one cell, ((hi & 0x7F) << 8) | lo mV
// The board sends 'S' messages (firmware before 2026-11-25 sent bare 'Z' ones).
// An 18 x 64 frame is 31 bytes when nothing is pressed and at most ~2.3 kB.
#pragma once

#include <stddef.h>
#include <stdint.h>

namespace blelink {

// Cells below this many mV go out as 0 so the empty part of the mat compresses
// to almost nothing. The viewer's default noise floor is 50 mV; the breadboard
// mat reads under 25 mV at rest.
constexpr uint16_t ZERO_MV = 20;

constexpr size_t MAX_CELLS = 2048;  // frame buffer size; 18 x 64 = 1152
constexpr size_t COMMAND_MAX = 48;  // longest command line, with its terminator (D,get,<from>,<to> is ~28)

// Starts advertising. Call once from setup().
void begin();

// True while a viewer is connected and subscribed to the stream.
bool active();

// Transmit power for advertising and connections, rounded to the radio's 3 dB
// steps (-24..+21 dBm). Returns the level applied.
int setTxPower(int dbm);

// Starts or stops advertising while no viewer is connected. main.cpp stops it
// while a USB host is reading the stream: each advertising burst disturbs ~1 ms
// of the scan, which shows as a band of bad rows sweeping up the mat.
void allowAdvertising(bool allowed);

// When and in what order a frame was scanned, on the board's own clock, so a
// recorder can rebuild exact sample times however late the link delivers them.
struct Stamp {
  uint32_t seq;     // frame number since boot (1, 2, ...): a gap means frames were skipped
  int64_t startUs;  // esp_timer_get_time() when the scan started: µs since boot
  uint32_t scanUs;  // how long the scan took; rows are read in order across it
};
constexpr size_t STAMP_BYTES = 17;  // 'S' + seq (4) + t_us (8) + scan_us (4)

// Hands a frame to the BLE sender task. Returns false, and the frame is dropped,
// while the previous one is still going out (the link is slower than the scan).
bool sendFrame(const uint16_t* mv, uint8_t rows, uint8_t cols, uint16_t satMv, const Stamp& stamp);

// Queues one text line (a trailing newline is stripped). Dropped if no viewer is
// listening or the queue is full.
void sendLine(const char* text, size_t n);

// The next command written over Bluetooth (one line, no newline), if any, and
// when it arrived (esp_timer_get_time(), µs since boot).
bool takeCommand(char* out, size_t size, int64_t* rxUs = nullptr);

// Packs one 'Z' message into out (room for 5 + 2 * rows * cols bytes); returns
// its length. Pure, so it can be tested off the board.
inline size_t encodeFrame(const uint16_t* mv, uint8_t rows, uint8_t cols, uint16_t satMv, uint8_t* out) {
  const size_t n = size_t(rows) * cols;
  uint8_t* p = out;
  *p++ = 'Z';
  *p++ = rows;
  *p++ = cols;
  *p++ = satMv & 0xFF;
  *p++ = satMv >> 8;
  for (size_t i = 0; i < n;) {
    if (mv[i] < ZERO_MV) {
      size_t run = 1;
      while (i + run < n && run < 128 && mv[i + run] < ZERO_MV) ++run;
      *p++ = uint8_t(run - 1);
      i += run;
    } else {
      const uint16_t v = mv[i] > 0x7FFF ? 0x7FFF : mv[i];
      *p++ = uint8_t(0x80 | (v >> 8));
      *p++ = uint8_t(v & 0xFF);
      ++i;
    }
  }
  return size_t(p - out);
}

// Packs one 'S' message: the stamp, then the 'Z' message (room for STAMP_BYTES +
// 5 + 2 * rows * cols bytes). Pure, like encodeFrame.
inline size_t encodeStampedFrame(const uint16_t* mv, uint8_t rows, uint8_t cols, uint16_t satMv,
                                 const Stamp& stamp, uint8_t* out) {
  uint8_t* p = out;
  *p++ = 'S';
  for (int i = 0; i < 4; ++i) *p++ = uint8_t(stamp.seq >> (8 * i));
  for (int i = 0; i < 8; ++i) *p++ = uint8_t(uint64_t(stamp.startUs) >> (8 * i));
  for (int i = 0; i < 4; ++i) *p++ = uint8_t(stamp.scanUs >> (8 * i));
  return STAMP_BYTES + encodeFrame(mv, rows, cols, satMv, p);
}

struct Stats {
  uint32_t frames;    // frames fully sent
  uint32_t dropped;   // frames skipped because the link was busy or failed
  uint32_t bytes;     // payload bytes sent
  uint16_t mtu;       // ATT MTU of the current connection, 0 if none
  bool active;        // a viewer is subscribed
  bool advertising;
  int8_t dbm;         // transmit power
};
Stats takeStats();    // returns the counters since the last call and resets them

}  // namespace blelink
