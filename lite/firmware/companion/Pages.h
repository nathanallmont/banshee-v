// What banshee-v lite's own pages look like. Made for 128 by 64 dots, which MeshCore scales up on larger screens.
#pragma once

#include <helpers/ui/DisplayDriver.h>

#include "Logo.h"
#include "src/Heard.h"
#include "src/Menu.h"
#include "src/Smart.h"
#include "src/Switches.h"
#include "src/Version.h"

namespace lite {

static const int kTop = 20, kLine = 11;  // The first line of a page, and how far apart they are.

inline void line(DisplayDriver& d, int i, const char* left, const char* right) {
  int w = d.getTextWidth(right), y = kTop + i * kLine;
  d.setColor(UIColor::secondary_txt);
  d.drawTextEllipsized(0, y, d.width() - w - 4, left);
  d.setColor(UIColor::primary_txt);
  d.setCursor(d.width() - w, y);
  d.print(right);
}

inline void line(DisplayDriver& d, int i, const char* left, uint32_t count) {
  char right[12];
  snprintf(right, sizeof(right), "%lu", (unsigned long)count);
  line(d, i, left, right);
}

// meshcore: such as "on MeshCore 1.19.0".
inline void drawStart(DisplayDriver& d, const char* meshcore) {
  int x = (d.width() - 128) / 2;
  d.setColor(UIColor::corp_blue);
  d.drawXbm(x, 2, kMask, kMaskW, kMaskH);
  d.drawXbm(x + 40, 7, kName, kNameW, kNameH);
  d.setTextSize(1);
  d.setColor(UIColor::primary_txt);
  d.setCursor(x + 44, 26);
  d.print("lite " LITE_VERSION);
  d.drawTextCentered(d.width() / 2, 54, meshcore);
}

// The row of dots under the title, which MeshCore draws for its own pages only.
inline void drawDots(DisplayDriver& d, const Menu& menu) {
  d.setColor(UIColor::window_bkg);
  d.fillRect(0, 13, d.width(), 4);
  d.setColor(UIColor::title_bkg == UIColor::window_bkg ? UIColor::title_txt : UIColor::title_bkg);
  int step = d.width() / menu.dots() < 10 ? d.width() / menu.dots() : 10;
  int x = d.width() / 2 - step * (menu.dots() - 1) / 2;
  for (int i = 0; i < menu.dots(); i++, x += step) {
    if (i == menu.dot()) d.fillRect(x - 1, 13, 4, 4);
    else d.fillRect(x, 14, 2, 2);
  }
}

inline void drawSavings(DisplayDriver& d, const Counts& c) {
  line(d, 0, "Floods avoided", c.floods_avoided);
  line(d, 1, "Paths learnt", c.paths_learnt);
  line(d, 2, "Waited, busy", c.busy_waits);
  line(d, 3, "Held by limit", c.limit_holds);
}

inline void drawSettings(DisplayDriver& d, const Switches& s, int row, const char* press) {
  const struct { const char* name; bool on; } rows[Menu::kRows] = {
      {"Known path", s.path}, {"Busy channel", s.channel}, {"10% airtime", s.limit}};
  for (int i = 0; i < Menu::kRows; i++) {
    int y = kTop + i * kLine;
    d.setColor(UIColor::primary_txt);
    if (i == row) {
      d.fillRect(0, y - 1, d.width(), kLine + (d.isEink() ? 2 : -1));  // E-paper letters reach lower.
      d.setColor(UIColor::window_bkg);
    }
    d.setCursor(2, y);
    d.print(rows[i].name);
    const char* state = rows[i].on ? "ON" : "OFF";
    d.setCursor(d.width() - 2 - d.getTextWidth(state), y);
    d.print(state);
  }
  char hint[24];
  snprintf(hint, sizeof(hint), "%s: change", press);
  d.setColor(UIColor::secondary_txt);
  d.drawTextCentered(d.width() / 2, 55, hint);
}

inline void drawNodes(DisplayDriver& d, const Heard& heard, uint32_t now) {
  if (heard.count() == 0) {
    d.setColor(UIColor::primary_txt);
    d.drawTextCentered(d.width() / 2, 32, "None heard yet");
  }
  for (int i = 0; i < heard.count(); i++) {
    const HeardNode& n = heard[i];
    char name[sizeof(n.name)], when[8], right[24];
    d.translateUTF8ToBlocks(name, n.name, sizeof(name));
    age(when, sizeof(when), now - n.at);
    if (n.hops == 0) snprintf(right, sizeof(right), "%ddB %3s", n.snr, when);
    else snprintf(right, sizeof(right), "%uhop %3s", n.hops, when);
    line(d, i, name, right);
  }
}

inline void drawAbout(DisplayDriver& d, const char* meshcore) {
  const char* lines[] = {"banshee-v lite", LITE_VERSION, "by nathanallmont", meshcore};
  d.setColor(UIColor::primary_txt);
  for (int i = 0; i < 4; i++) d.drawTextCentered(d.width() / 2, kTop + i * kLine, lines[i]);
}

}  // namespace lite
