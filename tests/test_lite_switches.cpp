// Checks for lite/src/Switches.h. Built and run by test_lite.py.
#include "Switches.h"

static int failed = 0;
#define CHECK(what) \
  do { if (!(what)) { printf("line %d: %s\n", __LINE__, #what); failed = 1; } } while (0)

static char reply[160];
static bool say(lite::Switches& s, const char* text) {
  reply[0] = 0;
  return lite::command(text, s, 7, 2, reply, sizeof(reply));
}

int main() {
  lite::Switches s;
  CHECK(!say(s, "get name") && reply[0] == 0);
  CHECK(!say(s, "liter") && !say(s, "") && !say(s, "lit"));
  CHECK(say(s, "lite"));
  CHECK(strcmp(reply, "> path on, channel on, limit on. Paths learnt 7, dropped 2") == 0);

  CHECK(say(s, "lite path off") && !s.path && s.channel && s.limit);
  CHECK(say(s, "lite off") && !s.path && !s.channel && !s.limit);
  CHECK(say(s, "lite limit on") && !s.path && !s.channel && s.limit);

  CHECK(say(s, "a1|lite on") && s.path && s.channel && s.limit);
  CHECK(strncmp(reply, "a1|> path on", 12) == 0);

  CHECK(say(s, "lite path") && strstr(reply, "Try:") && s.path);
  CHECK(say(s, "lite path maybe") && strstr(reply, "Try:") && s.path);
  CHECK(say(s, "lite nonsense off") && strstr(reply, "Try:") && s.channel);

  for (int byte = 0; byte < 8; byte++) {
    lite::Switches t;
    t.load((uint8_t)byte);
    CHECK(t.saved() == byte);
  }
  char little[12];
  CHECK(lite::command("lite", s, 7, 2, little, sizeof(little)) && strlen(little) == 11);
  return failed;
}
