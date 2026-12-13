#ifdef BOARD_PCB

#include "sdcard.h"

#include <Arduino.h>
#include <Preferences.h>
#include <dirent.h>
#include <driver/sdmmc_defs.h>
#include <driver/sdmmc_host.h>
#include <errno.h>
#include <esp_heap_caps.h>
#include <esp_rom_crc.h>
#include <esp_system.h>
#include <esp_timer.h>
#include <esp_vfs_fat.h>
#include <fcntl.h>
#include <ff.h>
#include <sdmmc_cmd.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <string>
#include <vector>

#include "board.h"

namespace sdcard {
namespace {

constexpr const char* MOUNT = "/sd";
constexpr const char* ROOT = "/sd/mat";
constexpr uint32_t TICK_MS = 20;               // the task's loop: recording, requests
constexpr uint32_t DETECT_EVERY_MS = 250;      // card-detect switch
constexpr uint32_t SETTLE_MS = 300;            // after the switch closes, the contacts are still sliding in
constexpr uint32_t BATCH_RECORDS = 8;          // write when this many frames wait (~0.5 s) ...
constexpr int64_t MAX_WAIT_US = 1000000;       // ... or when the oldest has waited this long
constexpr int64_t SYNC_EVERY_US = 5000000;     // fsync: a power cut loses at most this much
constexpr int64_t FILE_SECONDS = 3600;         // one file per hour
constexpr int64_t SPACE_CHECK_US = 30000000;
// The frame buffer lives in internal RAM: copying a 2.3 kB frame there costs the scan loop a few us, against
// ~280 us into PSRAM (measured 2026-11-29: 0.37 ms longer frame period, -0.56% frame rate). 128 kB = 56
// frames, ~3.7 s, over 5x the longest card pause measured (0.68 s). PSRAM only if internal RAM is short.
constexpr size_t RING_BYTES_INTERNAL = 128 * 1024;
constexpr size_t RING_BYTES_PSRAM = 512 * 1024;
constexpr uint32_t STAGE_RECORDS = 8;          // (PSRAM buffer only) staged into DMA-capable RAM per write
constexpr uint32_t DUMP_RECORDS = 14;          // records per D,data block (~32 kB)

struct Line {
  char text[200];
};
struct Request {
  char text[40];
  bool usb;
};
struct TextLine {
  int64_t us;
  uint16_t n;
  char text[360];
};

// ---- card
std::atomic<State> current{State::NoCard};
std::atomic<uint32_t> freeMbCached{0};
sdmmc_card_t* card = nullptr;
int clockKhz = SDMMC_FREQ_DEFAULT;   // 20 MHz x 4 lines: ~1 MB/s measured writing, recording needs ~35 kB/s
int busWidth = 4;
QueueHandle_t requests = nullptr;
QueueHandle_t replies = nullptr;
QueueHandle_t texts = nullptr;

// ---- recording: frames from the loop (single producer) to this task (single consumer)
uint16_t gRows = 0, gCols = 0;
size_t recordBytes = 0;
uint8_t* ring = nullptr;
uint32_t ringCap = 0;
bool ringInPsram = false;
std::atomic<uint32_t> head{0}, tail{0};     // counters; slot = counter % ringCap
std::atomic<bool> accepting{false};         // the loop copies frames only while they can be written
std::atomic<bool> logOn{true};
std::atomic<bool> liveNow{false};           // a computer receives live frames: don't touch the card
std::atomic<uint32_t> statDropped{0}, statWritten{0}, statDeleted{0};
uint8_t* stage = nullptr;
char boardName[24] = "";
uint32_t bootId = 0;

// ---- clock: the latest real-time clock reading, from the loop
portMUX_TYPE clockMux = portMUX_INITIALIZER_UNLOCKED;
int64_t clockBoardUs = 0, clockUnixUs = 0;
bool clockValid = false, clockSeen = false;

// ---- files being written
int binFd = -1, txtFd = -1;
int64_t fileOpenedUs = 0, lastWriteUs = 0, lastSyncUs = 0, lastSpaceUs = 0;
std::string binPath;
std::string textBuf;

// ---- USB hand-over for D,get
std::atomic<bool> usbBusyFlag{false}, usbQuietFlag{false}, abortDump{false};

// ---- helpers ------------------------------------------------------------------------------------------------

void say(const char* fmt, ...) {
  Line line;
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(line.text, sizeof(line.text), fmt, ap);
  va_end(ap);
  xQueueSend(replies, &line, pdMS_TO_TICKS(500));   // the loop drains these once per frame
}

bool cardIn() { return digitalRead(pins::SD_CD) == LOW; }

uint32_t sectorSize(FATFS* fs) {
#if FF_MAX_SS != FF_MIN_SS
  return fs->ssize;
#else
  (void)fs;
  return FF_MAX_SS;
#endif
}

bool volumeInfo(uint64_t* freeBytes, uint64_t* totalBytes, FATFS** fsOut) {
  FATFS* fs = nullptr;
  DWORD clusters = 0;
  if (f_getfree("0:", &clusters, &fs) != FR_OK || !fs) return false;
  const uint64_t cluster = uint64_t(fs->csize) * sectorSize(fs);
  *freeBytes = clusters * cluster;
  if (totalBytes) *totalBytes = uint64_t(fs->n_fatent - 2) * cluster;
  if (fsOut) *fsOut = fs;
  freeMbCached = uint32_t(*freeBytes >> 20);
  return true;
}

int64_t nowUs() { return esp_timer_get_time(); }

bool unixNow(int64_t* unixUs) {
  portENTER_CRITICAL(&clockMux);
  const bool ok = clockValid;
  const int64_t u = clockUnixUs + (nowUs() - clockBoardUs);
  portEXIT_CRITICAL(&clockMux);
  if (ok) *unixUs = u;
  return ok;
}

// ---- card mount ---------------------------------------------------------------------------------------------

State mount() {
  sdmmc_host_t host = SDMMC_HOST_DEFAULT();
  host.max_freq_khz = clockKhz;
  if (busWidth == 1) host.flags = SDMMC_HOST_FLAG_1BIT;
  sdmmc_slot_config_t slot = SDMMC_SLOT_CONFIG_DEFAULT();
  slot.width = busWidth;
  slot.clk = gpio_num_t(pins::SD_CLK);
  slot.cmd = gpio_num_t(pins::SD_CMD);
  slot.d0 = gpio_num_t(pins::SD_D0);
  slot.d1 = gpio_num_t(pins::SD_D1);
  slot.d2 = gpio_num_t(pins::SD_D2);
  slot.d3 = gpio_num_t(pins::SD_D3);
  slot.cd = SDMMC_SLOT_NO_CD;        // card detect is watched by this task, not the driver
  slot.wp = SDMMC_SLOT_NO_WP;
  esp_vfs_fat_sdmmc_mount_config_t cfg = {};
  cfg.format_if_mount_failed = false;  // never erase a card on its own
  cfg.max_files = 6;
  cfg.allocation_unit_size = 32 * 1024;
  const esp_err_t err = esp_vfs_fat_sdmmc_mount(MOUNT, &host, &slot, &cfg, &card);
  if (err == ESP_OK) {
    uint64_t freeBytes;
    volumeInfo(&freeBytes, nullptr, nullptr);
    return State::Ready;
  }
  card = nullptr;
  return err == ESP_FAIL ? State::NoFilesystem : State::Error;   // ESP_FAIL: the card answered, no FAT on it
}

void closeFiles();

void unmount() {
  closeFiles();
  if (card) esp_vfs_fat_sdcard_unmount(MOUNT, card);
  card = nullptr;
  freeMbCached = 0;
}

void setState(State s) {
  if (current.exchange(s) != s) say("S,state,%s", stateName(s));
}

// ---- recording ----------------------------------------------------------------------------------------------

void closeFiles() {
  if (txtFd >= 0 && !textBuf.empty()) write(txtFd, textBuf.data(), textBuf.size());
  textBuf.clear();
  if (binFd >= 0) {
    fsync(binFd);
    close(binFd);
  }
  if (txtFd >= 0) {
    fsync(txtFd);
    close(txtFd);
  }
  binFd = txtFd = -1;
  binPath.clear();
}

bool listDir(const std::string& path, bool dirs, std::vector<std::string>* out) {
  DIR* d = opendir(path.c_str());
  if (!d) return false;
  while (dirent* e = readdir(d)) {
    const std::string name = e->d_name;
    if (name == "." || name == "..") continue;
    const bool isDir = e->d_type == DT_DIR;
    if (dirs ? isDir : (!isDir && name.size() > 4 && name.compare(name.size() - 4, 4, ".bin") == 0))
      out->push_back(name);
  }
  closedir(d);
  std::sort(out->begin(), out->end());
  return true;
}

// Every recording, oldest first (directory and file names sort by time; "noclock" sorts last).
std::vector<std::string> allRecordings() {
  std::vector<std::string> days, files, out;
  listDir(ROOT, true, &days);
  for (const auto& day : days) {
    files.clear();
    listDir(std::string(ROOT) + "/" + day, false, &files);
    for (const auto& f : files) out.push_back(std::string(ROOT) + "/" + day + "/" + f);
  }
  return out;
}

bool deleteOldest() {
  for (const auto& path : allRecordings()) {
    if (path == binPath) continue;
    unlink(path.c_str());
    unlink((path.substr(0, path.size() - 4) + ".txt").c_str());
    const std::string dir = path.substr(0, path.rfind('/'));
    rmdir(dir.c_str());                     // only succeeds once the hour files of that day are gone
    ++statDeleted;
    return true;
  }
  return false;
}

// Keep 2% of the card (at least 16 MB) free, deleting the oldest recordings.
void ensureSpace() {
  uint64_t freeBytes = 0, total = 0;
  if (!volumeInfo(&freeBytes, &total, nullptr)) return;
  const uint64_t reserve = std::max<uint64_t>(uint64_t(16) << 20, total / 50);
  for (int i = 0; i < 64 && freeBytes < reserve; ++i) {
    if (!deleteOldest()) break;
    volumeInfo(&freeBytes, &total, nullptr);
  }
  lastSpaceUs = nowUs();
}

bool openFiles() {
  closeFiles();
  ensureSpace();
  mkdir(ROOT, 0777);
  char dir[48], base[96];
  int64_t unixUs = 0;
  if (unixNow(&unixUs)) {
    const time_t s = time_t(unixUs / 1000000);
    tm t;
    gmtime_r(&s, &t);
    char day[12], hms[12];
    strftime(day, sizeof(day), "%Y%m%d", &t);
    strftime(hms, sizeof(hms), "%H%M%S", &t);
    snprintf(dir, sizeof(dir), "%s/%s", ROOT, day);
    snprintf(base, sizeof(base), "%s/%s", dir, hms);
  } else {
    snprintf(dir, sizeof(dir), "%s/noclock", ROOT);
    snprintf(base, sizeof(base), "%s/B%08lx_%06lu", dir, (unsigned long)bootId,
             (unsigned long)(nowUs() / 1000000));
  }
  mkdir(dir, 0777);
  binPath = std::string(base) + ".bin";
  binFd = open(binPath.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0666);
  txtFd = open((std::string(base) + ".txt").c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0666);
  if (binFd < 0) {
    say("S,log,error=open %s (errno %d)", binPath.c_str(), errno);
    closeFiles();
    return false;
  }
  SdFileHeader h = {};
  memcpy(h.magic, "MATLOG01", 8);
  h.headerBytes = sizeof(SdFileHeader);
  h.recordBytes = uint32_t(recordBytes);
  h.rows = gRows;
  h.cols = gCols;
  h.bootId = bootId;
  portENTER_CRITICAL(&clockMux);
  h.clockBoardUs = clockBoardUs;
  h.clockUnixUs = clockValid ? clockUnixUs : 0;
  portEXIT_CRITICAL(&clockMux);
  strncpy(h.board, boardName, sizeof(h.board) - 1);
  if (write(binFd, &h, sizeof(h)) != int(sizeof(h))) {
    say("S,log,error=write header");
    closeFiles();
    return false;
  }
  fileOpenedUs = lastSyncUs = nowUs();
  return true;
}

void writeText() {
  if (txtFd < 0 || textBuf.empty()) return;
  write(txtFd, textBuf.data(), textBuf.size());
  textBuf.clear();
}

void collectText() {
  TextLine t;
  while (texts && xQueueReceive(texts, &t, 0) == pdTRUE) {
    if (!accepting) continue;
    char head[24];
    snprintf(head, sizeof(head), "%lld,", (long long)t.us);
    textBuf += head;
    textBuf.append(t.text, t.n);
    if (textBuf.empty() || textBuf.back() != '\n') textBuf += '\n';
  }
}

// Write what the loop has buffered. force: write even a small batch.
void pumpLog(bool force) {
  const bool want = logOn && current == State::Ready && ring;
  if (!want) {
    accepting = false;
    tail.store(head.load(std::memory_order_acquire), std::memory_order_release);   // discard, not "dropped"
    if (binFd >= 0) closeFiles();
    return;
  }
  accepting = true;
  if (liveNow) {                             // never write while live: what's buffered waits for the next gap
    lastWriteUs = nowUs();
    return;
  }
  collectText();
  uint32_t t = tail.load(std::memory_order_relaxed);
  const uint32_t h = head.load(std::memory_order_acquire);
  uint32_t n = h - t;
  const int64_t now = nowUs();
  if (n == 0) {
    lastWriteUs = now;
  } else if (n >= BATCH_RECORDS || force || now - lastWriteUs >= MAX_WAIT_US) {
    if (!clockSeen && now < 5000000) return;   // first file: wait (briefly) for the clock, to name it
    if (binFd < 0 || now - fileOpenedUs >= FILE_SECONDS * 1000000LL) {
      if (!openFiles()) {
        accepting = false;
        return;
      }
    }
    while (n > 0) {
      const uint32_t idx = t % ringCap;
      const uint32_t run = std::min({n, ringCap - idx, ringInPsram ? STAGE_RECORDS : n});
      const uint8_t* src = ring + size_t(idx) * recordBytes;
      if (ringInPsram) {
        memcpy(stage, src, size_t(run) * recordBytes);
        src = stage;
      }
      const ssize_t want = ssize_t(run) * ssize_t(recordBytes);
      if (write(binFd, src, want) != want) {
        say("S,log,error=write (errno %d): card full or removed?", errno);
        closeFiles();
        break;
      }
      t += run;
      n -= run;
      statWritten += run;
      tail.store(t, std::memory_order_release);
    }
    lastWriteUs = nowUs();
    if (textBuf.size() > 2048) writeText();
  }
  if (binFd >= 0 && nowUs() - lastSyncUs >= SYNC_EVERY_US) {
    writeText();
    fsync(binFd);
    if (txtFd >= 0) fsync(txtFd);
    lastSyncUs = nowUs();
  }
  if (nowUs() - lastSpaceUs >= SPACE_CHECK_US) ensureSpace();
}

// ---- commands -----------------------------------------------------------------------------------------------

void info() {
  if (current != State::Ready || !card) {
    say("S,info,state=%s", stateName(current));
    return;
  }
  uint64_t freeBytes = 0;
  FATFS* fs = nullptr;
  const bool ok = volumeInfo(&freeBytes, nullptr, &fs);
  const uint64_t size = uint64_t(card->csd.capacity) * card->csd.sector_size;
  const char* fsName = !ok ? "?" : fs->fs_type == FS_FAT32 ? "FAT32" : fs->fs_type == FS_FAT16 ? "FAT16"
                                   : fs->fs_type == FS_FAT12 ? "FAT12" : "other";
  const char* type = card->is_mmc ? "MMC" : (card->ocr & SD_OCR_SDHC_CAP) ? "SDHC/SDXC" : "SDSC";
  char name[sizeof(card->cid.name) + 1];
  memcpy(name, card->cid.name, sizeof(card->cid.name));
  name[sizeof(card->cid.name)] = 0;
  for (char* p = name; *p; ++p)
    if (*p == ',' || *p < 32 || *p > 126) *p = '_';
  say("S,info,type=%s,name=%s,size_mb=%lu,free_mb=%lu,fs=%s,cluster_kb=%lu,width=%d,clock_khz=%d,buffer=%s:%lu,"
      "internal_free_kb=%u,internal_largest_kb=%u",
      type, name, (unsigned long)(size >> 20), (unsigned long)(freeBytes >> 20), fsName,
      ok ? (unsigned long)(fs->csize * sectorSize(fs) / 1024) : 0UL, busWidth, clockKhz,
      ringInPsram ? "psram" : "internal", (unsigned long)ringCap,
      unsigned(heap_caps_get_free_size(MALLOC_CAP_INTERNAL) / 1024),
      unsigned(heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL) / 1024));
}

// Sequential write then read of a 4 MB test file in 32 kB pieces (POSIX write/read: stdio's unbuffered fread
// goes a byte at a time). worst_write_ms is the longest single write: cards pause now and then to erase and
// remap blocks, which is why recording buffers frames.
void bench() {
  if (current != State::Ready) {
    say("S,bench,error=%s", stateName(current));
    return;
  }
  constexpr size_t CHUNK = 32 * 1024;
  constexpr int CHUNKS = 128;
  uint8_t* buf = static_cast<uint8_t*>(heap_caps_malloc(CHUNK, MALLOC_CAP_DMA));
  if (!buf) {
    say("S,bench,error=no_memory");
    return;
  }
  for (size_t i = 0; i < CHUNK; ++i) buf[i] = uint8_t(i * 31 + 7);
  const char* path = "/sd/_bench.tmp";
  int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0666);
  if (fd < 0) {
    free(buf);
    say("S,bench,error=open (errno %d)", errno);
    return;
  }
  int64_t worst = 0;
  bool failed = false;
  const int64_t t0 = nowUs();
  for (int i = 0; i < CHUNKS && !failed; ++i) {
    const int64_t a = nowUs();
    failed = write(fd, buf, CHUNK) != ssize_t(CHUNK);
    worst = std::max(worst, nowUs() - a);
    pumpLog(false);                          // recording carries on meanwhile
  }
  fsync(fd);
  close(fd);
  const int64_t tw = nowUs() - t0;
  int64_t tr = 0;
  if (!failed && (fd = open(path, O_RDONLY)) >= 0) {
    const int64_t t1 = nowUs();
    while (read(fd, buf, CHUNK) == ssize_t(CHUNK)) {
    }
    tr = nowUs() - t1;
    close(fd);
  }
  unlink(path);
  free(buf);
  if (failed) {
    say("S,bench,error=write (errno %d)", errno);
    return;
  }
  const double kb = CHUNK * CHUNKS / 1024.0;
  say("S,bench,write_kBps=%lu,read_kBps=%lu,worst_write_ms=%.1f,mb=4", (unsigned long)(kb * 1e6 / tw),
      tr ? (unsigned long)(kb * 1e6 / tr) : 0UL, worst / 1000.0);
}

// ---- getting recordings off the card --------------------------------------------------------------------------

bool readAt(int fd, off_t off, void* dst, size_t n) {
  return lseek(fd, off, SEEK_SET) == off && read(fd, dst, n) == ssize_t(n);
}

struct Opened {
  int fd = -1;
  SdFileHeader h;
  uint32_t records = 0;
};

bool openRecording(const std::string& path, Opened* o) {
  o->fd = open(path.c_str(), O_RDONLY);
  if (o->fd < 0) return false;
  struct stat st;
  if (fstat(o->fd, &st) != 0 || !readAt(o->fd, 0, &o->h, sizeof(o->h)) || memcmp(o->h.magic, "MATLOG01", 8) != 0 ||
      o->h.recordBytes != recordBytes) {
    close(o->fd);
    o->fd = -1;
    return false;
  }
  o->records = st.st_size > off_t(sizeof(SdFileHeader)) ? uint32_t((st.st_size - sizeof(SdFileHeader)) / recordBytes) : 0;
  return true;
}

// UTC (us) of record i, or INT64_MIN if the file has no clock.
int64_t recordUnixUs(const Opened& o, uint32_t i) {
  if (!o.h.clockUnixUs) return INT64_MIN;
  SdRecordHead r;
  if (!readAt(o.fd, off_t(sizeof(SdFileHeader)) + off_t(i) * recordBytes, &r, sizeof(r))) return INT64_MIN;
  return o.h.clockUnixUs + (r.boardUs - o.h.clockBoardUs);
}

uint32_t firstAtOrAfter(const Opened& o, int64_t unixUs) {
  uint32_t lo = 0, hi = o.records;
  while (lo < hi) {
    const uint32_t mid = lo + (hi - lo) / 2;
    if (recordUnixUs(o, mid) < unixUs) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

void dumpList() {
  closeFiles();                              // so the newest file is complete on the card
  int n = 0;
  for (const auto& path : allRecordings()) {
    Opened o;
    if (!openRecording(path, &o)) continue;
    const int64_t a = o.records ? recordUnixUs(o, 0) : INT64_MIN, b = o.records ? recordUnixUs(o, o.records - 1) : INT64_MIN;
    say("D,file,%s,%lu,%lu,%lld,%lld", path.c_str() + strlen(MOUNT), (unsigned long)(o.records * recordBytes + 512),
        (unsigned long)o.records, (long long)(a == INT64_MIN ? -1 : a / 1000000),
        (long long)(b == INT64_MIN ? -1 : b / 1000000));
    close(o.fd);
    ++n;
    pumpLog(false);
  }
  say("D,list_end,%d", n);
}

// Every byte or none: the USB driver drops what it can't queue once the host has been quiet for its timeout,
// so keep offering the rest until it's taken, and give up only if the host stays away.
bool usbWriteAll(const uint8_t* p, size_t n) {
  int64_t lastProgress = nowUs();
  while (n) {
    const size_t w = Serial.write(p, n);
    if (w) {
      p += w;
      n -= w;
      lastProgress = nowUs();
    } else if (nowUs() - lastProgress > 5000000) {
      return false;
    } else {
      vTaskDelay(1);
    }
  }
  return true;
}

bool usbOut(const char* fmt, ...) {
  char line[160];
  va_list ap;
  va_start(ap, fmt);
  const int n = vsnprintf(line, sizeof(line), fmt, ap);
  va_end(ap);
  return usbWriteAll(reinterpret_cast<const uint8_t*>(line), size_t(std::min<int>(n, sizeof(line) - 1)));
}

// A block of binary: "<kind>,<bytes>,<crc32 hex>" then the bytes. CRC-32 as zlib.crc32.
bool usbBlock(const char* kind, const void* data, size_t n) {
  const uint32_t crc = esp_rom_crc32_le(0, static_cast<const uint8_t*>(data), n);
  return usbOut("%s,%u,%08lx\n", kind, unsigned(n), (unsigned long)crc) &&
         usbWriteAll(static_cast<const uint8_t*>(data), n);
}

void dumpGet(uint32_t fromUnix, uint32_t toUnix) {
  const bool all = fromUnix == 0 && toUnix == 0;
  const int64_t a = int64_t(fromUnix) * 1000000, b = (int64_t(toUnix) + 1) * 1000000;
  closeFiles();                              // dump closed files; recording goes on into a new one
  uint8_t* buf = static_cast<uint8_t*>(heap_caps_malloc(DUMP_RECORDS * recordBytes, MALLOC_CAP_DMA));
  if (!buf) {
    say("D,error,no memory");
    return;
  }
  usbQuietFlag = false;
  usbBusyFlag = true;
  const int64_t waitStart = nowUs();
  while (!usbQuietFlag && nowUs() - waitStart < 2000000) vTaskDelay(pdMS_TO_TICKS(5));
  if (!usbQuietFlag) {
    usbBusyFlag = false;
    free(buf);
    say("D,error,the scan loop did not release USB");
    return;
  }
  abortDump = false;
  Serial.setTxTimeoutMs(2000);               // a host pausing for a moment must not cost data
  uint64_t records = 0, bytes = 0;
  bool ok = usbOut("D,begin,%u,%u\n", unsigned(recordBytes), unsigned(sizeof(SdFileHeader)));
  for (const auto& path : allRecordings()) {
    if (abortDump || !ok) break;
    Opened o;
    if (!openRecording(path, &o)) continue;
    uint32_t i0 = 0, i1 = o.records;
    if (!all) {
      if (!o.h.clockUnixUs) i1 = 0;          // no clock: only in a full dump
      else {
        i0 = firstAtOrAfter(o, a);
        i1 = firstAtOrAfter(o, b);
      }
    }
    if (i1 > i0) {
      ok = usbOut("D,file,%s,%lu\n", path.c_str() + strlen(MOUNT), (unsigned long)(i1 - i0)) &&
           usbBlock("D,header", &o.h, sizeof(o.h));
      for (uint32_t i = i0; i < i1 && !abortDump && ok;) {
        const uint32_t k = std::min(DUMP_RECORDS, i1 - i);
        const size_t n = size_t(k) * recordBytes;
        if (!readAt(o.fd, off_t(sizeof(SdFileHeader)) + off_t(i) * recordBytes, buf, n)) break;
        ok = usbBlock("D,data", buf, n);
        i += k;
        records += k;
        bytes += n;
        pumpLog(false);                      // recording carries on
      }
    }
    close(o.fd);
  }
  if (abortDump) usbOut("D,error,aborted\n");
  if (ok) usbOut("D,end,%llu,%llu\n", (unsigned long long)records, (unsigned long long)bytes);
  Serial.flush();
  Serial.setTxTimeoutMs(100);                // the driver's default again
  free(buf);
  usbBusyFlag = false;
  if (!ok) say("D,error,the USB host stopped reading; download abandoned");
}

void handle(const Request& r) {
  const char* c = r.text;
  if (strcmp(c, "S,info") == 0) {
    info();
  } else if (strcmp(c, "S,bench") == 0) {
    bench();
    info();
  } else if (strncmp(c, "S,mount", 7) == 0) {
    int width = 0, khz = 0;
    if (sscanf(c, "S,mount,%d,%d", &width, &khz) == 2 && (width == 1 || width == 4) && khz >= 400) {
      busWidth = width;
      clockKhz = khz;
    }
    unmount();
    if (cardIn()) {
      setState(State::Mounting);
      setState(mount());
    } else {
      setState(State::NoCard);
    }
    info();
  } else if (strcmp(c, "S,log,on") == 0 || strcmp(c, "S,log,off") == 0) {
    logOn = c[7] == 'n';
    Preferences prefs;
    if (prefs.begin("mat", false)) {
      prefs.putBool("sdlog", logOn);
      prefs.end();
    }
    say("S,log,%s", logOn ? "on" : "off");
  } else if (strcmp(c, "D,list") == 0) {
    dumpList();
  } else if (strncmp(c, "D,get", 5) == 0) {
    unsigned long from = 0, to = 0;
    if (!r.usb) say("D,error,D,get streams over USB only: send it on the USB port");
    else if (current != State::Ready) say("D,error,card %s", stateName(current));
    else if (sscanf(c, "D,get,%lu,%lu", &from, &to) != 2 && strcmp(c, "D,get") != 0) say("D,error,usage D,get,<from_unix>,<to_unix>");
    else dumpGet(uint32_t(from), uint32_t(to));
  }
}

void task(void*) {
  pinMode(pins::SD_CD, INPUT);   // 10k pull-up on the board
  {
    Preferences prefs;
    if (prefs.begin("mat", true)) {
      logOn = prefs.getBool("sdlog", true);
      prefs.end();
    }
  }
  bool in = false;
  int64_t lastDetect = 0;
  for (;;) {
    const int64_t now = nowUs();
    if (now - lastDetect >= DETECT_EVERY_MS * 1000LL) {
      lastDetect = now;
      const bool sense = cardIn();
      if (sense != in) {
        vTaskDelay(pdMS_TO_TICKS(SETTLE_MS));
        if (cardIn() == sense) {
          in = sense;
          if (in) {
            setState(State::Mounting);
            setState(mount());
          } else {
            accepting = false;
            unmount();
            setState(State::NoCard);
          }
        }
      }
    }
    pumpLog(false);
    Request r;
    if (xQueueReceive(requests, &r, pdMS_TO_TICKS(TICK_MS)) == pdTRUE) handle(r);
  }
}

}  // namespace

void begin(uint16_t rows, uint16_t cols, const char* name) {
  gRows = rows;
  gCols = cols;
  recordBytes = sizeof(SdRecordHead) + size_t(rows) * cols * 2;
  strncpy(boardName, name, sizeof(boardName) - 1);
  bootId = esp_random();
  ring = static_cast<uint8_t*>(heap_caps_malloc(RING_BYTES_INTERNAL, MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA));
  ringInPsram = ring == nullptr;
  if (!ring) ring = static_cast<uint8_t*>(heap_caps_malloc(RING_BYTES_PSRAM, MALLOC_CAP_SPIRAM));
  ringCap = ring ? uint32_t((ringInPsram ? RING_BYTES_PSRAM : RING_BYTES_INTERNAL) / recordBytes) : 0;
  if (ringInPsram && ring) {   // the card's DMA can't read PSRAM: stage each batch through internal RAM
    stage = static_cast<uint8_t*>(heap_caps_malloc(STAGE_RECORDS * recordBytes, MALLOC_CAP_DMA));
    if (!stage) {
      free(ring);
      ring = nullptr;
      ringCap = 0;
    }
  }
  requests = xQueueCreate(4, sizeof(Request));
  replies = xQueueCreate(8, sizeof(Line));
  texts = xQueueCreate(12, sizeof(TextLine));
  xTaskCreatePinnedToCore(task, "sdcard", 8192, nullptr, 1, nullptr, 0);
}

State state() { return current; }

const char* stateName(State s) {
  switch (s) {
    case State::NoCard: return "none";
    case State::Mounting: return "mounting";
    case State::Ready: return "ok";
    case State::NoFilesystem: return "nofs";
    case State::Error: return "error";
  }
  return "?";
}

uint32_t freeMb() { return freeMbCached; }

bool request(const char* command, bool fromUsb) {
  static const char* known[] = {"S,info", "S,bench", "S,mount", "S,log,on", "S,log,off", "D,list", "D,get", "D,abort"};
  bool ok = false;
  for (const char* k : known) ok = ok || strncmp(command, k, strlen(k)) == 0;
  if (!ok) return false;
  if (strcmp(command, "D,abort") == 0) {     // must not wait behind the dump it stops
    abortDump = true;
    return true;
  }
  Request r;
  strncpy(r.text, command, sizeof(r.text) - 1);
  r.text[sizeof(r.text) - 1] = 0;
  r.usb = fromUsb;
  return requests && xQueueSend(requests, &r, 0) == pdTRUE;
}

bool takeMessage(char* out, size_t size) {
  Line line;
  if (!replies || size == 0 || xQueueReceive(replies, &line, 0) != pdTRUE) return false;
  strncpy(out, line.text, size - 1);
  out[size - 1] = 0;
  return true;
}

void logFrame(const Frame& f, const uint16_t* mv) {
  if (!accepting) return;
  const uint32_t h = head.load(std::memory_order_relaxed);
  if (h - tail.load(std::memory_order_acquire) >= ringCap) {
    ++statDropped;
    return;
  }
  uint8_t* slot = ring + size_t(h % ringCap) * recordBytes;
  SdRecordHead r;
  memcpy(r.magic, "FRM1", 4);
  r.seq = f.seq;
  r.boardUs = f.startUs;
  r.scanUs = f.scanUs;
  r.satMv = f.satMv;
  r.sent = f.sent;
  r.reserved = 0;
  memcpy(slot, &r, sizeof(r));
  memcpy(slot + sizeof(r), mv, size_t(gRows) * gCols * 2);
  head.store(h + 1, std::memory_order_release);
}

void logLine(const char* text, size_t n) {
  if (!accepting || liveNow || !texts) return;
  TextLine t;
  t.us = esp_timer_get_time();
  t.n = uint16_t(std::min(n, sizeof(t.text)));
  memcpy(t.text, text, t.n);
  xQueueSend(texts, &t, 0);
}

void clock(uint32_t unix, uint8_t hundredths, int64_t boardUs, bool valid) {
  portENTER_CRITICAL(&clockMux);
  clockBoardUs = boardUs;
  clockUnixUs = int64_t(unix) * 1000000 + int64_t(hundredths) * 10000;
  clockValid = valid && unix > 0;
  clockSeen = true;
  portEXIT_CRITICAL(&clockMux);
}

LogStats logStats() {
  LogStats s;
  s.on = logOn;
  s.writing = accepting && binFd >= 0;
  s.live = liveNow;
  s.buffered = head.load() - tail.load();
  s.dropped = statDropped;
  s.written = statWritten;
  s.deleted = statDeleted;
  return s;
}

void setLive(bool live) { liveNow.store(live, std::memory_order_relaxed); }

bool usbBusy() { return usbBusyFlag.load(std::memory_order_acquire); }
void usbQuiet() { usbQuietFlag = true; }

}  // namespace sdcard

#endif  // BOARD_PCB
