// The banshee-v tag: every advert says the node runs banshee-v, inside the part that is signed.
// MeshCore has a spare field for this. The same value is in src/banshee_v/marker.py.
#pragma once

#include <helpers/AdvertDataHelpers.h>

namespace lite {
static const uint16_t kMark = 0x5642;  // "BV"
}

// The linker sends every call of AdvertDataBuilder::encodeTo here (see firmware/build.py), so
// MeshCore's own files stay as they are. Include this in one file only.
extern "C" uint8_t __real__ZN17AdvertDataBuilder8encodeToEPh(AdvertDataBuilder*, uint8_t*);
extern "C" uint8_t __wrap__ZN17AdvertDataBuilder8encodeToEPh(AdvertDataBuilder* self, uint8_t* out) {
  self->setFeat2(lite::kMark);
  return __real__ZN17AdvertDataBuilder8encodeToEPh(self, out);
}
