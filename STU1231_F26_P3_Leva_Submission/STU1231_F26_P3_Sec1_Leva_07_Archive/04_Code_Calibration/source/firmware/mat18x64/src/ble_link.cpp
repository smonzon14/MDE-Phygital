// Bluetooth LE stream (format in include/ble_link.h). NimBLE-Arduino 1.4.
//
// The scan loop never waits on the radio: sendFrame() packs a frame into a
// buffer and wakes a sender task on core 0, which splits it into notifications.
// If the previous frame is still going out, the new one is dropped, so a slow
// link lowers the viewer's frame rate instead of stalling the scan.
#include "ble_link.h"

#include <Arduino.h>
#include <NimBLEDevice.h>
#include <esp_timer.h>

#include <atomic>
#include <string.h>

namespace blelink {
namespace {

// Random UUIDs for this project; the viewer looks for the same ones.
constexpr const char* SERVICE_UUID = "368f51f3-f23b-4a9c-988e-73f4248b1334";
constexpr const char* STREAM_UUID = "7026fdfb-1429-4648-9998-fca6ddc347ae";
constexpr const char* COMMAND_UUID = "3870747d-14af-4e9e-a336-a938e5f76dca";  // write: one USB-style command

constexpr uint16_t MAX_MTU = 517;               // largest ATT MTU BLE allows
// The radio's transmit bursts disturb the ADC readings (the breadboard's analog
// wires run past the antenna), so transmit no louder than a bedside link needs.
// The controller's default is +9 dBm. Change at run time with "P,<dBm>" on USB.
constexpr int BLE_TX_DBM = -12;
constexpr uint32_t FRAME_DEADLINE_MS = 250;     // give up on a frame after this
constexpr uint32_t LINE_DEADLINE_MS = 200;

struct Line {
  uint16_t len;
  char text[400];  // 'L' + the line (the PCB's I line is ~330 characters; MDE Capture takes up to 400)
};

struct Command {
  char text[COMMAND_MAX];
  int64_t rxUs;  // when it arrived (for K pings: the board's clock at receipt)
};

NimBLEServer* server = nullptr;
NimBLECharacteristic* stream = nullptr;
TaskHandle_t senderTask = nullptr;
QueueHandle_t lineQueue = nullptr;
QueueHandle_t commandQueue = nullptr;

std::atomic<bool> subscribed{false};
std::atomic<uint16_t> connHandle{BLE_HS_CONN_HANDLE_NONE};

// 'S' stamp + 'Z' + rows + cols + sat (2) + at most 2 bytes per cell
uint8_t frameMsg[STAMP_BYTES + 5 + 2 * MAX_CELLS];
size_t frameLen = 0;
std::atomic<bool> framePending{false};  // frameMsg belongs to the sender task while set

std::atomic<uint32_t> statFrames{0}, statDropped{0}, statBytes{0};
uint8_t seq = 0;
int txDbm = BLE_TX_DBM;

// ESP32-S3 BLE levels run from -24 to +21 dBm in 3 dB steps (ESP_PWR_LVL_N24 = 0).
esp_power_level_t levelFor(int dbm) {
  const int level = (constrain(dbm, -24, 21) + 24 + 1) / 3;
  return esp_power_level_t(level);
}

// Advertising, new connections, and every connection slot (only an open
// connection accepts its own setting; the others return an error, ignored).
void applyTxPower() {
  const esp_power_level_t level = levelFor(txDbm);
  esp_ble_tx_power_set(ESP_BLE_PWR_TYPE_ADV, level);
  esp_ble_tx_power_set(ESP_BLE_PWR_TYPE_DEFAULT, level);
  for (int h = ESP_BLE_PWR_TYPE_CONN_HDL0; h <= ESP_BLE_PWR_TYPE_CONN_HDL8; ++h) {
    esp_ble_tx_power_set(esp_ble_power_type_t(h), level);
  }
}

class ServerCallbacks : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer* s, ble_gap_conn_desc* desc) override {
    connHandle = desc->conn_handle;
    // 15-30 ms connection interval (units of 1.25 ms), the fastest Apple devices
    // accept; 4 s supervision timeout (units of 10 ms).
    s->updateConnParams(desc->conn_handle, 12, 24, 0, 400);
    s->setDataLen(desc->conn_handle, 251);  // long link-layer packets
    applyTxPower();                         // the new connection's own slot
  }
  void onDisconnect(NimBLEServer*, ble_gap_conn_desc*) override {
    subscribed = false;
    connHandle = BLE_HS_CONN_HANDLE_NONE;
    // NimBLE restarts advertising on its own after a disconnect.
  }
};

class StreamCallbacks : public NimBLECharacteristicCallbacks {
  void onSubscribe(NimBLECharacteristic*, ble_gap_conn_desc* desc, uint16_t subValue) override {
    connHandle = desc->conn_handle;
    subscribed = (subValue & 1) != 0;  // bit 0: notifications on
  }
};

// A write to the command characteristic is one command line, as on USB. Queued
// for the main loop (this runs on the NimBLE host task).
class CommandCallbacks : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* c) override {
    const std::string v = c->getValue();
    Command cmd;
    cmd.rxUs = esp_timer_get_time();
    size_t n = 0;
    for (char ch : v) {
      if (ch == '\n' || ch == '\r' || n >= sizeof(cmd.text) - 1) break;
      cmd.text[n++] = ch;
    }
    cmd.text[n] = 0;
    if (n) xQueueSend(commandQueue, &cmd, 0);
  }
};

// One notification. NimBLE keeps every chunk in its buffer pool until the radio
// has sent it, so a nearly empty pool is the link's backpressure: wait for it,
// up to the message's deadline.
bool notifyChunk(const uint8_t* data, size_t n, uint32_t deadline) {
  const int blocksNeeded = int(n / 200) + 3;
  while (os_msys_num_free() < blocksNeeded) {
    if (!subscribed || int32_t(millis() - deadline) > 0) return false;
    vTaskDelay(1);
  }
  os_mbuf* om = ble_hs_mbuf_from_flat(data, n);
  if (!om) return false;
  return ble_gattc_notify_custom(connHandle, stream->getHandle(), om) == 0;  // consumes om
}

bool sendMessage(const uint8_t* msg, size_t len, uint32_t deadline) {
  const uint16_t handle = connHandle;
  if (!subscribed || handle == BLE_HS_CONN_HANDLE_NONE) return false;
  const uint16_t mtu = ble_att_mtu(handle);
  if (mtu < 23) return false;
  const size_t room = mtu - 3 - 2;  // ATT notify header, then our seq/index bytes
  uint8_t chunk[MAX_MTU];
  const uint8_t s = seq++;
  size_t off = 0;
  for (uint32_t index = 0;; ++index) {
    const size_t n = min(room, len - off);
    const bool last = off + n >= len;
    chunk[0] = s;
    chunk[1] = (index & 0x7F) | (last ? 0x80 : 0);  // wraps after 128 chunks (only at tiny MTUs)
    memcpy(chunk + 2, msg + off, n);
    if (!notifyChunk(chunk, n + 2, deadline)) return false;
    statBytes += n + 2;
    off += n;
    if (last) return true;
  }
}

void senderLoop(void*) {
  Line line;
  for (;;) {
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    while (xQueueReceive(lineQueue, &line, 0) == pdTRUE) {
      sendMessage(reinterpret_cast<const uint8_t*>(line.text), line.len, millis() + LINE_DEADLINE_MS);
    }
    if (framePending) {
      if (sendMessage(frameMsg, frameLen, millis() + FRAME_DEADLINE_MS)) ++statFrames;
      else ++statDropped;
      framePending = false;
    }
  }
}

}  // namespace

void begin() {
  const uint64_t mac = ESP.getEfuseMac();  // MAC byte 0 in the low bits
  char name[16];
  snprintf(name, sizeof(name), "BedMat-%02X%02X", unsigned((mac >> 32) & 0xFF), unsigned((mac >> 40) & 0xFF));

  NimBLEDevice::init(name);
  NimBLEDevice::setMTU(MAX_MTU);
  applyTxPower();
  server = NimBLEDevice::createServer();
  server->setCallbacks(new ServerCallbacks());
  NimBLEService* service = server->createService(SERVICE_UUID);
  stream = service->createCharacteristic(STREAM_UUID, NIMBLE_PROPERTY::NOTIFY);
  stream->setCallbacks(new StreamCallbacks());
  commandQueue = xQueueCreate(4, sizeof(Command));
  NimBLECharacteristic* command =
      service->createCharacteristic(COMMAND_UUID, NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR);
  command->setCallbacks(new CommandCallbacks());
  service->start();

  lineQueue = xQueueCreate(8, sizeof(Line));
  xTaskCreatePinnedToCore(senderLoop, "ble_tx", 4096, nullptr, 2, &senderTask, 0);

  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  adv->addServiceUUID(SERVICE_UUID);
  adv->setScanResponse(true);  // the name goes in the scan response
  adv->start();
}

bool active() { return subscribed; }

int setTxPower(int dbm) {
  txDbm = int(levelFor(dbm)) * 3 - 24;
  applyTxPower();
  return txDbm;
}

void allowAdvertising(bool allowed) {
  if (connHandle != BLE_HS_CONN_HANDLE_NONE) return;  // connected: not advertising anyway
  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  if (allowed && !adv->isAdvertising()) adv->start();
  else if (!allowed && adv->isAdvertising()) adv->stop();
}

bool sendFrame(const uint16_t* mv, uint8_t rows, uint8_t cols, uint16_t satMv, const Stamp& stamp) {
  if (!subscribed) return false;
  if (framePending) {
    ++statDropped;
    return false;
  }
  if (size_t(rows) * cols > MAX_CELLS) return false;
  frameLen = encodeStampedFrame(mv, rows, cols, satMv, stamp, frameMsg);
  framePending = true;
  xTaskNotifyGive(senderTask);
  return true;
}

void sendLine(const char* text, size_t n) {
  if (!subscribed) return;
  while (n && (text[n - 1] == '\n' || text[n - 1] == '\r')) --n;
  Line line;
  if (n > sizeof(line.text) - 1) n = sizeof(line.text) - 1;
  line.text[0] = 'L';
  memcpy(line.text + 1, text, n);
  line.len = uint16_t(n + 1);
  if (xQueueSend(lineQueue, &line, 0) == pdTRUE) xTaskNotifyGive(senderTask);
}

bool takeCommand(char* out, size_t size, int64_t* rxUs) {
  Command cmd;
  if (!commandQueue || size == 0 || xQueueReceive(commandQueue, &cmd, 0) != pdTRUE) return false;
  strncpy(out, cmd.text, size - 1);
  out[size - 1] = 0;
  if (rxUs) *rxUs = cmd.rxUs;
  return true;
}

Stats takeStats() {
  Stats s;
  s.frames = statFrames.exchange(0);
  s.dropped = statDropped.exchange(0);
  s.bytes = statBytes.exchange(0);
  s.active = subscribed;
  s.advertising = NimBLEDevice::getAdvertising()->isAdvertising();
  s.dbm = int8_t(txDbm);
  const uint16_t handle = connHandle;
  s.mtu = handle == BLE_HS_CONN_HANDLE_NONE ? 0 : ble_att_mtu(handle);
  return s;
}

}  // namespace blelink
