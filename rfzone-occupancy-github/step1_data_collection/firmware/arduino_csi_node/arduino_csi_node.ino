/*
 * RF-Zone CSI node - Arduino IDE version, publishes over MQTT
 * ------------------------------------------------------------
 * Connects to a fixed 2.4 GHz access point, pings it at PING_HZ, captures the CSI of every
 * frame received from the AP, and publishes it to the MQTT broker on topic  rfzone/csi/<NODE_ID>
 * (payload = the binary packet defined in rfzone/protocol.py, identical to the ESP-IDF/UDP version).
 *
 * Arduino IDE setup
 *   1. Boards Manager: install "esp32 by Espressif Systems" (3.x).
 *   2. Library Manager: install "PubSubClient" (Nick O'Leary).
 *   3. Board: "ESP32 Dev Module" (or your S3/C3 board).  Tools > Core Debug Level: None.
 *   4. Edit the CONFIG block below, set a different NODE_ID on every board, Upload.
 *   5. Serial Monitor at 115200 baud: you should see "connected", "mqtt ok", then a status line every 5 s.
 *
 * Status: written from the ESP-IDF CSI API; NOT yet compiled or run on real hardware.
 * CSI from Arduino code is known to work on ESP32-S3 (e.g. Adafruit's ESPectre port); other chips untested here.
 * Supported chips: ESP32, ESP32-S2, ESP32-S3, ESP32-C3 (C5/C6 use a different CSI config struct).
 */
#include <WiFi.h>
#include <PubSubClient.h>
#include "sdkconfig.h"
#include "esp_wifi.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"

#if __has_include("ping/ping_sock.h")
#include "ping/ping_sock.h"
#define RZ_ESP_PING 1
#elif __has_include(<ESP32Ping.h>)
#include <ESP32Ping.h>          // fallback: slower, blocking ping
#define RZ_ESP_PING 0
#else
#error "No ping API found. Install the 'ESP32Ping' library (Library Manager) or use a newer esp32 core."
#endif

#if !(CONFIG_IDF_TARGET_ESP32 || CONFIG_IDF_TARGET_ESP32S2 || CONFIG_IDF_TARGET_ESP32S3 || CONFIG_IDF_TARGET_ESP32C3)
#error "Unsupported chip for this sketch (see header comment)."
#endif

// ======================= CONFIG =======================
const char*    WIFI_SSID  = "rfzone-ap";
const char*    WIFI_PASS  = "";                 // empty = open network
const char*    MQTT_HOST  = "192.168.50.10";    // PC running the broker (lab-LAN IP)
const uint16_t MQTT_PORT  = 1883;
const char*    MQTT_USER  = "";                 // empty = anonymous
const char*    MQTT_PASS  = "";
const uint8_t  NODE_ID    = 1;                  // 1,2 = lab, 3 = empty space (must match config/rooms.yaml)
const int      PING_HZ    = 50;                 // must equal signal.expected_pps in config/rooms.yaml
// ======================================================

#define CSI_BYTES 128
#define QUEUE_LEN 64

typedef struct __attribute__((packed)) {
  char     magic[2];
  uint8_t  ver;
  uint8_t  node_id;
  uint32_t seq;
  uint64_t ts_us;
  int8_t   rssi;
  int8_t   noise;
  uint8_t  channel;
  uint8_t  flags;      // bits0-1 sig_mode, bit2 40 MHz
  uint16_t len;
} rz_hdr_t;            // 22 bytes

typedef struct {
  rz_hdr_t hdr;
  uint8_t  csi[CSI_BYTES];
} rz_pkt_t;

static QueueHandle_t s_queue;
static uint8_t s_bssid[6];
static volatile uint32_t s_seq = 0, s_dropped = 0, s_cb = 0;
static uint32_t s_published = 0;
static char s_topic[32], s_status_topic[32];

WiFiClient   net;
PubSubClient mqtt(net);

// Runs in the Wi-Fi task: keep it short, never block.
static void csiCallback(void* ctx, wifi_csi_info_t* info) {
  if (!info || !info->buf || info->len < CSI_BYTES) return;
  s_cb++;
  if (memcmp(info->mac, s_bssid, 6) != 0) return;   // only frames sent by our AP
  rz_pkt_t p;
  p.hdr.magic[0] = 'R'; p.hdr.magic[1] = 'Z';
  p.hdr.ver = 1;
  p.hdr.node_id = NODE_ID;
  p.hdr.seq = s_seq++;
  p.hdr.ts_us = (uint64_t)esp_timer_get_time();
  p.hdr.rssi = info->rx_ctrl.rssi;
  p.hdr.noise = info->rx_ctrl.noise_floor;
  p.hdr.channel = info->rx_ctrl.channel;
  p.hdr.flags = (info->rx_ctrl.sig_mode & 0x3) | (info->rx_ctrl.cwb ? 0x4 : 0);
  p.hdr.len = CSI_BYTES;
  memcpy(p.csi, info->buf, CSI_BYTES);
  if (xQueueSend(s_queue, &p, 0) != pdTRUE) s_dropped++;
}

static void startCsi() {
  wifi_csi_config_t c = {};
  c.lltf_en = true;            // legacy LTF: present in every frame -> 52 usable subcarriers
  c.htltf_en = false;
  c.stbc_htltf2_en = false;
  c.ltf_merge_en = true;
  c.channel_filter_en = true;
  c.manu_scale = true;
  c.shift = true;
  ESP_ERROR_CHECK(esp_wifi_set_csi_config(&c));
  ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csiCallback, NULL));
  ESP_ERROR_CHECK(esp_wifi_set_csi(true));
}

#if !RZ_ESP_PING
static void pingTask(void*) {
  for (;;) { Ping.ping(WiFi.gatewayIP(), 1); vTaskDelay(pdMS_TO_TICKS(1000 / PING_HZ)); }
}
#endif

static void startPing() {
#if RZ_ESP_PING
  esp_ping_config_t pc = ESP_PING_DEFAULT_CONFIG();
  pc.count = 0;                                  // forever
  pc.interval_ms = 1000 / PING_HZ;
  pc.timeout_ms = 1000;
  pc.data_size = 1;
  pc.task_stack_size = 3072;
  pc.target_addr.type = IPADDR_TYPE_V4;
  pc.target_addr.u_addr.ip4.addr = (uint32_t)WiFi.gatewayIP();
  esp_ping_callbacks_t cbs = {};
  esp_ping_handle_t h;
  ESP_ERROR_CHECK(esp_ping_new_session(&pc, &cbs, &h));
  ESP_ERROR_CHECK(esp_ping_start(h));
#else
  xTaskCreate(pingTask, "rz_ping", 4096, NULL, 4, NULL);
#endif
}

static bool mqttConnect() {
  char cid[32];
  snprintf(cid, sizeof(cid), "rfzone-node-%d", NODE_ID);
  bool ok = strlen(MQTT_USER)
      ? mqtt.connect(cid, MQTT_USER, MQTT_PASS, s_status_topic, 0, true, "offline")
      : mqtt.connect(cid, NULL, NULL, s_status_topic, 0, true, "offline");
  if (ok) mqtt.publish(s_status_topic, "online", true);
  return ok;
}

void setup() {
  Serial.begin(115200);
  delay(300);
  snprintf(s_topic, sizeof(s_topic), "rfzone/csi/%d", NODE_ID);
  snprintf(s_status_topic, sizeof(s_status_topic), "rfzone/status/%d", NODE_ID);
  s_queue = xQueueCreate(QUEUE_LEN, sizeof(rz_pkt_t));

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);                          // power save would make the sample rate irregular
  esp_wifi_set_protocol(WIFI_IF_STA, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G | WIFI_PROTOCOL_11N);
  esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20);
  WiFi.begin(WIFI_SSID, strlen(WIFI_PASS) ? WIFI_PASS : nullptr);
  Serial.printf("node %d: connecting to %s ", NODE_ID, WIFI_SSID);
  while (WiFi.status() != WL_CONNECTED) { delay(300); Serial.print('.'); }
  memcpy(s_bssid, WiFi.BSSID(), 6);
  Serial.printf("\nconnected: ip %s gw %s ch %d rssi %d\n", WiFi.localIP().toString().c_str(),
                WiFi.gatewayIP().toString().c_str(), WiFi.channel(), WiFi.RSSI());

  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(512);
  mqtt.setKeepAlive(20);

  startCsi();
  startPing();
}

void loop() {
  static uint32_t lastTry = 0, lastLog = 0;
  if (!mqtt.connected()) {
    // drop stale samples while the broker is unreachable
    rz_pkt_t drop; while (xQueueReceive(s_queue, &drop, 0) == pdTRUE) {}
    if (millis() - lastTry > 2000) {
      lastTry = millis();
      Serial.print("mqtt connecting... ");
      Serial.println(mqttConnect() ? "mqtt ok" : "failed (check MQTT_HOST / broker / firewall)");
    }
  } else {
    rz_pkt_t p;
    int n = 0;
    while (n < 25 && xQueueReceive(s_queue, &p, 0) == pdTRUE) {
      if (mqtt.publish(s_topic, (const uint8_t*)&p, sizeof(rz_hdr_t) + p.hdr.len)) s_published++;
      n++;
    }
    mqtt.loop();
  }
  if (millis() - lastLog > 5000) {
    lastLog = millis();
    Serial.printf("published=%u dropped=%u frames_seen=%u rssi=%d heap=%u\n", (unsigned)s_published,
                  (unsigned)s_dropped, (unsigned)s_cb, WiFi.RSSI(), (unsigned)ESP.getFreeHeap());
  }
  delay(1);
}
