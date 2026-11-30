/*
 * RF-Zone serial CSI node: prints RSSI + CSI amplitudes as CSV lines over USB serial (921600 baud).
 * No MQTT/gateway needed. Board: "ESP32 Dev Module", esp32 core 2.0.x or 3.x.
 *
 * Line format (one per frame received from the AP):
 *   D,<seq>,<ms>,<rssi>,<noise>,<channel>,<amp0>,...,<amp51>
 * amp_k = sqrt(I^2+Q^2) of the 52 usable legacy-LTF subcarriers.  Status/debug lines start with '#'.
 *
 * Works on ANY 2.4 GHz network (home router, office / campus Wi-Fi without login page, phone hotspot):
 *  - Up to 5 networks are remembered in flash. At power-on the board scans and joins a remembered network that is in range
 *    (the newest one first), so moving between places needs no set-up. Networks are added from the dashboard:
 *    the host sends  WIFI<TAB>ssid<TAB>password  (stored, board restarts);  WIFICLEAR  forgets all;  SCAN  lists networks in range.
 *  - CSI is taken from the frames the access point sends us. To make that traffic steady the board pings the gateway at 20 Hz;
 *    if the gateway does not answer pings (some networks block them) it sends small UDP packets instead.
 * Not possible: 5 GHz-only networks, WPA2-Enterprise logins, captive-portal (login page) networks.
 *
 * Status LED (on-board LED, GPIO 2 on most ESP32 dev boards):
 *   3 quick flashes ........ board just started (the host opens the port / resets it when capture starts)
 *   fast blinking (4 Hz) ... joining Wi-Fi, or connected but no CSI frames arriving
 *   one short flash / second  streaming: frames are flowing
 */
#include <WiFi.h>
#include <WiFiUdp.h>
#include <Preferences.h>
#include <math.h>
#include "esp_wifi.h"
#include "ping/ping_sock.h"

const char* DEFAULT_SSID = "YOUR-WIFI";      // built in: always tried as the last choice, even if the remembered list is full or cleared
const char* DEFAULT_PASS = "";              // YOUR-WIFI is an open network (no password). Put its password here if that ever changes.
const int   MAXN = 5;                       // remembered networks
String nS[MAXN], nP[MAXN]; int nN = 0;      // newest first
String WIFI_SSID;                           // network currently used
Preferences prefs;
const int   PING_HZ = 20;
const int   NODE_ID = 1;                    // only used with USE_STATIC_IP
#define USE_STATIC_IP 0     // 1 = fixed IP 10.42.0.(50+NODE_ID) for the PC hotspot; 0 = DHCP (phone/router)

#ifdef LED_BUILTIN
const int LED_PIN = LED_BUILTIN;
#else
const int LED_PIN = 2;
#endif
static uint8_t s_bssid[6];
static volatile uint32_t s_seq = 0, s_pingOk = 0;
WiFiUDP udp;

void loadNets() {
  nN = prefs.getInt("n", 0);
  if (nN == 0 && prefs.isKey("ssid")) { nS[0] = prefs.getString("ssid"); nP[0] = prefs.getString("pass", ""); nN = 1; }   // older firmware
  for (int i = 0; i < nN && i < MAXN; i++) { nS[i] = prefs.getString(("s" + String(i)).c_str(), nS[i]); nP[i] = prefs.getString(("p" + String(i)).c_str(), nP[i]); }
  if (nN == 0) { nS[0] = DEFAULT_SSID; nP[0] = DEFAULT_PASS; nN = 1; }
}
void saveNets() {
  prefs.putInt("n", nN);
  for (int i = 0; i < nN; i++) { prefs.putString(("s" + String(i)).c_str(), nS[i]); prefs.putString(("p" + String(i)).c_str(), nP[i]); }
}
void addNet(const String& ssid, const String& pass) {     // put in front, drop an older entry of the same name
  int j = -1; for (int i = 0; i < nN; i++) if (nS[i] == ssid) j = i;
  if (j < 0) { j = min(nN, MAXN - 1); if (nN < MAXN) nN++; }
  for (int i = j; i > 0; i--) { nS[i] = nS[i - 1]; nP[i] = nP[i - 1]; }
  nS[0] = ssid; nP[0] = pass; saveNets();
}

static void pollSerial() {                                 // host commands, one per line
  static String buf;
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\n' || ch == '\r') {
      if (buf == "SCAN") {                                 // list the networks this board can hear (dashboard's network picker)
        bool joined = WiFi.status() == WL_CONNECTED;
        if (!joined) { WiFi.disconnect(); delay(300); }      // a pending connection attempt blocks scanning: pause it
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
      }
      buf = "";
    } else if (buf.length() < 140) buf += ch;
  }
}

static void csiCb(void*, wifi_csi_info_t* info) {
  if (!info || !info->buf || info->len < 128) return;
  if (memcmp(info->mac, s_bssid, 6) != 0) return;        // only frames from our AP
  const int8_t* d = (const int8_t*)info->buf;             // [imag, real] pairs
  char line[600]; int n = snprintf(line, sizeof line, "D,%u,%u,%d,%d,%d", (unsigned)s_seq++,
      (unsigned)millis(), info->rx_ctrl.rssi, info->rx_ctrl.noise_floor, info->rx_ctrl.channel);
  int cnt = 0;
  for (int i = 2; i < 128 && cnt < 52; i += 2) {
    if (i < 12 || i > 116) continue;                      // crude guard-band trim (~52 kept)
    float a = sqrtf((float)d[i] * d[i] + (float)d[i + 1] * d[i + 1]);
    n += snprintf(line + n, sizeof line - n, ",%.1f", a); cnt++;
  }
  while (cnt++ < 52) n += snprintf(line + n, sizeof line - n, ",0");
  Serial.println(line);
}

static void blink(int ms) { digitalWrite(LED_PIN, HIGH); delay(ms); digitalWrite(LED_PIN, LOW); delay(ms); }

// Try the remembered networks (newest first, those in range first) until one connects. Never gives up.
struct Ap { int net; int ch; int rssi; uint8_t bssid[6]; };

static bool tryJoin(int j, const String* cS, const String* cP, int ch, const uint8_t* bssid, uint32_t ms) {
  WIFI_SSID = cS[j];
  WiFi.disconnect(); delay(100);
  if (bssid) WiFi.begin(cS[j].c_str(), cP[j].length() ? cP[j].c_str() : NULL, ch, bssid);   // this exact access point
  else       WiFi.begin(cS[j].c_str(), cP[j].length() ? cP[j].c_str() : NULL);
  if (bssid) Serial.printf("# connecting to '%s' ch%d %02x:%02x:%02x:%02x:%02x:%02x ", WIFI_SSID.c_str(), ch, bssid[0], bssid[1], bssid[2], bssid[3], bssid[4], bssid[5]);
  else       Serial.printf("# connecting to '%s' ", WIFI_SSID.c_str());
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < ms) { blink(125); Serial.print('.'); pollSerial(); }
  if (WiFi.status() == WL_CONNECTED) return true;
  Serial.printf("\n# status=%d, cannot join '%s'\n", WiFi.status(), WIFI_SSID.c_str());
  return false;
}

// Try the remembered networks (newest first, those in range first) until one connects. Networks with several access points
// (campus / office Wi-Fi) are tried access point by access point, strongest first. Never gives up.
static void joinAny() {
  String cS[MAXN + 1], cP[MAXN + 1]; int cN = 0;           // candidates: remembered networks, then the built-in one
  bool hasDef = false;
  for (int j = 0; j < nN; j++) { cS[cN] = nS[j]; cP[cN++] = nP[j]; if (nS[j] == DEFAULT_SSID) hasDef = true; }
  if (!hasDef) { cS[cN] = DEFAULT_SSID; cP[cN++] = DEFAULT_PASS; }
  for (;;) {
    Ap aps[24]; int na = 0; bool seen[MAXN + 1] = {false};
    int vis = WiFi.scanNetworks(false, true);
    for (int i = 0; i < vis && na < 24; i++) for (int j = 0; j < cN; j++) if (WiFi.SSID(i) == cS[j]) {
      seen[j] = true; aps[na].net = j; aps[na].ch = WiFi.channel(i); aps[na].rssi = WiFi.RSSI(i); memcpy(aps[na].bssid, WiFi.BSSID(i), 6); na++;
    }
    String inRange; for (int i = 0; i < min(vis, 12); i++) inRange += " '" + WiFi.SSID(i) + "'";
    WiFi.scanDelete();
    bool ok = false;
    for (int j = 0; j < cN && !ok; j++) {                             // remembered order: newest first
      if (!seen[j]) continue;
      for (int r = 0; r < 3 && !ok; r++) {                            // up to 3 strongest access points of this network
        int best = -1; for (int i = 0; i < na; i++) if (aps[i].net == j && aps[i].rssi > -127 && (best < 0 || aps[i].rssi > aps[best].rssi)) best = i;
        if (best < 0) break;
        ok = tryJoin(j, cS, cP, aps[best].ch, aps[best].bssid, 9000); aps[best].rssi = -128;
      }
      if (!ok) ok = tryJoin(j, cS, cP, 0, NULL, 9000);                // let the chip choose
    }
    for (int j = 0; j < cN && !ok; j++) if (!seen[j]) ok = tryJoin(j, cS, cP, 0, NULL, 5000);   // hidden networks
    if (ok) return;
    Serial.println("# no remembered network could be joined; trying again. In range:" + inRange);
  }
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  for (int i = 0; i < 3; i++) { digitalWrite(LED_PIN, HIGH); delay(120); digitalWrite(LED_PIN, LOW); delay(120); }   // "started"
  Serial.begin(921600);
  delay(300);
  prefs.begin("rfzone", false);
  loadNets();
  WiFi.onEvent([](arduino_event_id_t ev, arduino_event_info_t info) {
    if (ev == ARDUINO_EVENT_WIFI_STA_DISCONNECTED)
      Serial.printf("\n# disconnected, reason=%d\n", info.wifi_sta_disconnected.reason);
  });
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
#if USE_STATIC_IP
  WiFi.config(IPAddress(10,42,0,50+NODE_ID), IPAddress(10,42,0,1), IPAddress(255,255,255,0), IPAddress(10,42,0,1));
#endif
  joinAny();
  memcpy(s_bssid, WiFi.BSSID(), 6);
  Serial.printf("\n# connected '%s' ch %d rssi %d gw %s\n", WIFI_SSID.c_str(), WiFi.channel(), WiFi.RSSI(),
                WiFi.gatewayIP().toString().c_str());

  wifi_csi_config_t c = {};
  c.lltf_en = true; c.htltf_en = false; c.stbc_htltf2_en = false;
  c.ltf_merge_en = true; c.channel_filter_en = true; c.manu_scale = false; c.shift = 0;
  esp_wifi_set_csi_config(&c);
  esp_wifi_set_csi_rx_cb(csiCb, NULL);
  esp_wifi_set_csi(true);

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

void loop() {                                              // status LED + traffic fallback
  pollSerial();
  static uint32_t lastSeq = 0, lastChk = 0, flashUntil = 0, lastPing = 0, lastUdp = 0, nextRecon = 0;
  static bool flowing = false, udpMode = false, lowRate = false;
  uint32_t now = millis();
  if (now - lastChk >= 1000) {
    lowRate = (s_seq - lastSeq) < 12;                      // fewer than 12 frames in the last second: add traffic so the access point answers more
    lastChk = now; flowing = (s_seq != lastSeq); lastSeq = s_seq; if (flowing) flashUntil = now + 90;
    if (WiFi.status() != WL_CONNECTED) {                   // lost the network (hotspot switched off ...): join again
      if (now > nextRecon) { nextRecon = now + 20000; Serial.println("# lost the network - restarting to rejoin"); Serial.flush(); delay(100); ESP.restart(); }
    }
  }
  static uint32_t pingMark = 0, pingCnt = 0;
  if (now - pingMark >= 10000) {                           // gateway ignores pings? then generate traffic with UDP instead
    bool ok = s_pingOk != pingCnt; pingCnt = s_pingOk; pingMark = now;
    if (!ok && !udpMode) { udpMode = true; Serial.println("# gateway does not answer pings: sending UDP packets instead"); }
    if (ok && udpMode) udpMode = false;
  }
  if ((udpMode || lowRate) && now - lastUdp >= 1000 / PING_HZ) { lastUdp = now; udp.beginPacket(WiFi.gatewayIP(), 9); udp.write((uint8_t)0); udp.endPacket(); }
  bool on = flowing ? (now < flashUntil) : ((now / 125) % 2 == 0);   // streaming: 1 short flash / s; otherwise 4 Hz blink
  digitalWrite(LED_PIN, on);
  delay(10);
}
