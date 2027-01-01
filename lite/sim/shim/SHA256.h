// A fast 64-bit mixing hash in place of SHA-256: the simulation needs different packets to differ.
#pragma once
#include <stddef.h>
#include <stdint.h>

class SHA256 {
  uint64_t _h = 0xcbf29ce484222325ULL;
  static uint64_t mix(uint64_t x) {
    x ^= x >> 33; x *= 0xff51afd7ed558ccdULL;
    x ^= x >> 33; x *= 0xc4ceb9fe1a85ec53ULL;
    return x ^ (x >> 33);
  }

public:
  void update(const void* data, size_t len) {
    const uint8_t* p = (const uint8_t*)data;
    for (size_t i = 0; i < len; i++) _h = (_h ^ p[i]) * 0x100000001b3ULL;
  }
  void finalize(void* out, size_t len) {
    uint8_t* p = (uint8_t*)out;
    for (size_t i = 0; i < len; i++) p[i] = (uint8_t)(mix(_h + i / 8 + 1) >> (8 * (i % 8)));
  }
  void resetHMAC(const void* key, size_t len) { _h = 0xcbf29ce484222325ULL; update(key, len); }
  void finalizeHMAC(const void*, size_t, void* out, size_t len) { finalize(out, len); }
};
