// The companion's savings, each of which can be turned off from the app's command line.
// Plain C++, so it is tested on a computer.
#pragma once

#include <stdint.h>
#include <stdio.h>
#include <string.h>

namespace lite {

struct Switches {
  bool path = true;     // Known path.
  bool channel = true;  // Channel check.
  bool limit = true;    // At most 10% of the time on air.

  uint8_t saved() const { return (path ? 1 : 0) | (channel ? 2 : 0) | (limit ? 4 : 0); }
  void load(uint8_t byte) {
    path = byte & 1;
    channel = byte & 2;
    limit = byte & 4;
  }
};

// Answers "lite", "lite on", "lite off", "lite path off" and the like. The app may put two
// characters and a | in front, which go back with the answer. False when it is not for us.
inline bool command(const char* text, Switches& s, uint32_t learnt, uint32_t dropped, char* reply,
                    size_t size) {
  while (*text == ' ') text++;
  char prefix[4] = "";
  if (strlen(text) > 4 && text[2] == '|') {
    memcpy(prefix, text, 3);
    prefix[3] = 0;
    text += 3;
  }
  if (strncmp(text, "lite", 4) != 0 || (text[4] != 0 && text[4] != ' ')) return false;
  text += 4;
  while (*text == ' ') text++;

  struct { const char* name; bool* on; } each[] = {
      {"path ", &s.path}, {"channel ", &s.channel}, {"limit ", &s.limit}};
  bool* one = NULL;
  for (auto& e : each) {
    if (strncmp(text, e.name, strlen(e.name)) != 0) continue;
    one = e.on;
    text += strlen(e.name);
    break;
  }
  bool on = strcmp(text, "on") == 0;
  if (on || strcmp(text, "off") == 0) {
    if (one != NULL) *one = on;
    else s.path = s.channel = s.limit = on;
  } else if (*text != 0 || one != NULL) {
    snprintf(reply, size, "%sTry: lite, lite on, lite off, lite path|channel|limit on|off", prefix);
    return true;
  }
  snprintf(reply, size, "%s> path %s, channel %s, limit %s. Paths learnt %lu, dropped %lu", prefix,
           s.path ? "on" : "off", s.channel ? "on" : "off", s.limit ? "on" : "off",
           (unsigned long)learnt, (unsigned long)dropped);
  return true;
}

}  // namespace lite
