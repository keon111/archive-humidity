// =====================================================================
// Вузол: ESP32-C3 + 3 x DHT22 (Wi-Fi) -> Adafruit IO (MQTT) -> обробник
//
// Роль вузла (агента):
//   1. раз на SAMPLE_PERIOD_MS читає 3 датчики DHT22, відкидає некоректні покази,
//      агрегує (медіана) і публікує телеметрію (JSON, schema_version=1);
//   2. приймає команду dehumidify_on / dehumidify_off з фіду archive-command,
//      перевіряє її (device_id, action, термін дії), виконує і надсилає ACK;
//   3. повторний command_id не виконує вдруге, а повертає попередній результат;
//   4. виконавець — LED на GPIO10 (імітація осушувача; силове навантаження
//      до плати напряму не підключають). Після перезапуску стан = OFF (безпечний).
// Правило «65 % / 55 %» живе в обробнику (processor/), а не тут.
//
// Джерело даних у Wokwi — модель DHT22, тому source = "simulated".
// На реальній платі змініть SOURCE на "sensor".
// =====================================================================
#include <ArduinoJson.h>
#include <DHT.h>
#include <PubSubClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <time.h>

#include "logic.h"
#include "secrets.h"

// ---------------- конфігурація ----------------
#define USE_TLS 1  // 1: io.adafruit.com:8883 (TLS), 0: порт 1883 (без шифрування)

static const char* DEVICE_ID = "archive-12";
static const char* SOURCE = "simulated";
static const uint32_t SAMPLE_PERIOD_MS = 10000;  // 6 повідомлень/хв (ліміт free-акаунта: 30/хв)
static const uint8_t DHT_PINS[3] = {4, 6, 7};
static const uint8_t PIN_DEHUM = 10;  // LED-виконавець

static const char* FEED_TELEMETRY = "archive-telemetry";    // JSON події
static const char* FEED_HUMIDITY = "archive-humidity";      // число для графіка
static const char* FEED_COMMAND = "archive-command";        // обробник -> вузол
static const char* FEED_ACK = "archive-ack";                // вузол -> обробник
static const char* FEED_DEHUM = "archive-dehumidifier";     // ON/OFF для панелі

// ---------------- стан ----------------
#if USE_TLS
static WiFiClientSecure net;
static const uint16_t MQTT_PORT = 8883;
#else
static WiFiClient net;
static const uint16_t MQTT_PORT = 1883;
#endif
static PubSubClient mqtt(net);

static DHT dht0(DHT_PINS[0], DHT22), dht1(DHT_PINS[1], DHT22), dht2(DHT_PINS[2], DHT22);
static DHT* dhts[3] = {&dht0, &dht1, &dht2};

static char tTelemetry[96], tHumidity[96], tCommand[96], tAck[96], tDehum[96];
static char clientId[48];
static char bootTag[9];
static uint32_t seq = 0;
static bool dehumOn = false;
static bool ntpStarted = false;
static uint32_t nextSampleAt = 0, nextWifiTry = 0, nextMqttTry = 0, mqttBackoff = 2000;
static logic::DedupRing<8> processed;

// ---------------- допоміжні ----------------
static int64_t nowEpoch() {
  time_t t = time(nullptr);
  return t > 1700000000 ? (int64_t)t : -1;  // -1: час ще не синхронізовано
}

static bool isoNow(char* out, size_t n) {
  time_t t = time(nullptr);
  if (t <= 1700000000) return false;
  struct tm tmv;
  gmtime_r(&t, &tmv);
  strftime(out, n, "%Y-%m-%dT%H:%M:%SZ", &tmv);
  return true;
}

static bool pub(const char* topic, const char* payload) {
  return mqtt.connected() && mqtt.publish(topic, payload);
}

// Adafruit IO бачить JSON з ключем "value" і зберігає ЛИШЕ його значення (решту губить).
// Тому наші JSON-повідомлення передаємо рядком усередині конверта {"value":"<наш JSON>"}:
// підписники отримують цей рядок без змін.
static bool pubWrapped(const char* topic, const char* inner) {
  JsonDocument w;
  w["value"] = inner;
  char out[1100];
  size_t n = serializeJson(w, out, sizeof out);
  if (n >= sizeof out - 1) return false;
  return pub(topic, out);
}

static void setActuator(bool on) {
  dehumOn = on;
  digitalWrite(PIN_DEHUM, on ? HIGH : LOW);
  pub(tDehum, on ? "ON" : "OFF");
}

// ---------------- ACK ----------------
static void publishAck(const char* id, const char* status, const char* reason, bool duplicate) {
  JsonDocument d;
  d["schema_version"] = 1;
  d["command_id"] = id;
  d["device_id"] = DEVICE_ID;
  d["status"] = status;  // applied | rejected
  d["reason"] = reason;
  d["duplicate"] = duplicate;
  d["actuator"] = dehumOn ? "on" : "off";
  char ts[24];
  if (isoNow(ts, sizeof ts)) d["ack_at"] = ts;
  char buf[256];
  serializeJson(d, buf, sizeof buf);
  bool ok = pubWrapped(tAck, buf);
  Serial.printf("[ACK] %s -> %s (%s)%s sent=%d\n", id, status, reason,
                duplicate ? " DUPLICATE" : "", ok);
}

// ---------------- команда з хмари ----------------
static void onMessage(char* topic, byte* payload, unsigned int len) {
  (void)topic;
  if (len == 0 || len > 400) {
    Serial.printf("[CMD] dropped: bad size %u\n", len);
    return;
  }
  char buf[401];
  memcpy(buf, payload, len);
  buf[len] = 0;

  JsonDocument doc;
  if (deserializeJson(doc, buf)) {
    Serial.println("[CMD] dropped: invalid JSON");
    return;
  }
  auto str = [&](const char* k) -> const char* {
    return doc[k].is<const char*>() ? doc[k].as<const char*>() : nullptr;
  };
  const char* id = str("command_id");
  if (!logic::validId(id)) {  // без коректного id ACK неможливий
    Serial.println("[CMD] dropped: bad command_id");
    return;
  }

  // повтор: не виконуємо вдруге, повертаємо попередній результат
  if (const logic::DedupEntry* prev = processed.find(id)) {
    publishAck(id, prev->status == 0 ? "applied" : "rejected", prev->reason, true);
    return;
  }

  logic::CmdCheck chk = logic::validateCommand(id, str("device_id"), str("action"),
                                               str("issued_at"), str("expires_at"),
                                               nowEpoch(), DEVICE_ID);
  if (chk != logic::CMD_OK) {
    const char* why = logic::cmdCheckName(chk);
    processed.push(id, 1, why);
    publishAck(id, "rejected", why, false);
    return;
  }

  setActuator(logic::actionCode(str("action")) == 1);
  processed.push(id, 0, "");
  publishAck(id, "applied", "", false);
}

// ---------------- читання DHT22 ----------------
// Власний драйвер із таймаутами в МІКРОСЕКУНДАХ. Бібліотека Adafruit DHT рахує
// таймаут у ітераціях циклу (розрахований на AVR), а на ESP32 digitalRead()
// повільніший, тому при відключеному дроті DATA вона надовго блокує вузол з
// вимкненими перериваннями, і спрацьовує "Interrupt wdt timeout" (перезавантаження).
// Тут найгірший випадок — кілька мс. 0: повернутися до бібліотеки Adafruit.
#define USE_OWN_DHT 1

#if USE_OWN_DHT
// Чекає, поки лінія має рівень `level`; повертає тривалість у мкс, або -1 при таймауті.
static int32_t dhtPulse(uint8_t pin, int level, uint32_t timeoutUs) {
  uint32_t t0 = micros();
  while (digitalRead(pin) == level) {
    if ((uint32_t)(micros() - t0) > timeoutUs) return -1;
  }
  return (int32_t)(micros() - t0);
}

static bool dhtReadRaw(uint8_t pin, float& rh, float& tc) {
  uint8_t d[5] = {0, 0, 0, 0, 0};
  pinMode(pin, OUTPUT);
  digitalWrite(pin, LOW);
  delay(2);  // стартовий імпульс (за документацією ≥ 1 мс)
  bool ok = true;
  noInterrupts();
  pinMode(pin, INPUT_PULLUP);
  // відповідь датчика: ~80 мкс LOW, ~80 мкс HIGH
  if (dhtPulse(pin, HIGH, 200) < 0) ok = false;        // датчик не відповів
  if (ok && dhtPulse(pin, LOW, 150) < 0) ok = false;
  if (ok && dhtPulse(pin, HIGH, 150) < 0) ok = false;
  for (int i = 0; ok && i < 40; i++) {
    int32_t lo = dhtPulse(pin, LOW, 120);   // ~50 мкс
    int32_t hi = dhtPulse(pin, HIGH, 150);  // ~26 мкс = 0, ~70 мкс = 1
    if (lo < 0 || hi < 0) { ok = false; break; }
    d[i / 8] <<= 1;
    if (hi > lo) d[i / 8] |= 1;
  }
  interrupts();
  if (!ok) return false;
  if ((uint8_t)(d[0] + d[1] + d[2] + d[3]) != d[4]) return false;
  rh = ((d[0] << 8) | d[1]) * 0.1f;
  tc = (((d[2] & 0x7F) << 8) | d[3]) * 0.1f;
  if (d[2] & 0x80) tc = -tc;
  return true;
}
#endif

static void readDht(int i, float& h, float& t) {
#if USE_OWN_DHT
  if (!dhtReadRaw(DHT_PINS[i], h, t)) { h = NAN; t = NAN; }
#else
  h = dhts[i]->readHumidity();
  t = dhts[i]->readTemperature();
#endif
}

// ---------------- вимірювання і телеметрія ----------------
static void sampleAndPublish() {
  logic::Sample s[3];
  for (int i = 0; i < 3; i++) {
    float h, t;
    readDht(i, h, t);
    s[i] = logic::Sample{h, t, logic::sampleValid(h, t)};
  }
  logic::Aggregate a = logic::aggregate(s, 3);
  seq++;
  Serial.printf("[SAMPLE] #%lu rh=[%.1f %.1f %.1f] valid=%d agg=%.1f q=%s act=%s\n",
                (unsigned long)seq, s[0].rh, s[1].rh, s[2].rh, a.n, a.rh,
                logic::qualityName(a.q), dehumOn ? "on" : "off");

  char ts[24];
  if (!isoNow(ts, sizeof ts)) {
    Serial.println("[SAMPLE] час UTC ще не синхронізовано (NTP) — пропуск публікації");
    return;
  }
  if (!mqtt.connected()) {
    Serial.println("[SAMPLE] немає MQTT — подію не відправлено");
    return;
  }

  char eid[48];
  snprintf(eid, sizeof eid, "%s-%s-%06lu", DEVICE_ID, bootTag, (unsigned long)seq);

  JsonDocument d;
  d["schema_version"] = 1;
  d["event_id"] = eid;
  d["device_id"] = DEVICE_ID;
  d["observed_at"] = ts;
  d["metric"] = "humidity";
  d["unit"] = "%";
  d["source"] = SOURCE;
  d["quality"] = logic::qualityName(a.q);
  d["n_valid"] = a.n;
  d["actuator"] = dehumOn ? "on" : "off";
  d["seq"] = seq;
  d["uptime_s"] = millis() / 1000;
  if (a.n > 0) {
    d["value"] = roundf(a.rh * 10) / 10;
    d["temperature"] = roundf(a.t * 10) / 10;
  }
  JsonArray arr = d["sensors"].to<JsonArray>();
  for (int i = 0; i < 3; i++) {
    JsonObject o = arr.add<JsonObject>();
    o["id"] = i + 1;
    o["ok"] = s[i].ok;
    if (s[i].ok) { o["rh"] = roundf(s[i].rh * 10) / 10; o["t"] = roundf(s[i].t * 10) / 10; }
  }
  char buf[700];
  size_t n = serializeJson(d, buf, sizeof buf);
  if (n >= sizeof buf - 1) {
    Serial.println("[SAMPLE] payload завеликий — не відправлено");
    return;
  }
  bool ok = pubWrapped(tTelemetry, buf);
  if (a.n > 0) {
    char v[16];
    snprintf(v, sizeof v, "%.1f", a.rh);
    ok = pub(tHumidity, v) && ok;
  }
  Serial.printf("[PUB] %s sent=%d\n", eid, ok);
}

// ---------------- мережа ----------------
static void ensureWifi(uint32_t now) {
  if (WiFi.status() == WL_CONNECTED) {
    if (!ntpStarted) {
      configTime(0, 0, "pool.ntp.org", "time.google.com");  // UTC
      ntpStarted = true;
      Serial.printf("[WIFI] connected, IP %s\n", WiFi.localIP().toString().c_str());
    }
    return;
  }
  if ((int32_t)(now - nextWifiTry) < 0) return;
  nextWifiTry = now + 8000;
  Serial.println("[WIFI] connecting...");
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, WIFI_PASS, WIFI_CHANNEL);
}

static void ensureMqtt(uint32_t now) {
  if (mqtt.connected() || WiFi.status() != WL_CONNECTED) return;
  if ((int32_t)(now - nextMqttTry) < 0) return;
  Serial.println("[MQTT] connecting...");
  if (mqtt.connect(clientId, AIO_USERNAME, AIO_KEY)) {
    mqttBackoff = 2000;
    mqtt.subscribe(tCommand, 1);
    Serial.println("[MQTT] connected, subscribed to command feed");
    pub(tDehum, dehumOn ? "ON" : "OFF");  // синхронізуємо панель після (пере)підключення
  } else {
    Serial.printf("[MQTT] failed rc=%d, retry in %lu ms\n", mqtt.state(), (unsigned long)mqttBackoff);
    nextMqttTry = now + mqttBackoff;
    if (mqttBackoff < 60000) mqttBackoff *= 2;  // експоненційна пауза до 60 с
  }
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_DEHUM, OUTPUT);
  digitalWrite(PIN_DEHUM, LOW);  // безпечний стан після (пере)запуску
#if !USE_OWN_DHT
  for (int i = 0; i < 3; i++) dhts[i]->begin();
#endif
  for (int i = 0; i < 3; i++) pinMode(DHT_PINS[i], INPUT_PULLUP);

  snprintf(bootTag, sizeof bootTag, "%08lx", (unsigned long)esp_random());
  snprintf(clientId, sizeof clientId, "%s-%s", DEVICE_ID, bootTag);
  snprintf(tTelemetry, sizeof tTelemetry, "%s/feeds/%s", AIO_USERNAME, FEED_TELEMETRY);
  snprintf(tHumidity, sizeof tHumidity, "%s/feeds/%s", AIO_USERNAME, FEED_HUMIDITY);
  snprintf(tCommand, sizeof tCommand, "%s/feeds/%s", AIO_USERNAME, FEED_COMMAND);
  snprintf(tAck, sizeof tAck, "%s/feeds/%s", AIO_USERNAME, FEED_ACK);
  snprintf(tDehum, sizeof tDehum, "%s/feeds/%s", AIO_USERNAME, FEED_DEHUM);

#if USE_TLS
  net.setInsecure();  // ОБМЕЖЕННЯ: шифрування є, але сертифікат сервера не перевіряється.
                      // Для реальної експлуатації додайте кореневий CA: net.setCACert(...)
#endif
  mqtt.setServer("io.adafruit.com", MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(1024);
  mqtt.setKeepAlive(60);  // у повільному Wokwi (~0.35x) 30 с симуляції > 45 с реального часу -> розрив
  mqtt.setSocketTimeout(5);

  WiFi.mode(WIFI_STA);
  nextSampleAt = millis() + 2500;  // DHT22 потребує ~2 с після живлення
  Serial.printf("\n[BOOT] device=%s boot=%s source=%s actuator=OFF\n", DEVICE_ID, bootTag, SOURCE);
}

void loop() {
  uint32_t now = millis();
  ensureWifi(now);
  ensureMqtt(now);
  mqtt.loop();
  if ((int32_t)(now - nextSampleAt) >= 0) {
    nextSampleAt = now + SAMPLE_PERIOD_MS;
    sampleAndPublish();
  }
}
