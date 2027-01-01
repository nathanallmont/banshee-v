#pragma once
#include <stddef.h>
#include <stdint.h>

class Print {
public:
  size_t print(const char*) { return 0; }
  size_t print(char) { return 0; }
  size_t println() { return 0; }
  size_t write(const uint8_t*, size_t n) { return n; }
};

class Stream : public Print {
public:
  size_t readBytes(uint8_t*, size_t) { return 0; }
};
