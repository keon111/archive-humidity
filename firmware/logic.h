#pragma once
#include <math.h>
#include <stdint.h>
#include <string.h>

namespace logic {

// ---------- 1. Валідація та агрегація показів 3 x DHT22 ----------
constexpr float RH_MIN = 0.0f, RH_MAX = 100.0f;  // діапазон вологості
constexpr float T_MIN = -40.0f, T_MAX = 80.0f;   // діапазон DHT22 за datasheet
constexpr float DISAGREE_RH = 10.0f;             // розбіжність датчиків, %RH

struct Sample {
  float rh;
  float t;
  bool ok;  // true, якщо читання пройшло перевірку
};

inline bool sampleValid(float rh, float t) {
  return !isnan(rh) && !isnan(t) && rh >= RH_MIN && rh <= RH_MAX && t >= T_MIN &&
         t <= T_MAX;
}

enum Quality { Q_OK = 0, Q_DEGRADED = 1, Q_NO_DATA = 2 };

inline const char* qualityName(Quality q) {
  return q == Q_OK ? "ok" : (q == Q_DEGRADED ? "degraded" : "no_data");
}

struct Aggregate {
  int n;          // кількість валідних датчиків
  float rh;       // агрегована вологість (медіана / середнє)
  float t;        // агрегована температура
  Quality q;      // ok: 3 датчики погоджені; degraded: <3 або розбіжність
  bool disagree;  // max-min серед валідних > DISAGREE_RH
};

inline float median3(float a, float b, float c) {
  if (a > b) { float x = a; a = b; b = x; }
  if (b > c) { float x = b; b = c; c = x; }
  if (a > b) { float x = a; a = b; b = x; }
  return b;
}

// Агрегація: 3 валідні -> медіана (стійка до одного викиду),
// 2 -> середнє, 1 -> саме значення (degraded), 0 -> no_data.
inline Aggregate aggregate(const Sample* s, int count) {
  Aggregate a{0, NAN, NAN, Q_NO_DATA, false};
  float rh[3], t[3];
  for (int i = 0; i < count && i < 3; i++) {
    if (s[i].ok) { rh[a.n] = s[i].rh; t[a.n] = s[i].t; a.n++; }
  }
  if (a.n == 0) return a;
  float lo = rh[0], hi = rh[0];
  for (int i = 1; i < a.n; i++) {
    if (rh[i] < lo) lo = rh[i];
    if (rh[i] > hi) hi = rh[i];
  }
  a.disagree = (hi - lo) > DISAGREE_RH;
  if (a.n == 3) { a.rh = median3(rh[0], rh[1], rh[2]); a.t = median3(t[0], t[1], t[2]); }
  else if (a.n == 2) { a.rh = (rh[0] + rh[1]) / 2; a.t = (t[0] + t[1]) / 2; }
  else { a.rh = rh[0]; a.t = t[0]; }
  a.q = (a.n == 3 && !a.disagree) ? Q_OK : Q_DEGRADED;
  return a;
}

// ---------- 2. Час UTC: "YYYY-MM-DDTHH:MM:SSZ" -> epoch ----------
inline int64_t daysFromCivil(int y, unsigned m, unsigned d) {
  y -= m <= 2;
  const int era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = (unsigned)(y - era * 400);
  const unsigned doy = (153 * (m > 2 ? m - 3 : m + 9) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return (int64_t)era * 146097 + (int64_t)doe - 719468;
}

inline bool parseIsoUtc(const char* s, int64_t* out) {
  if (!s || strlen(s) != 20) return false;
  auto dig = [&](int i, int n, int* v) {
    int r = 0;
    for (int k = 0; k < n; k++) {
      char c = s[i + k];
      if (c < '0' || c > '9') return false;
      r = r * 10 + (c - '0');
    }
    *v = r;
    return true;
  };
  int Y, M, D, h, m, sec;
  if (!dig(0, 4, &Y) || !dig(5, 2, &M) || !dig(8, 2, &D) || !dig(11, 2, &h) ||
      !dig(14, 2, &m) || !dig(17, 2, &sec))
    return false;
  if (s[4] != '-' || s[7] != '-' || s[10] != 'T' || s[13] != ':' || s[16] != ':' ||
      s[19] != 'Z')
    return false;
  if (M < 1 || M > 12 || D < 1 || D > 31 || h > 23 || m > 59 || sec > 59) return false;
  *out = daysFromCivil(Y, (unsigned)M, (unsigned)D) * 86400 + h * 3600 + m * 60 + sec;
  return true;
}

// ---------- 3. Валідація команди ----------
constexpr int MAX_CMD_TTL_S = 300;
constexpr int MAX_ID_LEN = 40;

enum CmdCheck {
  CMD_OK = 0, CMD_BAD_ID, CMD_WRONG_DEVICE, CMD_BAD_ACTION, CMD_BAD_TIME,
  CMD_EXPIRED, CMD_TTL_TOO_LONG, CMD_NO_TIME
};

inline const char* cmdCheckName(CmdCheck c) {
  switch (c) {
    case CMD_OK: return "ok";
    case CMD_BAD_ID: return "bad_id";
    case CMD_WRONG_DEVICE: return "wrong_device";
    case CMD_BAD_ACTION: return "bad_action";
    case CMD_BAD_TIME: return "bad_time";
    case CMD_EXPIRED: return "expired";
    case CMD_TTL_TOO_LONG: return "ttl_too_long";
    default: return "no_time";
  }
}

inline bool validId(const char* id) {
  if (!id) return false;
  size_t n = strlen(id);
  if (n < 1 || n > (size_t)MAX_ID_LEN) return false;
  for (size_t i = 0; i < n; i++) {
    char c = id[i];
    bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '-' || c == '_';
    if (!ok) return false;
  }
  return true;
}

// action: 1 = dehumidify_on, 0 = dehumidify_off, -1 = невідома
inline int actionCode(const char* a) {
  if (!a) return -1;
  if (strcmp(a, "dehumidify_on") == 0) return 1;
  if (strcmp(a, "dehumidify_off") == 0) return 0;
  return -1;
}

// nowEpoch < 0 означає "годинник ще не синхронізовано" -> команду не виконуємо.
inline CmdCheck validateCommand(const char* id, const char* dev, const char* action,
                                const char* issuedIso, const char* expiresIso,
                                int64_t nowEpoch, const char* myDevice) {
  if (!validId(id)) return CMD_BAD_ID;
  if (!dev || strcmp(dev, myDevice) != 0) return CMD_WRONG_DEVICE;
  if (actionCode(action) < 0) return CMD_BAD_ACTION;
  int64_t iss, exp;
  if (!parseIsoUtc(issuedIso, &iss) || !parseIsoUtc(expiresIso, &exp) || exp <= iss)
    return CMD_BAD_TIME;
  if (exp - iss > MAX_CMD_TTL_S) return CMD_TTL_TOO_LONG;
  if (nowEpoch < 0) return CMD_NO_TIME;
  if (nowEpoch > exp) return CMD_EXPIRED;
  return CMD_OK;
}

// ---------- 4. Кільцевий буфер оброблених command_id (дедуплікація) ----------
struct DedupEntry {
  char id[MAX_ID_LEN + 1];
  uint8_t status;  // 0 = applied, 1 = rejected
  char reason[16];
};

template <int N>
struct DedupRing {
  DedupEntry e[N];
  int head = 0;   // куди писати наступний запис
  int count = 0;

  const DedupEntry* find(const char* id) const {
    for (int i = 0; i < count; i++)
      if (strcmp(e[i].id, id) == 0) return &e[i];
    return nullptr;
  }
  void push(const char* id, uint8_t status, const char* reason) {
    DedupEntry& d = e[head];
    strncpy(d.id, id, MAX_ID_LEN);
    d.id[MAX_ID_LEN] = 0;
    d.status = status;
    strncpy(d.reason, reason ? reason : "", sizeof(d.reason) - 1);
    d.reason[sizeof(d.reason) - 1] = 0;
    head = (head + 1) % N;
    if (count < N) count++;
  }
};

}  // namespace logic