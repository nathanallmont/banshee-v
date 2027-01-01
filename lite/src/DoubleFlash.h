// Two short flashes of the board's light, to show that one of our savings has just acted.
// The light is the one MeshCore turns on while it sends, so a flash waits until that is over.
// Plain C++, so it is tested on a computer.
#pragma once

#include <stdint.h>

namespace lite {

class DoubleFlash {
public:
  enum Light { LEAVE, OFF, ON };
  static const uint32_t kGap = 150, kLit = 80;  // Dark, lit, dark, lit, dark.
  static const uint32_t kGiveUp = 10000;        // The radio is stuck, so stop waiting for it.

  // While a flash is under way or waiting, another adds nothing.
  void start(uint32_t now) {
    if (_active) return;
    _active = true;
    _asked = _from = now;
  }

  bool active() const { return _active; }

  // What to do with the light now. Call it often.
  Light next(uint32_t now, bool sending) {
    if (!_active) return LEAVE;
    if (sending) {
      if (now - _asked > kGiveUp) _active = false;
      _from = now;  // Start again once the radio is done.
      return LEAVE;
    }
    uint32_t t = now - _from;
    if (t >= 3 * kGap + 2 * kLit) {
      _active = false;
      return OFF;
    }
    return t % (kGap + kLit) >= kGap ? ON : OFF;
  }

private:
  bool _active = false;
  uint32_t _asked = 0, _from = 0;
};

}  // namespace lite
