// Checks for lite/src/Coverage.h. Built and run by test_lite.py.
#include <stdio.h>

#include "Coverage.h"

static int failed = 0;
#define CHECK(what) \
  do { if (!(what)) { printf("line %d: %s\n", __LINE__, #what); failed = 1; } } while (0)

static const uint32_t kDay = 24UL * 3600 * 1000;
static const uint8_t kOne[8] = {1}, kTwo[8] = {2};

static void nobodyKnownMeansSend() {
  lite::Coverage c(kDay);
  const uint8_t sent[] = {10};
  c.copyHeard(kOne, sent, 1);
  CHECK(!c.everyoneCovered(kOne, 1000));
  CHECK(!c.othersCould(kOne, 1000));
  CHECK(!c.everyoneCovered(kTwo, 1000));  // A message never heard.
}

static void onlyQuietWhenEveryoneHasIt() {
  lite::Coverage c(kDay);
  c.heardDirectly(10, 1000);  // Two repeaters and a person.
  c.heardDirectly(11, 1000);
  c.heardDirectly(50, 1000);
  const uint8_t first[] = {10}, second[] = {11};
  c.copyHeard(kOne, first, 1);
  CHECK(!c.everyoneCovered(kOne, 2000));
  c.copyHeard(kOne, second, 1);
  CHECK(c.copies(kOne) == 2);
  CHECK(!c.everyoneCovered(kOne, 2000));  // Nobody else is known to reach the person.
  c.relayHears(11, 50, 2000);
  CHECK(c.everyoneCovered(kOne, 2000));
  CHECK(!c.everyoneCovered(kTwo, 2000));
}

static void aRepeaterWeCannotHearIsNoStandIn() {
  lite::Coverage c(kDay);
  c.heardDirectly(10, 1000);
  c.heardDirectly(12, 1000);
  const uint8_t sent[] = {10};
  c.copyHeard(kOne, sent, 1);
  c.relayHears(13, 12, 1000);  // 13 hears 12, but we don't hear 13.
  CHECK(!c.othersCould(kOne, 2000));
  c.heardDirectly(13, 2000);
  c.relayHears(10, 13, 2000);
  CHECK(c.othersCould(kOne, 2000));
}

static void oldNewsIsForgotten() {
  lite::Coverage c(1000);
  c.heardDirectly(10, 100);
  c.heardDirectly(50, 100);
  c.relayHears(10, 50, 100);
  const uint8_t sent[] = {10};
  c.copyHeard(kOne, sent, 1);
  CHECK(c.everyoneCovered(kOne, 200));
  c.heardDirectly(50, 1500);
  CHECK(!c.everyoneCovered(kOne, 1600));  // That 10 reaches 50 is too old to trust.
}

static void theClockMayWrapRound() {
  lite::Coverage c(kDay);
  uint32_t late = 0xFFFFFF00u;
  c.heardDirectly(10, late);
  const uint8_t sent[] = {10};
  c.copyHeard(kOne, sent, 1);
  CHECK(c.everyoneCovered(kOne, late + 0x200));
}

static void neverOutgrowsItsMemory() {
  lite::Coverage c(kDay);
  for (int i = 0; i < 1000; i++) {
    c.heardDirectly((uint8_t)i, i);
    for (int k = 0; k < 20; k++) c.relayHears((uint8_t)(i + k + 1), (uint8_t)i, i);
    uint8_t hash[8] = {(uint8_t)i, (uint8_t)(i >> 8)};
    uint8_t senders[65];
    for (int k = 0; k < 65; k++) senders[k] = (uint8_t)(i + k);
    for (int k = 0; k < 300 && i < 3; k++) c.copyHeard(hash, senders, 65);
    c.copyHeard(hash, senders, 65);
  }
  uint8_t last[8] = {(uint8_t)999, (uint8_t)(999 >> 8)};
  CHECK(c.copies(last) == 1);
  CHECK(!c.everyoneCovered(last, 1000));
  CHECK(sizeof(lite::Coverage) < 8 * 1024);
}

int main() {
  nobodyKnownMeansSend();
  onlyQuietWhenEveryoneHasIt();
  aRepeaterWeCannotHearIsNoStandIn();
  oldNewsIsForgotten();
  theClockMayWrapRound();
  neverOutgrowsItsMemory();
  return failed;
}
