// banshee-v's savings as layers over MeshCore's own classes. Nothing in MeshCore is changed.
#pragma once

#include <Mesh.h>

#include "Coverage.h"

namespace lite {

struct Settings {
  bool quiet_when_covered = true;  // Don't repeat what our neighbours already have.
  bool check_channel = true;       // Listen for any transmission, not only one being received.
  bool known_path = true;          // Companion: try the way an advert came before flooding.
  uint32_t fresh_path_ms = 15UL * 60 * 1000;  // A way that worked this recently gets a second try.
  uint16_t left_behind = 60;       // Packets heard from others before a silent repeater is out of range.
  float airtime_factor = 9.0f;     // 9 is 10% of the time, MeshCore's own default of 1 is 50%.
  uint8_t copies = 2;              // Copies that must be heard before staying quiet.
  float wait_factor = 2.0f;        // A repeater others could stand in for waits this much longer.
};

struct Counts {
  uint32_t repeats_skipped = 0;
  uint32_t paths_learnt = 0;
  uint32_t paths_dropped = 0;
  uint32_t floods_avoided = 0;  // Messages sent a way we learnt, not to every repeater.
  uint32_t busy_waits = 0;      // Times we waited for a busy channel when MeshCore would have sent.
  uint32_t limit_holds = 0;     // Times the 10% limit started holding packets back.
};

// The first byte of the sender's key, for packets that say who sent them.
inline bool originOf(const mesh::Packet* p, uint8_t& origin) {
  switch (p->getPayloadType()) {
    case PAYLOAD_TYPE_REQ:
    case PAYLOAD_TYPE_RESPONSE:
    case PAYLOAD_TYPE_TXT_MSG:
    case PAYLOAD_TYPE_PATH:
      if (p->payload_len < 2) return false;
      origin = p->payload[1];
      return true;
    case PAYLOAD_TYPE_ADVERT:
      if (p->payload_len < 1) return false;
      origin = p->payload[0];
      return true;
    default:
      return false;  // Channel messages and confirmations don't say.
  }
}

template <class Base>
class SmartRepeater : public Base {
public:
  template <class... Args>
  explicit SmartRepeater(const Settings& s, Args&&... args)
      : Base(static_cast<Args&&>(args)...), smart(s), _coverage(24UL * 3600 * 1000) {}

  Settings smart;
  Counts counts;

protected:
  bool filterRecvFloodPacket(mesh::Packet* p) override {
    if (smart.quiet_when_covered) learn(p);
    return Base::filterRecvFloodPacket(p);
  }

  bool allowPacketForward(const mesh::Packet* p) override {
    if (!Base::allowPacketForward(p)) return false;
    if (!p->isRouteFlood()) return true;
    if (smart.quiet_when_covered && covered(p)) {
      counts.repeats_skipped++;
      return false;
    }
    return true;
  }

  uint32_t getRetransmitDelay(const mesh::Packet* p) override {
    uint32_t wait = Base::getRetransmitDelay(p);
    if (!smart.quiet_when_covered) return wait;
    uint8_t hash[MAX_HASH_SIZE];
    p->calculatePacketHash(hash);
    bool spare = _coverage.othersCould(hash, this->_ms->getMillis());
    return spare ? (uint32_t)(wait * smart.wait_factor) : wait;
  }

  bool getCADEnabled() const override { return smart.check_channel || Base::getCADEnabled(); }
  float getAirtimeBudgetFactor() const override {
    return smart.airtime_factor > 0 ? smart.airtime_factor : Base::getAirtimeBudgetFactor();
  }

private:
  void learn(mesh::Packet* p) {
    uint32_t now = this->_ms->getMillis();
    uint8_t senders[MAX_PATH_SIZE + 1];
    int n = 0;
    uint8_t origin;
    bool known = originOf(p, origin);
    if (known) senders[n++] = origin;
    uint8_t size = p->getPathHashSize(), hops = p->getPathHashCount();
    for (int i = 0; i < hops; i++) senders[n++] = p->path[i * size];
    if (n > 0 && (hops > 0 || known)) _coverage.heardDirectly(senders[n - 1], now);
    for (int i = 0; i + 1 < n; i++) _coverage.relayHears(senders[i + 1], senders[i], now);

    uint8_t hash[MAX_HASH_SIZE];
    p->calculatePacketHash(hash);
    _coverage.copyHeard(hash, senders, n);
    if (!covered(p)) return;
    for (int i = this->_mgr->getOutboundTotal() - 1; i >= 0; i--) {
      mesh::Packet* queued = this->_mgr->getOutboundByIdx(i);
      if (queued == NULL || !queued->isRouteFlood() || queued->getPathHashCount() == 0) continue;
      uint8_t other[MAX_HASH_SIZE];
      queued->calculatePacketHash(other);
      if (memcmp(hash, other, MAX_HASH_SIZE) != 0) continue;
      this->_mgr->free(this->_mgr->removeOutboundByIdx(i));
      counts.repeats_skipped++;
    }
  }

  bool covered(const mesh::Packet* p) {
    uint8_t hash[MAX_HASH_SIZE];
    p->calculatePacketHash(hash);
    if (_coverage.copies(hash) < smart.copies) return false;
    return _coverage.everyoneCovered(hash, this->_ms->getMillis());
  }

  Coverage _coverage;
};

}  // namespace lite
