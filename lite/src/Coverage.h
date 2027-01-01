// Which nodes this repeater hears directly, and which other repeaters are known to hear them too.
// Plain C++ with fixed memory, so the same file runs on a board and in the simulation.
#pragma once

#include <stdint.h>
#include <string.h>

namespace lite {

class Coverage {
public:
  static const int kNodes = 48;       // Nodes heard directly that are remembered.
  static const int kCoverers = 8;     // Other repeaters remembered for each.
  static const int kWatched = 24;     // Messages whose copies are being counted.
  static const int kRelays = 24;      // Repeaters remembered for each of those messages.

  explicit Coverage(uint32_t keep_ms) : _keep_ms(keep_ms) { clear(); }

  void clear() {
    memset(_nodes, 0, sizeof(_nodes));
    memset(_watched, 0, sizeof(_watched));
    _next_watched = 0;
  }

  // A node was heard with no repeater in between.
  void heardDirectly(uint8_t node, uint32_t now) {
    Node* n = find(node);
    if (n == NULL) {
      n = &_nodes[0];
      for (int i = 0; i < kNodes; i++) {
        if (!_nodes[i].used) { n = &_nodes[i]; break; }
        if (now - _nodes[i].heard > now - n->heard) n = &_nodes[i];
      }
      memset(n, 0, sizeof(*n));
      n->used = true;
      n->id = node;
    }
    n->heard = now;
  }

  // `repeater` passed on something it can only have heard from `node`.
  void relayHears(uint8_t repeater, uint8_t node, uint32_t now) {
    Node* n = find(node);
    if (n == NULL || repeater == node) return;
    int oldest = 0;
    for (int i = 0; i < kCoverers; i++) {
      if (n->by[i].used && n->by[i].id == repeater) { n->by[i].heard = now; return; }
      if (!n->by[i].used) {
        if (n->by[oldest].used) oldest = i;
      } else if (n->by[oldest].used && now - n->by[i].heard > now - n->by[oldest].heard) {
        oldest = i;
      }
    }
    n->by[oldest].used = true;
    n->by[oldest].id = repeater;
    n->by[oldest].heard = now;
  }

  // One more copy of a message was heard. `senders` are all the nodes known to have sent it.
  void copyHeard(const uint8_t* hash, const uint8_t* senders, int count) {
    Watched* w = watched(hash);
    if (w == NULL) {
      w = &_watched[_next_watched];
      _next_watched = (_next_watched + 1) % kWatched;
      memset(w, 0, sizeof(*w));
      w->used = true;
      memcpy(w->hash, hash, sizeof(w->hash));
    }
    if (w->copies < 255) w->copies++;
    for (int i = 0; i < count; i++) {
      if (!has(w, senders[i]) && w->count < kRelays) w->relays[w->count++] = senders[i];
    }
  }

  int copies(const uint8_t* hash) {
    Watched* w = watched(hash);
    return w ? w->copies : 0;
  }

  // True only when every node we hear directly has sent the message itself, or is heard by a
  // repeater that has.
  bool everyoneCovered(const uint8_t* hash, uint32_t now) {
    Watched* w = watched(hash);
    if (w == NULL) return false;
    bool any = false;
    for (int i = 0; i < kNodes; i++) {
      const Node& n = _nodes[i];
      if (!n.used || now - n.heard > _keep_ms) continue;
      any = true;
      if (has(w, n.id)) continue;
      bool found = false;
      for (int k = 0; k < kCoverers && !found; k++) {
        found = n.by[k].used && now - n.by[k].heard <= _keep_ms && has(w, n.by[k].id);
      }
      if (!found) return false;
    }
    return any;  // Nobody known yet is not the same as everybody covered.
  }

  // True when other repeaters could do this message's job here: every node we hear directly has it
  // already, or is heard by a repeater that we can hear too, so we'd know it had been sent.
  bool othersCould(const uint8_t* hash, uint32_t now) {
    Watched* w = watched(hash);
    if (w == NULL) return false;
    bool any = false;
    for (int i = 0; i < kNodes; i++) {
      const Node& n = _nodes[i];
      if (!n.used || now - n.heard > _keep_ms) continue;
      any = true;
      if (has(w, n.id)) continue;
      bool found = false;
      for (int k = 0; k < kCoverers && !found; k++) {
        found = n.by[k].used && now - n.by[k].heard <= _keep_ms && find(n.by[k].id) != NULL;
      }
      if (!found) return false;
    }
    return any;
  }

private:
  struct Coverer { uint32_t heard; uint8_t id; bool used; };
  struct Node { uint32_t heard; uint8_t id; bool used; Coverer by[kCoverers]; };
  struct Watched { uint8_t hash[8]; uint8_t relays[kRelays]; uint8_t count, copies; bool used; };

  Node* find(uint8_t id) {
    for (int i = 0; i < kNodes; i++) if (_nodes[i].used && _nodes[i].id == id) return &_nodes[i];
    return NULL;
  }
  Watched* watched(const uint8_t* hash) {
    for (int i = 0; i < kWatched; i++) {
      if (_watched[i].used && memcmp(_watched[i].hash, hash, 8) == 0) return &_watched[i];
    }
    return NULL;
  }
  static bool has(const Watched* w, uint8_t id) { return memchr(w->relays, id, w->count) != NULL; }

  Node _nodes[kNodes];
  Watched _watched[kWatched];
  int _next_watched;
  uint32_t _keep_ms;
};

}  // namespace lite
