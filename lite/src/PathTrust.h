// How far the companion trusts the way it knows to each person. People move, so a way that has just
// worked is worth another try, and one that hasn't is dropped at the first failure.
// Plain C++ with fixed memory, so the same file runs on a board and in the simulation.
#pragma once

#include <stdint.h>
#include <string.h>

namespace lite {

class PathTrust {
public:
  static const int kPeople = 32;
  static const int kMessages = 16;

  explicit PathTrust(uint32_t fresh_ms) : _fresh_ms(fresh_ms) {
    memset(_people, 0, sizeof(_people));
    memset(_messages, 0, sizeof(_messages));
    _next_message = 0;
  }

  // The way to this person has just been shown to work.
  void worked(uint32_t person, uint32_t now) {
    Person* p = find(person);
    if (p == NULL) {
      p = &_people[0];
      for (int i = 0; i < kPeople; i++) {
        if (!_people[i].used) { p = &_people[i]; break; }
        if (now - _people[i].at > now - p->at) p = &_people[i];
      }
      p->used = true;
      p->id = person;
    }
    p->at = now;
    p->failed = false;
  }

  bool fresh(uint32_t person, uint32_t now) {
    Person* p = find(person);
    return p != NULL && now - p->at <= _fresh_ms;
  }

  // A message went this way and no answer came. True when the way should be forgotten.
  bool failed(uint32_t person, uint32_t now) {
    Person* p = find(person);
    if (p != NULL && !p->failed && now - p->at <= _fresh_ms) {
      p->failed = true;  // Once may be a collision.
      return false;
    }
    if (p != NULL) p->used = false;
    return true;
  }

  // True when this message has come before: its sender never got our answer.
  bool repeated(uint32_t person, uint32_t stamp) {
    for (int i = 0; i < kMessages; i++) {
      const Message& m = _messages[i];
      if (m.used && m.person == person && m.stamp == stamp) return true;
    }
    _messages[_next_message] = {person, stamp, true};
    _next_message = (_next_message + 1) % kMessages;
    return false;
  }

private:
  struct Person { uint32_t id, at; bool used, failed; };
  struct Message { uint32_t person, stamp; bool used; };

  Person* find(uint32_t id) {
    for (int i = 0; i < kPeople; i++) if (_people[i].used && _people[i].id == id) return &_people[i];
    return NULL;
  }

  Person _people[kPeople];
  Message _messages[kMessages];
  int _next_message;
  uint32_t _fresh_ms;
};

// Which repeaters this companion still hears. One it used to hear, and doesn't any more while others
// keep talking, has been left behind, and so has every way that starts with it.
class Nearby {
public:
  static const int kRepeaters = 32;

  explicit Nearby(uint16_t silence) : _silence(silence), _packets(0) {
    memset(_repeaters, 0, sizeof(_repeaters));
  }

  void heard(uint8_t repeater) {
    _packets++;
    Repeater* r = &_repeaters[0];
    for (int i = 0; i < kRepeaters; i++) {
      Repeater& x = _repeaters[i];
      if (x.used && x.id == repeater) { r = &x; break; }
      if (r->used && (!x.used || _packets - x.at > _packets - r->at)) r = &x;
    }
    r->used = true;
    r->id = repeater;
    r->at = _packets;
  }

  bool leftBehind(uint8_t repeater) const {
    for (int i = 0; i < kRepeaters; i++) {
      const Repeater& x = _repeaters[i];
      if (x.used && x.id == repeater) return _packets - x.at >= _silence;
    }
    return _packets >= _silence;  // Never heard, though there has been plenty to hear.
  }

private:
  struct Repeater { uint32_t at; uint8_t id; bool used; };
  Repeater _repeaters[kRepeaters];
  uint16_t _silence;
  uint32_t _packets;  // Heard from any repeater since the start.
};

}  // namespace lite
