// microSD card (PCB only, J2), 4-bit SDMMC through ESP-IDF's FAT driver: card handling, recording every frame,
// and handing recordings to a computer on request.
//
// The card must be FAT32 (or FAT16 for cards up to 2 GB): the Arduino core's FatFs is built without exFAT, so
// a card left as exFAT (how 64 GB+ cards ship) is reported as "nofs". See README.md, "microSD card".
//
// Recording covers the gaps: frames are recorded while no computer receives them live (no Bluetooth viewer
// connected, and the frame didn't go out on USB), and the card is never written while one does, so live
// streaming pays nothing for it (writing costs ~0.1% frame rate, measured 2026-11-29). S,log,off stops it;
// the setting is kept across reboots. The scan loop only copies a frame into a buffer in internal RAM (~3.7 s
// deep); a task on core 0 owns the card and writes the buffer out in batches, so a card that pauses (they do,
// for up to ~1 s) never delays a frame. Frames buffered when a live link comes up wait for the next gap. Files: /sd/mat/<YYYYMMDD>/<HHMMSS>.bin (UTC, from the real-time clock; one per hour)
// plus a .txt next to each with the board's text lines (I, C, T, H, ...) and clock syncs. When the card runs
// low, the oldest hour is deleted. Format: SdFileHeader / SdRecordHead below.
//
// Getting recordings off the card only ever happens on request, over USB: D,get streams the records of a time
// range and stops the live frames on USB meanwhile (recording and Bluetooth carry on).
//
//   S,info            -> S,info,type=..,name=..,size_mb=..,free_mb=..,fs=FAT32,cluster_kb=..,width=..,clock_khz=..,
//                        buffer=internal:<records> (or psram:), internal_free_kb=..,internal_largest_kb=..
//   S,bench           -> S,bench,write_kBps=..,read_kBps=..,worst_write_ms=..,mb=4   (a test file, deleted after)
//   S,mount[,<1|4>,<kHz>]  remount (after an error), optionally with another bus width / clock
//   S,log,on|off      -> S,log,on|off   start / stop recording (kept across reboots)
//   D,list            -> D,file,<path>,<bytes>,<records>,<first_unix>,<last_unix> per file, then D,list_end,<files>
//   D,get,<from_unix>,<to_unix>   (USB only; 0,0 = everything) ->
//                        D,begin,<record_bytes>,<header_bytes>
//                        then per file: D,file,<path>,<records> + D,header,<bytes>,<crc32> + that many bytes (the
//                        file's SdFileHeader), then D,data,<bytes>,<crc32> + that many bytes (whole records),
//                        repeated; crc32 in hex, as zlib.crc32
//                        D,end,<records>,<bytes>      (or D,error,<why>)
//   D,abort           stop a D,get
#pragma once

#include <stddef.h>
#include <stdint.h>

namespace sdcard {

enum class State : uint8_t {
  NoCard,        // nothing in the socket
  Mounting,
  Ready,         // mounted at /sd
  NoFilesystem,  // the card answers, but holds no FAT volume (exFAT, unformatted): format it FAT32
  Error,         // the card didn't initialise (contacts, a dead card): take it out and put it back
};

// On the card, little-endian.
struct SdFileHeader {          // 512 bytes at the start of every .bin
  char magic[8];               // "MATLOG01"
  uint32_t headerBytes;        // 512
  uint32_t recordBytes;        // sizeof(SdRecordHead) + rows * cols * 2
  uint16_t rows, cols;
  uint32_t bootId;             // random per boot: the files of one boot share board_us
  int64_t clockBoardUs;        // board clock (us since boot) at the real-time clock reading below...
  int64_t clockUnixUs;         // ...and the UTC time then (us since 1970); 0 if the clock was not set
  char board[24];              // e.g. "BedMat-C740"
  uint8_t reserved[512 - 8 - 4 - 4 - 2 - 2 - 4 - 8 - 8 - 24];
};
static_assert(sizeof(SdFileHeader) == 512, "SdFileHeader is 512 bytes");

struct SdRecordHead {          // 24 bytes, then rows * cols uint16 mV, row-major
  char magic[4];               // "FRM1"
  uint32_t seq;                // the board's frame number (as on the links)
  int64_t boardUs;             // board clock when the scan started (as t_us on the links)
  uint32_t scanUs;
  uint16_t satMv;              // what a saturated ADC reading converts to
  uint8_t sent;                // bit 0: went out live over USB, bit 1: over Bluetooth
  uint8_t reserved;
};
static_assert(sizeof(SdRecordHead) == 24, "SdRecordHead is 24 bytes");

struct Frame {
  uint32_t seq;
  int64_t startUs;
  uint32_t scanUs;
  uint16_t satMv;
  uint8_t sent;
};

struct LogStats {
  bool on;              // recording wanted (S,log)
  bool writing;         // a file is open and being written
  bool live;            // paused: a computer receives live frames
  uint32_t buffered;    // frames waiting in RAM
  uint32_t dropped;     // frames lost since boot because the buffer was full (should stay 0)
  uint32_t written;     // frames written since boot
  uint32_t deleted;     // old files deleted to make room, since boot
};

void begin(uint16_t rows, uint16_t cols, const char* boardName);
State state();
const char* stateName(State s);
uint32_t freeMb();                              // free space when last checked; 0 if unknown
bool request(const char* command, bool fromUsb); // the text after "S," or "D," (with the letter: "S,info")
bool takeMessage(char* out, size_t size);       // the next reply for the host, if any

// From the scan loop (core 1). Never wait.
void logFrame(const Frame& f, const uint16_t* mv);
void logLine(const char* text, size_t n);
void clock(uint32_t unix, uint8_t hundredths, int64_t boardUs, bool valid);
void setLive(bool live);                        // every frame: is a computer receiving live frames now?
LogStats logStats();

// While a D,get streams, the USB port belongs to the card task: the loop must send nothing on it, and calls
// usbQuiet() once it has stopped (the dump waits for that before its first byte).
bool usbBusy();
void usbQuiet();

}  // namespace sdcard
