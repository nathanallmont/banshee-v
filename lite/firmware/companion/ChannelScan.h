// The channel check with a time limit. MeshCore's own waits for the radio chip for as long as it
// takes, so a chip that never answered would freeze the board.
#pragma once

#include <helpers/radiolib/RadioLibWrappers.h>

namespace lite {

static const uint32_t kScanLimit = 1000;  // The slowest LoRa setting needs about a third of this.

struct RadioOf : RadioLibWrapper {
  static PhysicalLayer* get(RadioLibWrapper* w) { return w->*(&RadioOf::_radio); }
};

}  // namespace lite

// The linker sends the boards' calls of RadioLibWrapper::performChannelScan here (see build.py).
// Include this in one file only.
extern "C" int16_t __wrap__ZN15RadioLibWrapper18performChannelScanEv(RadioLibWrapper* self) {
  PhysicalLayer* radio = lite::RadioOf::get(self);
  int16_t state = radio->startChannelScan();
  if (state != RADIOLIB_ERR_NONE) return state;
  uint32_t began = millis();
  while (radio->checkIrq(RADIOLIB_IRQ_CAD_DONE) != 1) {
    if (millis() - began > lite::kScanLimit) return RADIOLIB_CHANNEL_FREE;  // Don't hold the message back for it.
    delay(1);
  }
  return radio->getChannelScanResult();
}
