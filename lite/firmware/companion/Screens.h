// Puts our start screen and menu pages among MeshCore's own, whose files stay as they are.
// UITask keeps its screens private, and looks for its own home screen by type. So that one stays
// where it is, and ours stands in front of it: it passes on the keys and draws on top.
#pragma once

#include <target.h>

#include "Pages.h"

// C++ lets a template's arguments name private members, which is how we reach UITask's.
template <class Tag, typename Tag::Type member>
struct Reach {
  friend typename Tag::Type reach(Tag) { return member; }
};
#define REACH(Name, T, member)                 \
  struct Name {                                \
    typedef T UITask::*Type;                   \
    friend Type reach(Name);                   \
  };                                           \
  template struct Reach<Name, &UITask::member>
REACH(ReachCurr, UIScreen*, curr);
REACH(ReachHome, UIScreen*, home);
REACH(ReachSplash, UIScreen*, splash);
REACH(ReachRefresh, unsigned long, _next_refresh);
#undef REACH

// As in HomeScreen's list of pages in MeshCore's UITask.cpp. Ours go before the power-off page.
enum MeshCorePage {
  MC_FIRST, MC_RECENT, MC_RADIO,
#ifdef BLE_PIN_CODE
  MC_BLUETOOTH,
#endif
  MC_ADVERT,
#if ENV_INCLUDE_GPS == 1
  MC_GPS,
#endif
#if UI_SENSORS_PAGE == 1
  MC_SENSORS,
#endif
#if UI_DISCOVER_SCREEN
  MC_DISCOVERY,
#endif
  MC_BEFORE_OURS,
#ifndef UI_NO_HIBERNATE
  MC_COUNT = MC_BEFORE_OURS + 1
#else
  MC_COUNT = MC_BEFORE_OURS
#endif
};

#if UI_HAS_JOYSTICK || UI_HAS_ROTARY_INPUT
  #define LITE_PRESS "press Enter"
#else
  #define LITE_PRESS "long press"
#endif

class LiteScreens {
public:
  typedef void (*Change)(int saving);

  LiteScreens(const lite::Counts& counts, const lite::Switches& switches, const lite::Heard& heard, Change change)
      : _start(*this), _home(*this), _menu(MC_COUNT, MC_BEFORE_OURS), _counts(counts), _switches(switches),
        _heard(heard), _change(change) {
    const char* version = FIRMWARE_VERSION;  // MeshCore's, with our ending: v1.19.0-lite.
    if (*version == 'v') version++;
    snprintf(_meshcore, sizeof(_meshcore), "on MeshCore %.*s", (int)strcspn(version, "-"), version);
  }

  // Call before each UITask loop: MeshCore goes back to its own screens by itself.
  void loop() {
    UIScreen*& curr = ui_task.*reach(ReachCurr());
    if (curr == NULL || !ui_task.hasDisplay()) return;  // With no screen, a press must not change a setting unseen.
    if (curr == theirHome()) curr = &_home;
    else if (curr == ui_task.*reach(ReachSplash())) curr = &_start;
    else return;
    ui_task.*reach(ReachRefresh()) = 0;
  }

private:
  struct Start : public UIScreen {
    LiteScreens& all;
    explicit Start(LiteScreens& s) : all(s) {}
    int render(DisplayDriver& d) override {
      lite::drawStart(d, all._meshcore);
      return 1000;
    }
    void poll() override { (ui_task.*reach(ReachSplash()))->poll(); }  // Goes home when it is time.
  };

  struct Home : public UIScreen {
    LiteScreens& all;
    explicit Home(LiteScreens& s) : all(s) {}
    int render(DisplayDriver& d) override { return all.render(d); }
    bool handleInput(char c) override { return all.input(c); }
    void poll() override { theirHome()->poll(); }
  };

  static UIScreen* theirHome() { return ui_task.*reach(ReachHome()); }

  int render(DisplayDriver& d) {
    int wait = theirHome()->render(d);  // For our pages this draws the title, with the name and battery.
    if (_menu.ours()) {
      d.setTextSize(1);
      d.setColor(UIColor::window_bkg);
      d.fillRect(0, 13, d.width(), d.height() - 13);
      switch (_menu.page()) {
        case lite::Menu::SAVINGS: lite::drawSavings(d, _counts); break;
        case lite::Menu::SETTINGS: lite::drawSettings(d, _switches, _menu.row(), LITE_PRESS); break;
        case lite::Menu::NODES: lite::drawNodes(d, _heard, millis()); break;
        default: lite::drawAbout(d, _meshcore); break;
      }
      wait = d.isEink() ? 30000 : 5000;  // E-paper blinks each time it is drawn.
    }
    lite::drawDots(d, _menu);
    return wait;
  }

  bool input(char c) {
    uint8_t key = (uint8_t)c;
    bool next = key == KEY_NEXT || key == KEY_RIGHT, prev = key == KEY_PREV || key == KEY_LEFT;
    int before = _menu.dot();
    lite::Menu::Then then = next ? _menu.next() : prev ? _menu.prev() : _menu.ours() && key != KEY_ENTER
        ? lite::Menu::REDRAW : _menu.enter();
    bool done = true;
    if (then == lite::Menu::PASS_ON) done = theirHome()->handleInput(c);
    if (then == lite::Menu::SWITCH) _change(_menu.row());
    if (_menu.ours() && _menu.dot() != before) {
      if (_menu.page() == lite::Menu::SAVINGS) ui_task.showAlert("Savings", 800);
      if (_menu.page() == lite::Menu::NODES) ui_task.showAlert("banshee-v nodes", 800);
    }
    return done;
  }

  Start _start;
  Home _home;
  lite::Menu _menu;
  const lite::Counts& _counts;
  const lite::Switches& _switches;
  const lite::Heard& _heard;
  Change _change;
  char _meshcore[22];  // As many letters as fit across the screen.
};
