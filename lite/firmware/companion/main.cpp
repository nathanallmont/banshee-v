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
#include "src/Heard.h"
#include "src/Mark.h"
#include "src/SmartCompanion.h"
#include "src/Switches.h"
// Our pages go into MeshCore's newer menu, the one that has icons.h. Boards with no screen may have the older one.
#if defined(DISPLAY_CLASS) && __has_include(<icons.h>)
#define LITE_PAGES
#include "Screens.h"
#endif

// The light to flash: the one MeshCore turns on while it sends, or the board's green one.
#if defined(P_LORA_TX_LED)
#define LITE_LIGHT P_LORA_TX_LED
#elif defined(LED_GREEN)
#define LITE_LIGHT LED_GREEN
#endif
#ifdef LED_STATE_ON  // On some boards LOW lights it.
#define LITE_LIT LED_STATE_ON
#else
#define LITE_LIT HIGH
#endif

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
#ifdef LITE_PAGES
    _screens.loop();
#endif
#ifdef LITE_LIGHT
    lite::DoubleFlash::Light light = _flash.next(millis(), !_radio->isInRecvMode());
    if (light != lite::DoubleFlash::LEAVE) digitalWrite(LITE_LIGHT, light == lite::DoubleFlash::ON ? LITE_LIT : !LITE_LIT);
#endif
  }

  // Some boards sleep when there is nothing to do, which would leave the light on.
  bool hasPendingWork() const { return _flash.active() || MyMesh::hasPendingWork(); }

protected:
  void acted() override {
#ifdef LITE_LIGHT
    _flash.start(millis());
#endif
  }
  bool packetArriving() const override { return radio_driver.isReceivingPacket(); }

  void onAdvertRecv(mesh::Packet* p, const mesh::Identity& id, uint32_t stamp, const uint8_t* data,
                    size_t len) override {
    AdvertDataParser advert(data, len);
    if (advert.isValid() && advert.hasName() && advert.getFeat2() == lite::kMark) {
      _heard.add(id.pub_key, advert.getName(), millis(), (int)p->getSNR(), p->getPathHashCount());
    }
    lite::SmartCompanion<MyMesh>::onAdvertRecv(p, id, stamp, data, len);
  }

private:
  static constexpr const char* kFile = "/lite";

  static bool answer(const char* text, char* reply, size_t size) {
    LiteMesh& m = *_self;
    uint8_t before = m._switches.saved();
    if (!lite::command(text, m._switches, m.counts.paths_learnt, m.counts.paths_dropped, reply, size)) return false;
    if (m._switches.saved() == before) return true;
    m.apply();
    if (!m.save()) snprintf(reply, size, "Done, but it could not be saved for after a restart");
    return true;
  }

#ifdef LITE_PAGES
  // From the Settings page, in the order it lists them.
  static void change(int saving) {
    LiteMesh& m = *_self;
    bool* each[lite::Menu::kRows] = {&m._switches.path, &m._switches.channel, &m._switches.limit};
    *each[saving] = !*each[saving];
    m.apply();
    if (!m.save()) ui_task.showAlert("Could not save it", 1500);
  }
#endif

  bool save() {
    File file = openToWrite();
    bool kept = file && file.write(_switches.saved()) == 1;
    if (file) file.close();
    return kept;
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
  lite::Heard _heard;
#ifdef LITE_PAGES
  LiteScreens _screens{counts, _switches, _heard, change};
#endif
};
LiteMesh* LiteMesh::_self = NULL;

#define MyMesh LiteMesh
#include "../companion_radio/main.cpp"
