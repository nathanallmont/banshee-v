// The companion's savings, as a layer over MeshCore's own companion classes.
#pragma once

#include <helpers/BaseChatMesh.h>

#include "Smart.h"

namespace lite {

template <class Base>
class SmartCompanion : public Base {
public:
  template <class... Args>
  explicit SmartCompanion(const Settings& s, Args&&... args)
      : Base(static_cast<Args&&>(args)...), smart(s) {}

  Settings smart;
  Counts counts;

protected:
  // An advert shows the way to its sender: the repeaters it came through, turned round.
  void onDiscoveredContact(ContactInfo& c, bool is_new, uint8_t path_len, const uint8_t* path) override {
    if (smart.known_path && c.out_path_len == OUT_PATH_UNKNOWN && mesh::Packet::isValidPathLen(path_len)) {
      uint8_t size = (path_len >> 6) + 1, hops = path_len & 63;
      for (int i = 0; i < hops; i++) memcpy(&c.out_path[i * size], &path[(hops - 1 - i) * size], size);
      c.out_path_len = path_len;
      counts.known_paths_used++;
    }
    Base::onDiscoveredContact(c, is_new, path_len, path);
  }

  bool getCADEnabled() const override { return smart.check_channel || Base::getCADEnabled(); }
  float getAirtimeBudgetFactor() const override {
    return smart.airtime_factor > 0 ? smart.airtime_factor : Base::getAirtimeBudgetFactor();
  }
};

}  // namespace lite
