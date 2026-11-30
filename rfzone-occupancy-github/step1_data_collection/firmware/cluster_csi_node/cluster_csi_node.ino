/*
 * RF-Zone cluster CSI node: ONE sketch for every board (1 master + up to 5 slaves).
 *
 *   router / hotspot  )))  every board measures CSI from the frames it receives from it (Wi-Fi, 2.4 GHz)
 *   slave (USB power adapter)  --ESP-NOW radio, board to board-->  master  --USB serial-->  computer
 *
 * The readings go directly from board to board, so the network does not have to let its devices talk to each other.
 * Both radios share one channel: all boards must be on the same Wi-Fi channel (automatic on a hotspot or single router; on a
 * network with several access points a slave that hears no master tries the other channels) and within radio range.
 *
 * Nothing is configured per board and no MAC address has to be typed:
 *   - Role:    the board that hears the PC program on its USB port ("HOST" every 2 s) becomes MASTER.
 *              Every other board is a SLAVE. The role is decided again at each power-on.
 *   - Master:  announces itself by radio broadcast once a second.
 *   - Numbers: the master is node 1; it gives slaves 2, 3, ... in the order they first appear and remembers them in flash.
 *   - Chip:    detected at compile time, and the CSI settings follow it. Chip types can be mixed, in either role:
 *                ESP32, ESP32-S2, ESP32-S3, ESP32-C3   esp32 core 2.0.17 or 3.x
 *                ESP32-C5, ESP32-C6                     esp32 core 3.x only (kept on 2.4 GHz, 802.11b/g)
 *              Not possible: ESP32-H2 / H4 / P4 (no Wi-Fi), ESP32-C2 / C61 (not in the standard Arduino core), ESP8266.
 *              flash.py (next to this folder) detects the connected chip and builds / uploads with the right settings.
 *
 * Serial output at 921600 baud:
 *   D,<seq>,<ms>,<rssi>,<noise>,<channel>,<amp0..amp51>                       this board's own frames
 *   S,<node>,<mac>,<chip>,<seq>,<ms>,<rssi>,<noise>,<channel>,<amp0..amp51>   (master only) a slave's frames
 *   # ...                                                                     status text
 * Host commands, one per line: HOST, SCAN, WIFI<TAB>ssid<TAB>password, WIFICLEAR, RESET<TAB>mac, NODESCLEAR
 *
 * Status LED
 *   3 quick flashes at power-on ........ board started
 *   fast blinking (4 Hz) ............... joining Wi-Fi, or joined but no CSI frames
 *   slow even blinking (1 Hz) .......... slave: frames OK but the master is not heard
 *   ONE short flash per second ......... master, working
 *   TWO short flashes per second ....... slave, working and linked to the master
 *   LED permanently on or off .......... no power, crashed, or this board's LED is on another pin (see LED_PIN_OVERRIDE)
 *
 * The radio messages are not encrypted or authenticated: use it where nobody is trying to interfere.
 */
#include <WiFi.h>
#include <WiFiUdp.h>
#include <Preferences.h>
#include <math.h>
#include "sdkconfig.h"
#include "esp_wifi.h"
#include "esp_now.h"
#include "ping/ping_sock.h"
#include "lwip/etharp.h"
#include "lwip/netif.h"
#include "lwip/tcpip.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#if CONFIG_IDF_TARGET_ESP32S3
#include "esp32-hal-rmt.h"
#include "esp32-hal-rgb-led.h"
#endif

#if CONFIG_IDF_TARGET_ESP32
#define CHIP_NAME "ESP32"
#elif CONFIG_IDF_TARGET_ESP32S2
#define CHIP_NAME "ESP32-S2"
#elif CONFIG_IDF_TARGET_ESP32S3
#define CHIP_NAME "ESP32-S3"
#elif CONFIG_IDF_TARGET_ESP32C3
#define CHIP_NAME "ESP32-C3"
#elif CONFIG_IDF_TARGET_ESP32C5
#define CHIP_NAME "ESP32-C5"
#elif CONFIG_IDF_TARGET_ESP32C6
#define CHIP_NAME "ESP32-C6"
#else
#error "Unsupported chip: use ESP32, S2, S3, C3, C5 or C6 (H2/H4/P4 have no Wi-Fi; C2/C61 are not in the Arduino core)."
#endif
#if CONFIG_IDF_TARGET_ESP32C5 || CONFIG_IDF_TARGET_ESP32C6
#define HE_CHIP 1                                  // Wi-Fi 6 chips: different CSI settings and layout
#else
#define HE_CHIP 0
#endif

// ======================= CONFIG (same for all boards) =======================
const char* ROUTER_SSID  = "";            // your router's 2.4 GHz name. If set, it is always tried first.
const char* ROUTER_PASS  = "";
const char* DEFAULT_SSID = "";    // fallback network, tried last
const char* DEFAULT_PASS = "";
const char* CLUSTER_ID   = "rfzone";      // change (up to 8 characters) if a second RF-Zone setup is within radio range
// #define LED_PIN_OVERRIDE 8             // set if your board's LED is on another pin
#define LED_ACTIVE_LOW 0                  // 1 for boards whose LED lights when the pin is LOW (e.g. many C3 "super mini")
// ============================================================================

#if defined(LED_PIN_OVERRIDE)
const int LED_PIN = LED_PIN_OVERRIDE;
#elif defined(LED_BUILTIN)
const int LED_PIN = LED_BUILTIN;
#else
const int LED_PIN = 2;
#endif

const int      PING_HZ      = 20;
const int      MAX_FPS      = 25;         // same frame-rate cap on every node (the master also hears the slaves' traffic)
const int      MAXN         = 5;          // remembered networks
const int      MAX_SLAVES   = 5;          // node numbers 2..6
const uint32_t MASTER_LOST_MS = 5000;
const uint32_t NO_CSI_RESTART_MS = 60000;
const uint32_t HUNT_MS = 20000;           // slave without a master: how often it moves to another channel of the same network

struct Frame { uint32_t seq, ms; int8_t rssi, noise; uint8_t ch; float amp[52]; };

// radio messages (ESP-NOW, at most 250 bytes)
enum : uint8_t { M_BEACON = 1, M_HELLO, M_ID, M_DATA, M_RESET };
struct __attribute__((packed)) Msg {
  char magic[3]; uint8_t type; char cluster[8];
  char chip[10];                                                        // HELLO, DATA
  uint8_t node;                                                         // ID
  uint32_t seq, ms; int8_t rssi, noise; uint8_t ch; uint16_t amp[52];   // DATA (amplitude x 10)
};
static_assert(sizeof(Msg) <= 250, "ESP-NOW message too long");
const size_t M_SHORT = offsetof(Msg, seq);                              // everything but DATA
struct Rx { uint8_t mac[6]; uint8_t len; uint8_t data[sizeof(Msg)]; };
static const uint8_t BCAST[6] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};

String nS[MAXN], nP[MAXN]; int nN = 0;    // remembered networks, newest first
String WIFI_SSID, wifiPass;
Preferences prefs;
static uint8_t s_bssid[6];
static volatile uint32_t s_seq = 0, s_pingOk = 0;
static QueueHandle_t s_queue, s_rx;
WiFiUDP trafficUdp;

static bool      isMaster = false;
static char      myMac[13];                       // 12 hex digits
static String    slaveMac[MAX_SLAVES];            // master: index i = node i+2 (persistent)
static uint32_t  slaveSeen[MAX_SLAVES];           // master: millis() of the last message from each slave
static uint8_t   masterMac[6];                    // slave
static uint32_t  masterSeen = 0;                  // slave: millis of the last message from the master, 0 = none
static int       myNode = 0;                      // slave: number given by the master

// ESP32-S3 boards differ: most have an addressable RGB LED on GPIO 48 or GPIO 38, a few a plain LED on GPIO 2. All three are driven,
// so no setting is needed. (Some boards need their "RGB" solder pads bridged.) LED_PIN_OVERRIDE switches back to one plain pin.
#if CONFIG_IDF_TARGET_ESP32S3 && !defined(LED_PIN_OVERRIDE)
static void ledInit() { pinMode(2, OUTPUT); }
static void ledSet(bool on) {
  static int last = -1;
  if ((int)on == last) return;
  last = on;
  digitalWrite(2, on);
  const uint8_t pins[2] = {48, 38};
  const uint8_t green = on ? 48 : 0;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  for (int p = 0; p < 2; p++) rgbLedWrite(pins[p], 0, green, 0);
#else
  static rmt_obj_t* rmt[2] = {NULL, NULL};                      // core 2.x neopixelWrite() can only drive one pin
  rmt_data_t d[24];
  const uint32_t grb = (uint32_t)green << 16;                   // order on the wire: green, red, blue
  for (int i = 0; i < 24; i++) {
    bool one = grb & (1UL << (23 - i));
    d[i].level0 = 1; d[i].duration0 = one ? 8 : 4; d[i].level1 = 0; d[i].duration1 = one ? 4 : 8;   // units of 0.1 us
  }
  for (int p = 0; p < 2; p++) {
    if (!rmt[p]) { rmt[p] = rmtInit(pins[p], RMT_TX_MODE, RMT_MEM_64); if (rmt[p]) rmtSetTick(rmt[p], 100); }
    if (rmt[p]) rmtWriteBlocking(rmt[p], d, 24);
  }
#endif
}
#else
static void ledInit() { pinMode(LED_PIN, OUTPUT); }
static void ledSet(bool on) { digitalWrite(LED_PIN, (on != (bool)LED_ACTIVE_LOW) ? HIGH : LOW); }
#endif
static bool masterLinked() { return masterSeen && millis() - masterSeen < MASTER_LOST_MS; }

// ---------------------------------------------------------------- remembered networks
void loadNets() {
  nN = min((int)prefs.getInt("n", 0), MAXN);
  if (nN == 0 && prefs.isKey("ssid")) { nS[0] = prefs.getString("ssid"); nP[0] = prefs.getString("pass", ""); nN = 1; }
  for (int i = 0; i < nN; i++) { nS[i] = prefs.getString(("s" + String(i)).c_str(), nS[i]); nP[i] = prefs.getString(("p" + String(i)).c_str(), nP[i]); }
}
void saveNets() {
  prefs.putInt("n", nN);
  for (int i = 0; i < nN; i++) { prefs.putString(("s" + String(i)).c_str(), nS[i]); prefs.putString(("p" + String(i)).c_str(), nP[i]); }
}
void addNet(const String& ssid, const String& pass) {
  int j = -1; for (int i = 0; i < nN; i++) if (nS[i] == ssid) j = i;
  if (j < 0) { j = min(nN, MAXN - 1); if (nN < MAXN) nN++; }
  for (int i = j; i > 0; i--) { nS[i] = nS[i - 1]; nP[i] = nP[i - 1]; }
  nS[0] = ssid; nP[0] = pass; saveNets();
}

// ---------------------------------------------------------------- radio link between the boards
static void radioSend(const uint8_t* mac, Msg& m, uint8_t type) {
  if (!esp_now_is_peer_exist(mac)) {
    esp_now_peer_info_t p = {};
    memcpy(p.peer_addr, mac, 6); p.ifidx = WIFI_IF_STA;                  // channel 0 = the one Wi-Fi is on
    if (esp_now_add_peer(&p) != ESP_OK) return;
  }
  memcpy(m.magic, "RZ2", 3); m.type = type; strncpy(m.cluster, CLUSTER_ID, sizeof m.cluster);
  esp_now_send(mac, (const uint8_t*)&m, type == M_DATA ? sizeof(Msg) : M_SHORT);
}

static void radioQueue(const uint8_t* mac, const uint8_t* data, int len) {   // Wi-Fi task: only queue
  if (len < (int)M_SHORT || len > (int)sizeof(Msg) || memcmp(data, "RZ2", 3)) return;
  Rx r; memcpy(r.mac, mac, 6); r.len = len; memcpy(r.data, data, len);
  xQueueSend(s_rx, &r, 0);
}
#if ESP_ARDUINO_VERSION_MAJOR >= 3
static void onRadio(const esp_now_recv_info_t* info, const uint8_t* data, int len) { radioQueue(info->src_addr, data, len); }
#else
static void onRadio(const uint8_t* mac, const uint8_t* data, int len) { radioQueue(mac, data, len); }
#endif

static void startRadio() {
  esp_err_t e = esp_now_init();
  if (e == ESP_OK) e = esp_now_register_recv_cb(onRadio);
  if (e != ESP_OK) Serial.printf("# radio link could not be started: %s\n", esp_err_to_name(e));
  else             Serial.println("# radio link: ESP-NOW");
}

static void becomeMaster() {
  if (isMaster) return;
  isMaster = true; masterSeen = 0; myNode = 1;
  Serial.printf("# role: MASTER (node 1), chip %s, mac %s\n", CHIP_NAME, myMac);
}

static int nodeFor(const String& mac) {           // master: node number of this slave, assigning a new one if needed
  for (int i = 0; i < MAX_SLAVES; i++) if (slaveMac[i] == mac) return i + 2;
  for (int i = 0; i < MAX_SLAVES; i++) if (!slaveMac[i].length()) {
    slaveMac[i] = mac; prefs.putString(("c" + String(i)).c_str(), mac);
    Serial.printf("# new slave %s is node %d\n", mac.c_str(), i + 2);
    return i + 2;
  }
  return 0;                                       // table full: send NODESCLEAR after replacing boards
}

static void macText(const uint8_t* m, char* out) { snprintf(out, 13, "%02x%02x%02x%02x%02x%02x", m[0], m[1], m[2], m[3], m[4], m[5]); }

static void pollRadio() {
  Rx r; Msg m;
  static char line[600];
  for (int guard = 0; guard < 40 && xQueueReceive(s_rx, &r, 0) == pdTRUE; guard++) {
    memset(&m, 0, sizeof m); memcpy(&m, r.data, r.len);
    if (strncmp(m.cluster, CLUSTER_ID, sizeof m.cluster)) continue;
    if (isMaster) {
      if (m.type != M_HELLO && !(m.type == M_DATA && r.len == sizeof(Msg))) continue;
      char mac[13]; macText(r.mac, mac);
      int node = nodeFor(mac);
      if (!node) continue;
      slaveSeen[node - 2] = millis();
      if (m.type == M_HELLO) {
        Msg a = {}; a.node = node; radioSend(r.mac, a, M_ID);
      } else {
        int n = snprintf(line, sizeof line, "%u,%u,%d,%d,%d", (unsigned)m.seq, (unsigned)m.ms, m.rssi, m.noise, m.ch);
        for (int i = 0; i < 52; i++) n += snprintf(line + n, sizeof line - n, ",%.1f", m.amp[i] / 10.0f);
        m.chip[sizeof m.chip - 1] = 0;
        Serial.printf("S,%d,%s,%s,%s\n", node, mac, m.chip, line);
      }
    } else {
      if (m.type != M_BEACON && m.type != M_ID && m.type != M_RESET) continue;
      if (masterLinked() && memcmp(r.mac, masterMac, 6)) continue;          // stay with the current master
      if (m.type == M_RESET) { Serial.println("# reset requested by the master"); Serial.flush(); delay(100); ESP.restart(); }
      if (!masterLinked()) { char mac[13]; macText(r.mac, mac); Serial.printf("# master found: %s\n", mac); }
      memcpy(masterMac, r.mac, 6); masterSeen = millis();
      if (m.type == M_ID) myNode = m.node;
    }
  }
}

static void clusterTick(uint32_t now) {            // once per second
  static uint32_t last = 0;
  if (now - last < 1000) return;
  last = now;
  Msg m = {}; strncpy(m.chip, CHIP_NAME, sizeof m.chip - 1);
  if (isMaster)              radioSend(BCAST, m, M_BEACON);
  else if (masterLinked())   radioSend(masterMac, m, M_HELLO);
}

// ---------------------------------------------------------------- host commands over USB serial
static void handleCommand(String& buf) {
  if (buf == "HOST") { becomeMaster(); return; }
  if (buf == "SCAN") {
    bool joined = WiFi.status() == WL_CONNECTED;
    if (!joined) { WiFi.disconnect(); delay(300); }
    int n = WiFi.scanNetworks(false, true);
    for (int i = 0; i < n; i++)
      Serial.printf("# net\t%s\t%d\t%d\t%d\n", WiFi.SSID(i).c_str(), WiFi.channel(i), WiFi.RSSI(i), WiFi.encryptionType(i) == WIFI_AUTH_OPEN ? 0 : 1);
    if (n < 0) Serial.printf("# scan failed (%d)\n", n);
    Serial.println("# scan done");
    WiFi.scanDelete();
  } else if (buf == "WIFICLEAR") {
    prefs.putInt("n", 0); Serial.println("\n# all saved networks forgotten - restarting"); Serial.flush(); delay(200); ESP.restart();
  } else if (buf.startsWith("WIFI\t")) {
    int a = buf.indexOf('\t', 5);
    String ssid = a < 0 ? buf.substring(5) : buf.substring(5, a), pass = a < 0 ? "" : buf.substring(a + 1);
    if (ssid.length()) {
      addNet(ssid, pass);
      Serial.printf("\n# wifi saved: '%s' (%d remembered) - restarting\n", ssid.c_str(), nN); Serial.flush(); delay(200); ESP.restart();
    }
  } else if (buf == "NODESCLEAR") {
    for (int i = 0; i < MAX_SLAVES; i++) { slaveMac[i] = ""; slaveSeen[i] = 0; prefs.remove(("c" + String(i)).c_str()); }
    Serial.println("# slave numbers forgotten");
  } else if (buf.startsWith("RESET\t") && isMaster && WiFi.status() == WL_CONNECTED) {
    String mac = buf.substring(6);
    for (int i = 0; i < MAX_SLAVES; i++) if (slaveMac[i] == mac && slaveSeen[i]) {
      uint8_t b[6]; for (int k = 0; k < 6; k++) b[k] = strtoul(mac.substring(2 * k, 2 * k + 2).c_str(), NULL, 16);
      Msg m = {}; radioSend(b, m, M_RESET);
    }
  }
}

static void pollSerial() {
  static String buf;
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\n' || ch == '\r') { if (buf.length()) handleCommand(buf); buf = ""; }
    else if (buf.length() < 140) buf += ch;
  }
}

// ---------------------------------------------------------------- CSI: the callback only queues, loop() prints / sends
static void csiCb(void*, wifi_csi_info_t* info) {
  if (!info || !info->buf || info->len < (HE_CHIP ? 106 : 128)) return;
  if (memcmp(info->mac, s_bssid, 6) != 0) return;               // only frames from our access point
  static float tokens = 3; static uint32_t last = 0;
  uint32_t now = millis();
  tokens = min(3.0f, tokens + (now - last) * MAX_FPS / 1000.0f); last = now;
  if (tokens < 1) return;
  tokens -= 1;
  Frame f;
  f.seq = s_seq++; f.ms = now;
  f.rssi = info->rx_ctrl.rssi; f.noise = info->rx_ctrl.noise_floor; f.ch = info->rx_ctrl.channel;
  const int8_t* d = (const int8_t*)info->buf;                   // [imag, real] pairs
  int cnt = 0;
#if HE_CHIP
  const int loBin = 0, hiBin = 104, dcBin = 52;                 // legacy LTF = 53 subcarriers in order, the middle one (DC) is skipped
#else
  const int loBin = 12, hiBin = 116, dcBin = -1;                // 64-subcarrier layout, guard bands trimmed
#endif
  for (int i = loBin; i <= hiBin && cnt < 52; i += 2) if (i != dcBin) f.amp[cnt++] = sqrtf((float)d[i] * d[i] + (float)d[i + 1] * d[i + 1]);
  while (cnt < 52) f.amp[cnt++] = 0;
  xQueueSend(s_queue, &f, 0);
}

static void drainFrames() {
  Frame f;
  static char line[600];
  while (xQueueReceive(s_queue, &f, 0) == pdTRUE) {
    int n = snprintf(line, sizeof line, "%u,%u,%d,%d,%d", (unsigned)f.seq, (unsigned)f.ms, f.rssi, f.noise, f.ch);
    for (int i = 0; i < 52; i++) n += snprintf(line + n, sizeof line - n, ",%.1f", f.amp[i]);
    Serial.print("D,"); Serial.println(line);
    if (!isMaster && masterLinked()) {
      Msg m = {}; strncpy(m.chip, CHIP_NAME, sizeof m.chip - 1);
      m.seq = f.seq; m.ms = f.ms; m.rssi = f.rssi; m.noise = f.noise; m.ch = f.ch;
      for (int i = 0; i < 52; i++) m.amp[i] = (uint16_t)(f.amp[i] * 10.0f + 0.5f);
      radioSend(masterMac, m, M_DATA);
    }
  }
}

// ---------------------------------------------------------------- Wi-Fi joining
static void blinkJoining() { ledSet((millis() / 125) % 2 == 0); }

struct Ap { int net; int ch; int rssi; uint8_t bssid[6]; };

static bool tryJoin(int j, const String* cS, const String* cP, int ch, const uint8_t* bssid, uint32_t ms) {
  WIFI_SSID = cS[j]; wifiPass = cP[j];
  WiFi.disconnect(); delay(100);
  const char* pw = cP[j].length() ? cP[j].c_str() : NULL;
  if (bssid) WiFi.begin(cS[j].c_str(), pw, ch, bssid);
  else       WiFi.begin(cS[j].c_str(), pw);
  Serial.printf("# connecting to '%s' ", WIFI_SSID.c_str());
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < ms) {
    for (int i = 0; i < 10; i++) { blinkJoining(); pollSerial(); delay(25); }
    Serial.print('.');
  }
  if (WiFi.status() == WL_CONNECTED) return true;
  Serial.printf("\n# status=%d, cannot join '%s'\n", WiFi.status(), WIFI_SSID.c_str());
  return false;
}

static void joinAny() {                            // ROUTER_SSID first, then remembered (newest first), then DEFAULT. Never gives up.
  String cS[MAXN + 2], cP[MAXN + 2]; int cN = 0;
  auto add = [&](const String& s, const String& p) {
    if (!s.length()) return;
    for (int i = 0; i < cN; i++) if (cS[i] == s) return;
    cS[cN] = s; cP[cN++] = p;
  };
  add(ROUTER_SSID, ROUTER_PASS);
  for (int j = 0; j < nN; j++) add(nS[j], nP[j]);
  add(DEFAULT_SSID, DEFAULT_PASS);
  for (;;) {
    Ap aps[24]; int na = 0; bool seen[MAXN + 2] = {false};
    int vis = WiFi.scanNetworks(false, true);
    for (int i = 0; i < vis && na < 24; i++) for (int j = 0; j < cN; j++) if (WiFi.SSID(i) == cS[j]) {
      seen[j] = true; aps[na].net = j; aps[na].ch = WiFi.channel(i); aps[na].rssi = WiFi.RSSI(i); memcpy(aps[na].bssid, WiFi.BSSID(i), 6); na++;
    }
    WiFi.scanDelete();
    bool ok = false;
    for (int j = 0; j < cN && !ok; j++) {
      if (!seen[j]) continue;
      for (int r = 0; r < 3 && !ok; r++) {                     // up to 3 strongest access points of this network
        int best = -1; for (int i = 0; i < na; i++) if (aps[i].net == j && aps[i].rssi > -127 && (best < 0 || aps[i].rssi > aps[best].rssi)) best = i;
        if (best < 0) break;
        ok = tryJoin(j, cS, cP, aps[best].ch, aps[best].bssid, 9000); aps[best].rssi = -128;
      }
      if (!ok) ok = tryJoin(j, cS, cP, 0, NULL, 9000);
    }
    for (int j = 0; j < cN && !ok; j++) if (!seen[j]) ok = tryJoin(j, cS, cP, 0, NULL, 5000);   // hidden networks
    if (ok) return;
    Serial.println("# no known network could be joined; trying again");
  }
}

// A slave that hears no master may be on another channel (network with several access points): move to the strongest access
// point of the same network on the next channel. With a single channel (hotspot, one router) nothing changes.
static void huntChannel() {
  int vis = WiFi.scanNetworks(false, true);
  int now = WiFi.channel(), best = -1, bestStep = 99;
  for (int i = 0; i < vis; i++) {
    if (WiFi.SSID(i) != WIFI_SSID || WiFi.channel(i) == now) continue;
    int step = (WiFi.channel(i) - now + 14) % 14;
    if (step < bestStep || (step == bestStep && WiFi.RSSI(i) > WiFi.RSSI(best))) { best = i; bestStep = step; }
  }
  if (best < 0) { WiFi.scanDelete(); return; }
  int ch = WiFi.channel(best); uint8_t bssid[6]; memcpy(bssid, WiFi.BSSID(best), 6); WiFi.scanDelete();
  Serial.printf("# no master heard on channel %d: trying channel %d\n", now, ch);
  String name = WIFI_SSID, pass = wifiPass;
  if (!tryJoin(0, &name, &pass, ch, bssid, 9000)) joinAny();
  memcpy(s_bssid, WiFi.BSSID(), 6);
}

// ---------------------------------------------------------------- per-chip CSI settings
static void startCsi() {
  wifi_csi_config_t c = {};
#if HE_CHIP
  c.enable = 1;
  c.acquire_csi_legacy = 1;                        // legacy LTF only, comparable with the other chips
#if CONFIG_IDF_TARGET_ESP32C5
  c.acquire_csi_force_lltf = 1;
  c.lltf_bit_mode = 1;                             // 8-bit I/Q like the other chips
#endif
#else
  c.lltf_en = true; c.htltf_en = false; c.stbc_htltf2_en = false;
  c.ltf_merge_en = true; c.channel_filter_en = true; c.manu_scale = false; c.shift = 0;
#endif
  esp_err_t e = esp_wifi_set_csi_config(&c);
  if (e == ESP_OK) e = esp_wifi_set_csi_rx_cb(csiCb, NULL);
  if (e == ESP_OK) e = esp_wifi_set_csi(true);
  if (e != ESP_OK) Serial.printf("# CSI could not be started: %s\n", esp_err_to_name(e));
}

// ---------------------------------------------------------------- traffic when pings are ignored
// A gateway that drops pings still has to answer "who has your address?" (ARP), and each answer is one more frame to measure.
static void arpGateway(void*) {                    // runs in the network task: lwIP calls are only safe there
  if (netif_default) etharp_request(netif_default, netif_ip4_gw(netif_default));
}

// ----------------------------------------------------------------
static void updateLed(uint32_t now, bool flowing) {
  bool on;
  uint32_t t = now % 1000;
  if (!flowing)                       on = (now / 125) % 2 == 0;
  else if (isMaster)                  on = t < 90;
  else if (masterLinked())            on = t < 90 || (t >= 220 && t < 310);
  else                                on = t < 500;
  ledSet(on);
}

void setup() {
  ledInit();
  for (int i = 0; i < 3; i++) { ledSet(true); delay(120); ledSet(false); delay(120); }
  Serial.begin(921600);
#if ARDUINO_USB_CDC_ON_BOOT
  Serial.setTxTimeoutMs(0);                        // native-USB boards on a power adapter: never block on an unread port
#endif
  delay(300);
  s_queue = xQueueCreate(16, sizeof(Frame));
  s_rx = xQueueCreate(24, sizeof(Rx));
  prefs.begin("rfzone", false);
  loadNets();
  for (int i = 0; i < MAX_SLAVES; i++) slaveMac[i] = prefs.getString(("c" + String(i)).c_str(), "");
  WiFi.onEvent([](arduino_event_id_t ev, arduino_event_info_t info) {
    if (ev == ARDUINO_EVENT_WIFI_STA_DISCONNECTED)
      Serial.printf("\n# disconnected, reason=%d\n", info.wifi_sta_disconnected.reason);
  });
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
#if HE_CHIP
#if CONFIG_IDF_TARGET_ESP32C5
  esp_wifi_set_band_mode(WIFI_BAND_MODE_2G_ONLY);  // dual-band chip: stay on 2.4 GHz with the others
#endif
  esp_wifi_set_protocol(WIFI_IF_STA, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G);   // so the router sends frames that carry a legacy LTF
#endif
  uint8_t mac[6]; WiFi.macAddress(mac);
  snprintf(myMac, sizeof myMac, "%02x%02x%02x%02x%02x%02x", mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
  Serial.printf("\n# chip %s, mac %s\n", CHIP_NAME, myMac);
  joinAny();
  memcpy(s_bssid, WiFi.BSSID(), 6);
  Serial.printf("\n# connected '%s' ch %d rssi %d ip %s gw %s\n", WIFI_SSID.c_str(), WiFi.channel(), WiFi.RSSI(),
                WiFi.localIP().toString().c_str(), WiFi.gatewayIP().toString().c_str());
  startRadio();

  startCsi();

  esp_ping_config_t pc = ESP_PING_DEFAULT_CONFIG();
  pc.count = 0; pc.interval_ms = 1000 / PING_HZ; pc.timeout_ms = 1000; pc.data_size = 1;
  pc.target_addr.type = IPADDR_TYPE_V4;
  pc.target_addr.u_addr.ip4.addr = (uint32_t)WiFi.gatewayIP();
  esp_ping_callbacks_t cbs = {};
  cbs.on_ping_success = [](esp_ping_handle_t, void*) { s_pingOk++; };
  esp_ping_handle_t h;
  esp_ping_new_session(&pc, &cbs, &h);
  esp_ping_start(h);
}

void loop() {
  pollSerial();
  uint32_t now = millis();
  if (WiFi.status() == WL_CONNECTED) { pollRadio(); drainFrames(); clusterTick(millis()); }
  static uint32_t lastHunt = 0;
  if (isMaster || masterLinked()) lastHunt = millis();
  else if (WiFi.status() == WL_CONNECTED && millis() - lastHunt >= HUNT_MS) { huntChannel(); lastHunt = millis(); }

  static uint32_t lastSeq = 0, lastChk = 0, lastFlow = millis(), lastUdp = 0, lostSince = 0;
  static bool flowing = false, udpMode = false, lowRate = false;
  now = millis();
  if (now - lastChk >= 1000) {
    lowRate = (s_seq - lastSeq) < 12;
    lastChk = now; flowing = (s_seq != lastSeq); lastSeq = s_seq;
    if (flowing) lastFlow = now;
    if (WiFi.status() != WL_CONNECTED) {           // lost the network (router off / power cut): restart and rejoin
      flowing = false;
      if (!lostSince) lostSince = now;
      else if (now - lostSince > 5000) { Serial.println("# lost the network - restarting to rejoin"); Serial.flush(); delay(100); ESP.restart(); }
    } else lostSince = 0;
    if (now - lastFlow > NO_CSI_RESTART_MS) { Serial.println("# no CSI frames - restarting"); Serial.flush(); delay(100); ESP.restart(); }
  }
  static uint32_t pingMark = 0, pingCnt = 0;
  if (now - pingMark >= 10000) {                   // gateway ignores pings? then generate traffic with UDP instead
    bool ok = s_pingOk != pingCnt; pingCnt = s_pingOk; pingMark = now;
    if (!ok && !udpMode) { udpMode = true; Serial.println("# gateway does not answer pings: sending UDP packets instead"); }
    if (ok) udpMode = false;
  }
  if ((udpMode || lowRate) && WiFi.status() == WL_CONNECTED && now - lastUdp >= 1000 / PING_HZ) {
    lastUdp = now; trafficUdp.beginPacket(WiFi.gatewayIP(), 9); trafficUdp.write((uint8_t)0); trafficUdp.endPacket();
    tcpip_callback(arpGateway, NULL);
  }
  updateLed(now, flowing);
  delay(2);
}
