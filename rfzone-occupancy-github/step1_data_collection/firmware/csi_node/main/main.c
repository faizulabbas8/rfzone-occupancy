/*
 * RF-Zone CSI node
 * ----------------
 * Connects to a fixed 2.4 GHz access point, pings it at RZ_PING_HZ, captures the CSI
 * of every reply that comes from the AP, and forwards it to the gateway as UDP
 * datagrams (format documented in rfzone/protocol.py).
 *
 * Based on Espressif's esp-csi "csi_recv_router" example.
 * Tested target family: ESP32, ESP32-S3, ESP32-C3 (ESP-IDF v5.x).
 * ESP32-C5/C6 use a different wifi_csi_config_t and are not supported here.
 */
#include <string.h>
#include <stdint.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "freertos/event_groups.h"
#include "esp_log.h"
#include "esp_event.h"
#include "esp_wifi.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "nvs_flash.h"
#include "lwip/sockets.h"
#include "lwip/inet.h"
#include "ping/ping_sock.h"

#if !(CONFIG_IDF_TARGET_ESP32 || CONFIG_IDF_TARGET_ESP32S3 || CONFIG_IDF_TARGET_ESP32C3 || CONFIG_IDF_TARGET_ESP32S2)
#error "Unsupported target: adapt wifi_csi_config_t for this chip (see esp-csi examples)."
#endif

static const char *TAG = "rfzone";

#define CSI_BYTES 128               /* 64 subcarriers x (imag, real) from the L-LTF */
#define QUEUE_LEN 64

typedef struct __attribute__((packed)) {
    char     magic[2];              /* 'R','Z' */
    uint8_t  ver;                   /* 1 */
    uint8_t  node_id;
    uint32_t seq;
    uint64_t ts_us;
    int8_t   rssi;
    int8_t   noise;
    uint8_t  channel;
    uint8_t  flags;                 /* bits0-1: sig_mode (0 legacy, 1 HT, 3 VHT), bit2: 40 MHz */
    uint16_t len;
} rz_hdr_t;                         /* 22 bytes */

typedef struct {
    rz_hdr_t hdr;
    uint8_t  csi[CSI_BYTES];
} rz_pkt_t;

static QueueHandle_t s_queue;
static EventGroupHandle_t s_wifi_events;
static const int GOT_IP_BIT = BIT0;
static uint8_t s_ap_bssid[6];
static volatile uint32_t s_seq, s_dropped, s_sent, s_cb_count;

/* Runs in the Wi-Fi task: must be quick and must not block. */
static void csi_rx_cb(void *ctx, wifi_csi_info_t *info)
{
    if (!info || !info->buf || info->len < CSI_BYTES) return;
    s_cb_count++;
    /* Keep only frames sent by our AP (echo replies); ignore other stations' traffic. */
    if (memcmp(info->mac, s_ap_bssid, 6) != 0) return;

    rz_pkt_t p;
    p.hdr.magic[0] = 'R'; p.hdr.magic[1] = 'Z';
    p.hdr.ver = 1;
    p.hdr.node_id = CONFIG_RZ_NODE_ID;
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

static void sender_task(void *arg)
{
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    struct sockaddr_in dst = { .sin_family = AF_INET, .sin_port = htons(CONFIG_RZ_GATEWAY_PORT) };
    inet_pton(AF_INET, CONFIG_RZ_GATEWAY_HOST, &dst.sin_addr);
    rz_pkt_t p = { 0 };
    int64_t last_log = 0;
    for (;;) {
        if (xQueueReceive(s_queue, &p, pdMS_TO_TICKS(1000)) == pdTRUE) {
            if (sendto(sock, &p, sizeof(p.hdr) + p.hdr.len, 0, (struct sockaddr *)&dst, sizeof(dst)) >= 0) s_sent++;
        }
        int64_t now = esp_timer_get_time();
        if (now - last_log > 5000000) {
            last_log = now;
            ESP_LOGI(TAG, "sent=%u dropped=%u cb=%u rssi=%d", (unsigned)s_sent, (unsigned)s_dropped,
                     (unsigned)s_cb_count, p.hdr.rssi);
        }
    }
}

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_wifi_events, GOT_IP_BIT);
        ESP_LOGW(TAG, "disconnected, retrying");
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        xEventGroupSetBits(s_wifi_events, GOT_IP_BIT);
    }
}

static void wifi_start(void)
{
    s_wifi_events = xEventGroupCreate();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_event_handler, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));

    wifi_config_t wc = { 0 };
    strlcpy((char *)wc.sta.ssid, CONFIG_RZ_WIFI_SSID, sizeof(wc.sta.ssid));
    strlcpy((char *)wc.sta.password, CONFIG_RZ_WIFI_PASSWORD, sizeof(wc.sta.password));
    wc.sta.threshold.authmode = strlen(CONFIG_RZ_WIFI_PASSWORD) ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wc));
    ESP_ERROR_CHECK(esp_wifi_set_protocol(WIFI_IF_STA, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G | WIFI_PROTOCOL_11N));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));          /* power save would make the sample rate irregular */
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20));
    xEventGroupWaitBits(s_wifi_events, GOT_IP_BIT, pdFALSE, pdTRUE, portMAX_DELAY);

    wifi_ap_record_t ap;
    ESP_ERROR_CHECK(esp_wifi_sta_get_ap_info(&ap));
    memcpy(s_ap_bssid, ap.bssid, 6);
    ESP_LOGI(TAG, "connected to %s ch%d rssi %d bssid %02x:%02x:%02x:%02x:%02x:%02x", ap.ssid, ap.primary, ap.rssi,
             ap.bssid[0], ap.bssid[1], ap.bssid[2], ap.bssid[3], ap.bssid[4], ap.bssid[5]);
}

static void csi_start(void)
{
    wifi_csi_config_t csi_cfg = {
        .lltf_en = true,            /* legacy LTF: present in every frame type -> stable 52 subcarriers */
        .htltf_en = false,
        .stbc_htltf2_en = false,
        .ltf_merge_en = true,
        .channel_filter_en = true,  /* smoothing across adjacent subcarriers; set false for raw CSI */
        .manu_scale = true,
        .shift = true,
    };
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&csi_cfg));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_rx_cb, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));
}

static void ping_ap_start(void)
{
    esp_netif_ip_info_t ip;
    ESP_ERROR_CHECK(esp_netif_get_ip_info(esp_netif_get_handle_from_ifkey("WIFI_STA_DEF"), &ip));
    esp_ping_config_t pc = ESP_PING_DEFAULT_CONFIG();
    pc.count = 0;                                    /* ping forever */
    pc.interval_ms = 1000 / CONFIG_RZ_PING_HZ;
    pc.timeout_ms = 1000;
    pc.data_size = 1;
    pc.task_stack_size = 3072;
    pc.target_addr.type = ESP_IPADDR_TYPE_V4;
    pc.target_addr.u_addr.ip4.addr = ip.gw.addr;     /* the AP / router */
    esp_ping_callbacks_t cbs = { 0 };
    esp_ping_handle_t h;
    ESP_ERROR_CHECK(esp_ping_new_session(&pc, &cbs, &h));
    ESP_ERROR_CHECK(esp_ping_start(h));
}

void app_main(void)
{
    esp_err_t r = nvs_flash_init();
    if (r == ESP_ERR_NVS_NO_FREE_PAGES || r == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    }
    s_queue = xQueueCreate(QUEUE_LEN, sizeof(rz_pkt_t));
    wifi_start();
    csi_start();
    xTaskCreate(sender_task, "rz_send", 4096, NULL, 5, NULL);
    ping_ap_start();
    ESP_LOGI(TAG, "node %d streaming CSI at %d Hz to %s:%d", CONFIG_RZ_NODE_ID, CONFIG_RZ_PING_HZ,
             CONFIG_RZ_GATEWAY_HOST, CONFIG_RZ_GATEWAY_PORT);
}
