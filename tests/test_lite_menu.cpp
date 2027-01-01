// Checks for lite/src/Menu.h. Built and run by test_lite.py.
#include "Menu.h"

#include <stdio.h>

static int failed = 0;
#define CHECK(what) \
  do { if (!(what)) { printf("line %d: %s\n", __LINE__, #what); failed = 1; } } while (0)

using lite::Menu;

// MeshCore's own menu: it only knows the keys passed on to it.
static int theirs = 0;
static void press(Menu& m, int step, int pages) {
  Menu::Then then = step > 0 ? m.next() : m.prev();
  if (then == Menu::PASS_ON) theirs = (theirs + pages + step) % pages;
}

static void walk(int pages, int before) {
  Menu m(pages, before);
  theirs = 0;
  int around = pages + Menu::kPages + Menu::kRows - 1;  // Each setting takes a press.
  for (int lap = 0; lap < 2; lap++) {
    for (int i = 0, dot = 0; i < around; i++) {
      CHECK(m.dot() == dot);
      CHECK(m.ours() == (dot >= before && dot < before + Menu::kPages));
      CHECK(theirs == (m.ours() ? before - 1 : dot < before ? dot : dot - Menu::kPages));
      if (m.ours()) CHECK(m.page() == dot - before);
      bool stay = m.ours() && m.page() == Menu::SETTINGS && m.row() < Menu::kRows - 1;
      press(m, 1, pages);
      if (!stay) dot++;
    }
    CHECK(m.dot() == 0 && theirs == 0 && !m.ours());
  }
  // Back the same way, seeing the same places in reverse.
  int dots[64], rows[64], pages_seen[64];
  for (int i = 0; i < around; i++) {
    press(m, 1, pages);
    dots[i] = m.dot(), rows[i] = m.ours() && m.page() == Menu::SETTINGS ? m.row() : 0, pages_seen[i] = theirs;
  }
  for (int i = around - 1; i >= 0; i--) {
    CHECK(m.dot() == dots[i] && theirs == pages_seen[i]);
    if (m.ours() && m.page() == Menu::SETTINGS) CHECK(m.row() == rows[i]);
    press(m, -1, pages);
  }
  CHECK(m.dot() == 0 && theirs == 0);
}

int main() {
  walk(7, 7);  // Ours come last.
  walk(8, 7);  // MeshCore's power-off page stays last.

  Menu m(7, 7);
  CHECK(m.dots() == 11 && m.enter() == Menu::PASS_ON);
  for (int i = 0; i < 7; i++) m.next();
  CHECK(m.ours() && m.page() == Menu::SAVINGS && m.enter() == Menu::REDRAW);
  m.next();
  CHECK(m.page() == Menu::SETTINGS && m.row() == 0 && m.enter() == Menu::SWITCH);
  m.next();
  CHECK(m.page() == Menu::SETTINGS && m.row() == 1);
  return failed;
}
