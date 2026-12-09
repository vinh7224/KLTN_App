#include <Arduino.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <PZEM004Tv30.h>
#include <Preferences.h>

const char* WIFI_SSID = "...";
const char* WIFI_PASS = "...";
const char* MQTT_HOST = "192.168.1.10";
const char* DEV_ID    = "esp32-01";
const int RELAY_PIN = 26, FEEDBACK_PIN = 27;

// Trễ ổn định cơ khí cho tiếp điểm phụ rơ-le (>= 100ms)
const unsigned long CONTACT_SETTLE_MS = 120;

PZEM004Tv30 pzem(Serial2, 16, 17);
WiFiClient net;
PubSubClient mqtt(net);
Preferences prefs;

uint32_t seq = 0, bootId;
unsigned long lastRead = 0;
unsigned long lastReconnectAttempt = 0;
char tTele[64], tStatus[64], tCmd[64], tState[64], tCfg1[64], tCfg2[64];

// Ngưỡng bảo vệ tại biên (lưu trong NVS)
float cfgVMin = 200.0f;
float cfgVMax = 245.0f;
float cfgIMax = 10.0f;
float cfgPMax = 2000.0f;

void loadConfigFromNVS() {
  prefs.begin("energy_cfg", true);
  cfgVMin = prefs.getFloat("v_min", 200.0f);
  cfgVMax = prefs.getFloat("v_max", 245.0f);
  cfgIMax = prefs.getFloat("i_max", 10.0f);
  cfgPMax = prefs.getFloat("p_max", 2000.0f);
  prefs.end();
  Serial.printf("[NVS] Loaded thresholds: V=[%.1f, %.1f], I_max=%.2fA, P_max=%.1fW\n",
                cfgVMin, cfgVMax, cfgIMax, cfgPMax);
}

void saveConfigToNVS(float vMin, float vMax, float iMax, float pMax) {
  cfgVMin = vMin;
  cfgVMax = vMax;
  cfgIMax = iMax;
  cfgPMax = pMax;
  prefs.begin("energy_cfg", false);
  prefs.putFloat("v_min", cfgVMin);
  prefs.putFloat("v_max", cfgVMax);
  prefs.putFloat("i_max", cfgIMax);
  prefs.putFloat("p_max", cfgPMax);
  prefs.end();
  Serial.printf("[NVS] Saved thresholds: V=[%.1f, %.1f], I_max=%.2fA, P_max=%.1fW\n",
                cfgVMin, cfgVMax, cfgIMax, cfgPMax);
}

void onMsg(char* topic, byte* data, unsigned int len) {
  JsonDocument d;
  if (deserializeJson(d, data, len)) return;

  String topicStr(topic);

  // 1. Xử lý bản tin cấu hình ngưỡng bảo vệ biên
  if (topicStr == tCfg1 || topicStr == tCfg2) {
    float vMin = d["v_min"] | cfgVMin;
    float vMax = d["v_max"] | cfgVMax;
    float iMax = d["i_max"] | cfgIMax;
    float pMax = d["p_max"] | cfgPMax;
    if (vMin < vMax && iMax > 0 && pMax > 0) {
      saveConfigToNVS(vMin, vMax, iMax, pMax);
    }
    return;
  }

  // 2. Xử lý lệnh điều khiển rơ-le & xác nhận tiếp điểm độc lập sau >= 100ms
  if (topicStr == tCmd) {
    bool on = d["on"];
    digitalWrite(RELAY_PIN, on ? HIGH : LOW);

    // Chờ trễ ổn định tiếp điểm cơ khí (>= 100ms) trước khi đọc phản hồi
    delay(CONTACT_SETTLE_MS);
    bool feedback = (digitalRead(FEEDBACK_PIN) == LOW);

    JsonDocument r;
    r["cmd_id"] = d["cmd_id"];
    r["cmd_on"] = on;
    r["ts"] = (uint32_t)time(nullptr);
    r["feedback"] = feedback;
    char buf[160];
    serializeJson(r, buf);
    mqtt.publish(tState, buf, true);
  }
}

bool tryConnectMqtt() {
  if (mqtt.connect(DEV_ID, "esp32", "matkhau_esp32", tStatus, 1, true, "offline")) {
    mqtt.publish(tStatus, "online", true);
    mqtt.subscribe(tCmd, 1);
    mqtt.subscribe(tCfg1, 1);
    mqtt.subscribe(tCfg2, 1);
    return true;
  }
  return false;
}

void setup() {
  Serial.begin(115200);
  pinMode(RELAY_PIN, OUTPUT);
  pinMode(FEEDBACK_PIN, INPUT_PULLUP);
  loadConfigFromNVS();

  snprintf(tTele, sizeof(tTele), "energy/%s/telemetry", DEV_ID);
  snprintf(tStatus, sizeof(tStatus), "energy/%s/status", DEV_ID);
  snprintf(tCmd, sizeof(tCmd), "energy/%s/cmd/relay", DEV_ID);
  snprintf(tState, sizeof(tState), "energy/%s/relay/state", DEV_ID);
  snprintf(tCfg1, sizeof(tCfg1), "energy/%s/cmd/config", DEV_ID);
  snprintf(tCfg2, sizeof(tCfg2), "kltn/energy/%s/cmd/config", DEV_ID);

  WiFi.begin(WIFI_SSID, WIFI_PASS);
  unsigned long wifiStart = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - wifiStart < 10000) {
    delay(250);
  }

  configTime(0, 0, "pool.ntp.org");
  bootId = esp_random();
  mqtt.setServer(MQTT_HOST, 1883);
  mqtt.setCallback(onMsg);
  mqtt.setBufferSize(512);
}

void loop() {
  // Kết nối lại Wi-Fi / MQTT không chặn (non-blocking) để bảo vệ biên luôn hoạt động
  if (WiFi.status() == WL_CONNECTED) {
    if (!mqtt.connected()) {
      unsigned long nowMs = millis();
      if (nowMs - lastReconnectAttempt >= 5000) {
        lastReconnectAttempt = nowMs;
        tryConnectMqtt();
      }
    } else {
      mqtt.loop();
    }
  } else {
    unsigned long nowMs = millis();
    if (nowMs - lastReconnectAttempt >= 5000) {
      lastReconnectAttempt = nowMs;
      WiFi.reconnect();
    }
  }

  // Đọc cảm biến PZEM-004T và thực thi bảo vệ tại biên mỗi 1000ms
  if (millis() - lastRead >= 1000) {
    lastRead += 1000;
    float v = pzem.voltage(), i = pzem.current(), p = pzem.power();
    float e = pzem.energy(), f = pzem.frequency(), pf = pzem.pf();

    bool valid = !isnan(v) && !isnan(i) && !isnan(p) && v >= 0.0f && v <= 300.0f;

    // Bảo vệ ngưỡng tại biên (hoạt động độc lập kể cả khi mất Wi-Fi / MQTT)
    if (valid) {
      if (v < cfgVMin || v > cfgVMax || i > cfgIMax || p > cfgPMax) {
        if (digitalRead(RELAY_PIN) == HIGH) {
          digitalWrite(RELAY_PIN, LOW);
          Serial.printf("[EDGE PROTECT] Trip! V=%.1f, I=%.2f, P=%.1f\n", v, i, p);
        }
      }
    }

    if (mqtt.connected()) {
      JsonDocument d;
      d["id"] = DEV_ID;
      d["boot"] = bootId;
      d["seq"] = seq++;
      d["ts"] = (uint32_t)time(nullptr);
      d["relay_state"] = (digitalRead(FEEDBACK_PIN) == LOW) ? 1 : 0;
      if (!valid) {
        d["err"] = 1;
      } else {
        d["v"] = v;
        d["i"] = i;
        d["p"] = p;
        d["e"] = e;
        d["f"] = f;
        d["pf"] = pf;
      }
      char buf[280];
      serializeJson(d, buf);
      mqtt.publish(tTele, buf);
    }
  }
}
