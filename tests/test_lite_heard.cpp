// Checks for lite/src/Heard.h. Built and run by test_lite.py.
#include "Heard.h"

static int failed = 0;
#define CHECK(what) \
  do { if (!(what)) { printf("line %d: %s\n", __LINE__, #what); failed = 1; } } while (0)

static void add(lite::Heard& h, uint8_t id, const char* name, uint32_t at) {
  uint8_t key[6] = {1, 2, 3, 4, 5, id};
  h.add(key, name, at, -4, 2);
}
static bool is(lite::Heard& h, const char* names) {
  char all[200] = "";
  for (int i = 0; i < h.count(); i++) strcat(all, h[i].name);
  return strcmp(all, names) == 0;
}
static bool aged(uint32_t seconds, const char* want) {
  char out[8];
  lite::age(out, sizeof(out), seconds * 1000);
  return strcmp(out, want) == 0;
}

int main() {
  lite::Heard h;
  CHECK(h.count() == 0);
  add(h, 1, "a", 10);
  add(h, 2, "b", 20);
  CHECK(is(h, "ba") && h[0].at == 20 && h[0].snr == -4 && h[0].hops == 2);
  add(h, 1, "A", 30);  // Heard again, and renamed.
  CHECK(is(h, "Ab") && h[0].at == 30);
  add(h, 3, "c", 40);
  add(h, 4, "d", 50);
  CHECK(is(h, "dcAb"));
  add(h, 5, "e", 60);
  CHECK(h.count() == lite::Heard::kMax && is(h, "edcA"));
  add(h, 1, "A", 70);
  CHECK(is(h, "Aedc"));
  add(h, 6, "a name that is much too long for the space kept for it", 80);
  CHECK(strlen(h[0].name) == sizeof(h[0].name) - 1);

  CHECK(aged(0, "0s") && aged(59, "59s") && aged(60, "1m") && aged(3599, "59m"));
  CHECK(aged(3600, "1h") && aged(86399, "23h") && aged(86400, "1d") && aged(4000000, "46d"));
  return failed;
}
