// Every advert in the simulation is genuine, so its signature isn't worked out again by each node.
#pragma once
#include <stddef.h>
#include <stdint.h>

class Ed25519 {
public:
  static bool verify(const uint8_t*, const uint8_t*, const void*, size_t) { return true; }
};
