// The other banshee-v nodes heard since the board started, latest first.
// Plain C++, so it is tested on a computer.
#pragma once

#include <stdint.h>
#include <stdio.h>
#include <string.h>

namespace lite {

struct HeardNode {
  uint8_t key[6];
  char name[32];
  uint32_t at;   // Milliseconds since the board started.
  int8_t snr;    // In dB, of the last hop.
  uint8_t hops;  // 0 when heard directly.
};

class Heard {
public:
  static const int kMax = 4;  // As many as fit on the screen.

  int count() const { return _count; }
  const HeardNode& operator[](int i) const { return _nodes[i]; }

  void add(const uint8_t* key, const char* name, uint32_t now, int snr, uint8_t hops) {
    int i = 0;
    while (i < _count && memcmp(_nodes[i].key, key, sizeof(_nodes[i].key)) != 0) i++;
    if (i == _count) {
      if (_count < kMax) _count++;
      else i--;  // Full: the one heard longest ago makes room.
    }
    memmove(&_nodes[1], &_nodes[0], i * sizeof(_nodes[0]));
    HeardNode& n = _nodes[0];
    memcpy(n.key, key, sizeof(n.key));
    snprintf(n.name, sizeof(n.name), "%s", name);
    n.at = now;
    n.snr = (int8_t)snr;
    n.hops = hops;
  }

private:
  HeardNode _nodes[kMax] = {};
  int _count = 0;
};

// Such as 5s, 12m, 3h or 2d.
inline void age(char* out, size_t size, uint32_t ms) {
  unsigned long s = ms / 1000;
  if (s < 60) snprintf(out, size, "%lus", s);
  else if (s < 3600) snprintf(out, size, "%lum", s / 60);
  else if (s < 86400) snprintf(out, size, "%luh", s / 3600);
  else snprintf(out, size, "%lud", s / 86400);
}

}  // namespace lite
