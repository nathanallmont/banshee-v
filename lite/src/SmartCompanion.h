// The companion's savings, as a layer over MeshCore's own companion classes.
#pragma once

#include <helpers/BaseChatMesh.h>

#include "PathTrust.h"
#include "Smart.h"

namespace lite {

template <class Base>
class SmartCompanion : public Base {
public:
  template <class... Args>
  explicit SmartCompanion(const Settings& s, Args&&... args)
      : Base(static_cast<Args&&>(args)...), smart(s), _trust(s.fresh_path_ms), _nearby(s.left_behind) {}

  Settings smart;
  Counts counts;

protected:
  // One of our savings has just changed what MeshCore would have done.
  virtual void acted() {}
  // True when MeshCore would have waited too, as a packet is arriving.
  virtual bool packetArriving() const { return false; }

  // Call after each loop: notices when the airtime limit starts holding a packet back.
  void checkLimit() {
    bool held = smart.airtime_factor > Base::getAirtimeBudgetFactor() && this->_mgr->getOutboundCount(now()) > 0 &&
                this->getRemainingTxBudget() < this->_radio->getEstAirtimeFor(MAX_TRANS_UNIT) / 2;
    if (held && !_limited) {
      counts.limit_holds++;
      acted();
    }
    _limited = held;
  }

  // Having moved, forget every way that starts at a repeater we no longer hear.
  bool filterRecvFloodPacket(mesh::Packet* p) override {
    if (smart.known_path && p->getPathHashCount() > 0) {
      _nearby.heard(p->path[(p->getPathHashCount() - 1) * p->getPathHashSize()]);
      for (int i = 0; i < this->getTotalContactSlots(); i++) {
        ContactInfo found;
        if (!this->getContactByIdx(i, found) || found.isEmptySlot()) continue;
        if (found.out_path_len == OUT_PATH_UNKNOWN || (found.out_path_len & 63) == 0) continue;
        if (!_nearby.leftBehind(found.out_path[0])) continue;
        ContactInfo* c = this->lookupContactByPubKey(found.id.pub_key, PUB_KEY_SIZE);
        if (c != NULL) drop(*c);
      }
    }
    return Base::filterRecvFloodPacket(p);
  }

  // An advert shows the way to its sender.
  void onDiscoveredContact(ContactInfo& c, bool is_new, uint8_t path_len, const uint8_t* path) override {
    if (smart.known_path && !_trust.fresh(idOf(c), now())) learn(c, path_len, path);
    Base::onDiscoveredContact(c, is_new, path_len, path);
  }

  // So does a message sent to everyone. MeshCore answers after this returns, by the way set here.
  void onMessageRecv(const ContactInfo& from, mesh::Packet* p, uint32_t stamp, const char* text) override {
    ContactInfo* c = smart.known_path ? this->lookupContactByPubKey(from.id.pub_key, PUB_KEY_SIZE) : NULL;
    if (c != NULL) {
      bool again = _trust.repeated(idOf(*c), stamp);
      if (p->isRouteFlood()) {
        learn(*c, p->path_len, p->path);
      } else if (again) {
        drop(*c);  // Our answer got lost, so send the next to everyone.
      }
    }
    Base::onMessageRecv(from, p, stamp, text);
  }

  // A command gets an answer, not a confirmation, so the answer is what shows that the way works.
  void onCommandDataRecv(const ContactInfo& from, mesh::Packet* p, uint32_t stamp, const char* text) override {
    if (from.out_path_len != OUT_PATH_UNKNOWN) _trust.worked(idOf(from), now());
    if (from.id.pub_key[0] == _sent_to) _sent_direct = false;
    Base::onCommandDataRecv(from, p, stamp, text);
  }

  void onContactPathUpdated(const ContactInfo& c) override {
    _trust.worked(idOf(c), now());
    own(c.id.pub_key[0], false);  // MeshCore found this way itself.
    Base::onContactPathUpdated(c);
  }

  ContactInfo* processAck(const uint8_t* data) override {
    ContactInfo* c = Base::processAck(data);
    if (c != NULL && c->out_path_len != OUT_PATH_UNKNOWN) _trust.worked(idOf(*c), now());
    return c;
  }

  void logTx(mesh::Packet* p, int len) override {
    if (p->getPayloadType() == PAYLOAD_TYPE_TXT_MSG && p->payload_len > 0) {
      _sent_direct = p->isRouteDirect();
      _sent_to = p->payload[0];
      if (_sent_direct && owned(_sent_to)) {
        counts.floods_avoided++;
        acted();
      }
    }
    Base::logTx(p, len);
  }

  void onSendTimeout() override {
    if (smart.known_path && _sent_direct) {
      // The packet names its receiver by one byte. Two contacts may share it: both then start afresh.
      for (int i = 0; i < this->getTotalContactSlots(); i++) {
        ContactInfo found;
        if (!this->getContactByIdx(i, found) || found.isEmptySlot()) continue;
        if (found.id.pub_key[0] != _sent_to || found.out_path_len == OUT_PATH_UNKNOWN) continue;
        if (!_trust.failed(idOf(found), now())) continue;
        ContactInfo* c = this->lookupContactByPubKey(found.id.pub_key, PUB_KEY_SIZE);
        if (c != NULL) drop(*c);
      }
    }
    _sent_direct = false;
    Base::onSendTimeout();
  }

  bool getCADEnabled() const override { return smart.check_channel || Base::getCADEnabled(); }
  float getAirtimeBudgetFactor() const override {
    float own = Base::getAirtimeBudgetFactor();  // A stricter limit set by the user stands.
    return smart.airtime_factor > own ? smart.airtime_factor : own;
  }

  // MeshCore asks this each time it finds the channel busy.
  uint32_t getCADFailRetryDelay() const override {
    if (smart.check_channel && !Base::getCADEnabled() && !packetArriving()) {
      if (!_waited || now() - _waited_at > 1000) {
        SmartCompanion* self = const_cast<SmartCompanion*>(this);
        self->counts.busy_waits++;
        self->acted();
      }
      _waited = true;
      _waited_at = now();
    }
    return Base::getCADFailRetryDelay();
  }

private:
  uint32_t now() const { return this->_ms->getMillis(); }

  static uint32_t idOf(const ContactInfo& c) {
    uint32_t id;
    memcpy(&id, c.id.pub_key, sizeof(id));
    return id;
  }

  void drop(ContactInfo& c) {
    if (c.out_path_len == OUT_PATH_UNKNOWN) return;
    c.out_path_len = OUT_PATH_UNKNOWN;
    counts.paths_dropped++;
    own(c.id.pub_key[0], false);
    acted();
  }

  // The way something came, turned round.
  void learn(ContactInfo& c, uint8_t path_len, const uint8_t* path) {
    if (!mesh::Packet::isValidPathLen(path_len)) return;
    uint8_t size = (path_len >> 6) + 1, hops = path_len & 63;
    for (int i = 0; i < hops; i++) memcpy(&c.out_path[i * size], &path[(hops - 1 - i) * size], size);
    bool had_none = c.out_path_len == OUT_PATH_UNKNOWN;
    c.out_path_len = path_len;
    counts.paths_learnt++;
    if (had_none) {
      own(c.id.pub_key[0], true);
      acted();
    }
  }

  // People whose way is known only because of us, by the first byte of their key, as in a packet.
  void own(uint8_t id, bool ours) {
    if (ours) _ours[id >> 3] |= 1 << (id & 7);
    else _ours[id >> 3] &= ~(1 << (id & 7));
  }
  bool owned(uint8_t id) const { return _ours[id >> 3] & (1 << (id & 7)); }

  PathTrust _trust;
  Nearby _nearby;
  bool _sent_direct = false;
  uint8_t _sent_to = 0;
  uint8_t _ours[32] = {};
  bool _limited = false;
  mutable bool _waited = false;
  mutable uint32_t _waited_at = 0;
};

}  // namespace lite
