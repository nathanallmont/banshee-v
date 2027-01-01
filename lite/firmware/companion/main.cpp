// banshee-v lite's companion: MeshCore's own companion program with our savings and tag on top.
#include <target.h>
#ifdef ENABLE_ESP_MDNS
#include <ESPmDNS.h>  // Named here so the build tool finds the library.
#endif

// MyMesh.h declares the_mesh as MeshCore's class. Ours takes its place, so that line gets another name.
#define the_mesh meshcore_mesh
#include "../companion_radio/MyMesh.h"
#undef the_mesh

#include "ChannelScan.h"
#include "src/DoubleFlash.h"
#include "src/Mark.h"
#include "src/SmartCompanion.h"
#include "src/Switches.h"

// Stands between the app and MeshCore, and answers the "lite" command itself.
class LiteInterface : public BaseSerialInterface {
public:
  // True when the command was ours and reply holds the answer.
  typedef bool (*Answer)(const char* text, char* reply, size_t size);

  void begin(BaseSerialInterface& app, Answer answer) { _app = &app; _answer = answer; }

  void enable() override { _app->enable(); }
  void disable() override { _app->disable(); }
  bool isEnabled() const override { return _app->isEnabled(); }
  bool isConnected() const override { return _app->isConnected(); }
  void loop() override { _app->loop(); }
  bool isWriteBusy() const override { return _app->isWriteBusy(); }
  size_t writeFrame(const uint8_t src[], size_t len) override { return _app->writeFrame(src, len); }

  size_t checkRecvFrame(uint8_t dest[]) override {
    size_t len = _app->checkRecvFrame(dest);
    if (len < 2 || len > MAX_FRAME_SIZE || dest[0] != kRunCommand) return len;
    char text[MAX_FRAME_SIZE];
    memcpy(text, &dest[1], len - 1);
    text[len - 1] = 0;
    uint8_t frame[MAX_FRAME_SIZE];
    frame[0] = kCommandReply;
    if (!_answer(text, (char*)&frame[1], sizeof(frame) - 1)) return len;
    _app->writeFrame(frame, 1 + strlen((char*)&frame[1]));
    return 0;
  }

private:
  static const uint8_t kRunCommand = 66, kCommandReply = 29;  // As in MeshCore's MyMesh.cpp.
  BaseSerialInterface* _app = NULL;
  Answer _answer = NULL;
};

class LiteMesh : public lite::SmartCompanion<MyMesh> {
public:
  LiteMesh(mesh::Radio& radio, mesh::RNG& rng, mesh::RTCClock& rtc, SimpleMeshTables& tables, DataStore& store)
      : lite::SmartCompanion<MyMesh>(lite::Settings(), radio, rng, rtc, tables, store), _files(store) { _self = this; }

  void begin() {
    MyMesh::begin();
    File file = _files.openRead(kFile);
    if (file) {
      int saved = file.read();
      if (saved >= 0) _switches.load((uint8_t)saved);
      file.close();
    }
    apply();
  }

  void startInterface(BaseSerialInterface& app) {
    _interface.begin(app, answer);
    MyMesh::startInterface(_interface);
  }

  void loop() {
    MyMesh::loop();
    checkLimit();
#ifdef P_LORA_TX_LED
    lite::DoubleFlash::Light light = _flash.next(millis(), !_radio->isInRecvMode());
    if (light != lite::DoubleFlash::LEAVE) digitalWrite(P_LORA_TX_LED, light == lite::DoubleFlash::ON ? HIGH : LOW);
#endif
  }

  // Some boards sleep when there is nothing to do, which would leave the light on.
  bool hasPendingWork() const { return _flash.active() || MyMesh::hasPendingWork(); }

protected:
  void acted() override {
#ifdef P_LORA_TX_LED
    _flash.start(millis());
#endif
  }
  bool packetArriving() const override { return radio_driver.isReceivingPacket(); }

private:
  static constexpr const char* kFile = "/lite";

  static bool answer(const char* text, char* reply, size_t size) {
    LiteMesh& m = *_self;
    uint8_t before = m._switches.saved();
    if (!lite::command(text, m._switches, m.counts.paths_learnt, m.counts.paths_dropped, reply, size)) return false;
    if (m._switches.saved() == before) return true;
    m.apply();
    File file = m.openToWrite();
    bool kept = file && file.write(m._switches.saved()) == 1;
    if (file) file.close();
    if (!kept) snprintf(reply, size, "Done, but it could not be saved for after a restart");
    return true;
  }

  File openToWrite() {
    FILESYSTEM* fs = _files.getPrimaryFS();
#ifdef NRF52_PLATFORM
    fs->remove(kFile);  // Opening to write adds to the end on this chip.
    return fs->open(kFile, FILE_O_WRITE);
#else
    return fs->open(kFile, "w");
#endif
  }

  void apply() {
    smart.known_path = _switches.path;
    smart.check_channel = _switches.channel;
    smart.airtime_factor = _switches.limit ? lite::Settings().airtime_factor : 0;
  }

  static LiteMesh* _self;
  DataStore& _files;
  lite::Switches _switches;
  LiteInterface _interface;
  lite::DoubleFlash _flash;
};
LiteMesh* LiteMesh::_self = NULL;

#define MyMesh LiteMesh
#include "../companion_radio/main.cpp"
