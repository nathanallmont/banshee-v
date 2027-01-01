// The simulation leaves encryption out: only sizes and checksums matter to it.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

class AES128 {
public:
  void setKey(const uint8_t*, size_t) {}
  void encryptBlock(uint8_t* out, const uint8_t* in) { memmove(out, in, 16); }
  void decryptBlock(uint8_t* out, const uint8_t* in) { memmove(out, in, 16); }
};
