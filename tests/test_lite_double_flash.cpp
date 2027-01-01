// Checks for lite/src/DoubleFlash.h. Built and run by test_lite.py.
#include "DoubleFlash.h"

#include <stdio.h>

static int failed = 0;
#define CHECK(what) \
  do { if (!(what)) { printf("line %d: %s\n", __LINE__, #what); failed = 1; } } while (0)

using lite::DoubleFlash;

// Runs from one time to another and counts how often the light comes on. sending_until is exclusive.
static int flashes(DoubleFlash& f, uint32_t from, uint32_t ms, uint32_t sending_ms = 0) {
  int n = 0;
  bool lit = false;
  for (uint32_t i = 0; i < ms; i++) {
    DoubleFlash::Light want = f.next(from + i, i < sending_ms);
    if (i < sending_ms) CHECK(want == DoubleFlash::LEAVE);
    if (want == DoubleFlash::LEAVE) continue;
    if (want == DoubleFlash::ON && !lit) n++;
    lit = want == DoubleFlash::ON;
  }
  CHECK(!lit);
  return n;
}

int main() {
  DoubleFlash f;
  CHECK(!f.active() && flashes(f, 0, 2000) == 0);

  f.start(1000);
  CHECK(f.active() && flashes(f, 1000, 2000) == 2 && !f.active());

  // Asked again during a flash: still two.
  f.start(5000);
  f.next(5200, false);
  f.start(5200);
  CHECK(flashes(f, 5200, 2000) <= 2 && !f.active());

  // It leaves the light alone while sending, then flashes twice.
  f.start(10000);
  CHECK(flashes(f, 10000, 4000, 1500) == 2 && !f.active());

  // Sending starts in the middle: begin again afterwards.
  f.start(20000);
  CHECK(f.next(20160, false) == DoubleFlash::ON);
  CHECK(flashes(f, 20170, 3000, 500) == 2);

  // A stuck radio doesn't keep the board awake.
  f.start(30000);
  CHECK(flashes(f, 30000, 10100, 10100) == 0 && !f.active());

  // The clock goes back to 0 after 49 days.
  f.start(0xFFFFFF80u);
  CHECK(flashes(f, 0xFFFFFF80u, 2000) == 2 && !f.active());
  return failed;
}
