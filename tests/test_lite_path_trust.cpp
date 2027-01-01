// Checks for lite/src/PathTrust.h. Built and run by test_lite.py.
#include <stdio.h>

#include "PathTrust.h"

static int failed = 0;
#define CHECK(what) \
  do { if (!(what)) { printf("line %d: %s\n", __LINE__, #what); failed = 1; } } while (0)

static void anUnprovenWayIsDroppedAtOnce() {
  lite::PathTrust t(1000);
  CHECK(!t.fresh(1, 100));
  CHECK(t.failed(1, 100));
}

static void aFreshWayGetsOneMoreTry() {
  lite::PathTrust t(1000);
  t.worked(1, 100);
  CHECK(t.fresh(1, 1100));
  CHECK(!t.failed(1, 200));
  CHECK(t.failed(1, 300));
  CHECK(!t.fresh(1, 300));
  t.worked(1, 400);
  CHECK(!t.failed(1, 500));
  t.worked(1, 600);  // It worked after all, so the failure is forgiven.
  CHECK(!t.failed(1, 700));
}

static void anOldWayIsDroppedAtOnce() {
  lite::PathTrust t(1000);
  t.worked(1, 100);
  CHECK(!t.fresh(1, 1200));
  CHECK(t.failed(1, 1200));
}

static void peopleAreKeptApart() {
  lite::PathTrust t(1000);
  t.worked(1, 100);
  CHECK(t.failed(2, 200));
  CHECK(t.fresh(1, 200));
}

static void aRepeatedMessageIsNoticed() {
  lite::PathTrust t(1000);
  CHECK(!t.repeated(1, 50));
  CHECK(t.repeated(1, 50));
  CHECK(!t.repeated(2, 50));
  CHECK(!t.repeated(1, 51));
  for (uint32_t i = 0; i < 100; i++) t.repeated(3, i);
  CHECK(!t.repeated(1, 50));  // Long gone, and no memory was overrun.
}

static void theOldestPersonMakesRoom() {
  lite::PathTrust t(1000);
  for (uint32_t i = 1; i <= 40; i++) t.worked(i, i);
  CHECK(!t.fresh(1, 50));
  CHECK(t.fresh(40, 50));
  CHECK(t.fresh(9, 50));
}

static void theClockMayWrapRound() {
  lite::PathTrust t(1000);
  t.worked(1, 0xFFFFFF00u);
  CHECK(t.fresh(1, 0x10));
  CHECK(!t.failed(1, 0x10));
}

static void aSilentRepeaterIsLeftBehind() {
  lite::Nearby n(10);
  CHECK(!n.leftBehind(1));  // Nothing heard yet says nothing.
  n.heard(1);
  for (int i = 0; i < 9; i++) n.heard(2);
  CHECK(!n.leftBehind(1));
  n.heard(2);
  CHECK(n.leftBehind(1));
  CHECK(!n.leftBehind(2));
  CHECK(n.leftBehind(3));  // Never heard at all.
  n.heard(1);
  CHECK(!n.leftBehind(1));
}

static void manyRepeatersFitInLittleMemory() {
  lite::Nearby n(1000);
  for (int i = 0; i < 100; i++) n.heard((uint8_t)i);
  CHECK(!n.leftBehind(99));
  for (int i = 0; i < 1000; i++) n.heard(99);
  CHECK(n.leftBehind(98));
  CHECK(!n.leftBehind(99));
}

int main() {
  aSilentRepeaterIsLeftBehind();
  manyRepeatersFitInLittleMemory();
  anUnprovenWayIsDroppedAtOnce();
  aFreshWayGetsOneMoreTry();
  anOldWayIsDroppedAtOnce();
  peopleAreKeptApart();
  aRepeatedMessageIsNoticed();
  theOldestPersonMakesRoom();
  theClockMayWrapRound();
  return failed;
}
