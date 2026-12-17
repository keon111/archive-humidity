// Нативні тести чистої логіки прошивки (без ESP32 і без Arduino).
// Запуск:  g++ -std=c++17 -Wall -Wextra -o /tmp/test_logic tests_native/test_logic.cpp && /tmp/test_logic
#include <cstdio>
#include <cstdlib>
#include "../firmware/logic.h"

using namespace logic;

static int failed = 0, total = 0;
#define CHECK(cond)                                                      \
  do {                                                                   \
    total++;                                                             \
    if (!(cond)) { failed++; printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } \
  } while (0)
static bool near(float a, float b) { return fabsf(a - b) < 0.01f; }

static Sample S(float rh, float t = 20.0f) { return Sample{rh, t, sampleValid(rh, t)}; }

int main() {
  // --- валідація одного читання ---
  CHECK(sampleValid(50, 20));
  CHECK(!sampleValid(NAN, 20));
  CHECK(!sampleValid(50, NAN));
  CHECK(!sampleValid(100.1f, 20));
  CHECK(!sampleValid(-0.1f, 20));
  CHECK(!sampleValid(50, 80.5f));
  CHECK(sampleValid(0, -40) && sampleValid(100, 80));  // межі включно

  // --- агрегація ---
  { Sample s[3] = {S(60), S(62), S(61)};
    Aggregate a = aggregate(s, 3);
    CHECK(a.n == 3 && near(a.rh, 61) && a.q == Q_OK && !a.disagree); }
  { Sample s[3] = {S(60), S(90), S(61)};  // один викид -> медіана його ігнорує
    Aggregate a = aggregate(s, 3);
    CHECK(a.n == 3 && near(a.rh, 61) && a.disagree && a.q == Q_DEGRADED); }
  { Sample s[3] = {S(60), S(NAN), S(64)};  // один датчик несправний
    Aggregate a = aggregate(s, 3);
    CHECK(a.n == 2 && near(a.rh, 62) && a.q == Q_DEGRADED); }
  { Sample s[3] = {S(NAN), S(150), S(70)};  // NaN і поза межами відкидаються
    Aggregate a = aggregate(s, 3);
    CHECK(a.n == 1 && near(a.rh, 70) && a.q == Q_DEGRADED); }
  { Sample s[3] = {S(NAN), S(NAN), S(NAN)};
    Aggregate a = aggregate(s, 3);
    CHECK(a.n == 0 && a.q == Q_NO_DATA && isnan(a.rh)); }
  CHECK(near(median3(3, 1, 2), 2) && near(median3(1, 2, 3), 2) && near(median3(2, 2, 1), 2));

  // --- час ---
  int64_t t = 0;
  CHECK(parseIsoUtc("1970-01-01T00:00:00Z", &t) && t == 0);
  CHECK(parseIsoUtc("2026-12-15T12:00:00Z", &t) && t == 1797336000LL);
  CHECK(parseIsoUtc("2024-02-29T23:59:59Z", &t) && t == 1709251199LL);  // високосний рік
  CHECK(!parseIsoUtc("2026-12-15 12:00:00Z", &t));
  CHECK(!parseIsoUtc("2026-12-15T12:00:00", &t));
  CHECK(!parseIsoUtc("2026-13-15T12:00:00Z", &t));
  CHECK(!parseIsoUtc(nullptr, &t));

  // --- валідація команди ---
  const char* DEV = "archive-12";
  int64_t now = 1797336000LL;  // 2026-12-15T12:00:00Z
  const char* ISS = "2026-12-15T12:00:00Z";
  const char* EXP = "2026-12-15T12:00:30Z";
  CHECK(validateCommand("cmd-1", DEV, "dehumidify_on", ISS, EXP, now + 5, DEV) == CMD_OK);
  CHECK(validateCommand("cmd-1", DEV, "dehumidify_off", ISS, EXP, now + 30, DEV) == CMD_OK);  // рівно в дедлайн
  CHECK(validateCommand("cmd-1", DEV, "dehumidify_on", ISS, EXP, now + 31, DEV) == CMD_EXPIRED);
  CHECK(validateCommand("cmd 1", DEV, "dehumidify_on", ISS, EXP, now, DEV) == CMD_BAD_ID);
  CHECK(validateCommand("", DEV, "dehumidify_on", ISS, EXP, now, DEV) == CMD_BAD_ID);
  CHECK(validateCommand("cmd-1", "other", "dehumidify_on", ISS, EXP, now, DEV) == CMD_WRONG_DEVICE);
  CHECK(validateCommand("cmd-1", DEV, "reboot", ISS, EXP, now, DEV) == CMD_BAD_ACTION);
  CHECK(validateCommand("cmd-1", DEV, "dehumidify_on", "bad", EXP, now, DEV) == CMD_BAD_TIME);
  CHECK(validateCommand("cmd-1", DEV, "dehumidify_on", EXP, ISS, now, DEV) == CMD_BAD_TIME);
  CHECK(validateCommand("cmd-1", DEV, "dehumidify_on", ISS, "2026-12-15T12:10:00Z", now, DEV) == CMD_TTL_TOO_LONG);
  CHECK(validateCommand("cmd-1", DEV, "dehumidify_on", ISS, EXP, -1, DEV) == CMD_NO_TIME);
  { char longid[60]; memset(longid, 'a', 50); longid[50] = 0;
    CHECK(validateCommand(longid, DEV, "dehumidify_on", ISS, EXP, now, DEV) == CMD_BAD_ID); }

  // --- дедуплікація ---
  DedupRing<3> ring;
  CHECK(ring.find("a") == nullptr);
  ring.push("a", 0, "");
  ring.push("b", 1, "expired");
  CHECK(ring.find("a") && ring.find("a")->status == 0);
  CHECK(ring.find("b") && ring.find("b")->status == 1 && strcmp(ring.find("b")->reason, "expired") == 0);
  ring.push("c", 0, "");
  ring.push("d", 0, "");  // витісняє найстаріший "a"
  CHECK(ring.find("a") == nullptr && ring.find("b") && ring.find("c") && ring.find("d"));

  printf("%d/%d checks passed\n", total - failed, total);
  return failed ? 1 : 0;
}
