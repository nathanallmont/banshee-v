// A simulated mesh. Every node runs MeshCore's own routing, queueing and companion code; only the
// radio, the clock and the people are made up. Prints one line of JSON.
#include <algorithm>
#include <map>
#include <memory>
#include <random>
#include <set>
#include <string>
#include <vector>

#include <Arduino.h>
#include <helpers/RoutingPolicy.h>
#include <helpers/SimpleMeshTables.h>
#include <helpers/StaticPoolPacketManager.h>

#include "SmartCompanion.h"

static const int kTick = 4;              // Milliseconds: about one LoRa symbol at these settings.
static const double kSymbol = 4.096;     // SF8 at 62.5 kHz, MeshCore's default for Europe.
static const double kFloorDb = -10.0;    // SF8 can't be heard below this.
static const double kCaptureDb = 6.0;    // A packet survives another only if this much stronger.
static const int kDetect = 16;           // A radio notices a packet about 4 symbols in.
static const int kPreamble = 131;        // 32 symbols.

static uint32_t g_now = 1000;

static uint32_t airtime(int len) {
  double bits = 8.0 * len - 4 * 8 + 28 + 16;
  double symbols = 8 + std::max(std::ceil(bits / (4 * 8)) * 8, 0.0);  // Coding rate 4/8.
  return (uint32_t)std::ceil((32 + 4.25 + symbols) * kSymbol);
}

struct Clock : mesh::MillisecondClock {
  unsigned long getMillis() override { return g_now; }
};
struct Rtc : mesh::RTCClock {
  uint32_t getCurrentTime() override { return 1800000000u + g_now / 1000; }
  void setCurrentTime(uint32_t) override {}
};
struct Rng : mesh::RNG {
  std::mt19937 gen;
  explicit Rng(uint32_t seed) : gen(seed) {}
  void random(uint8_t* dest, size_t sz) override {
    for (size_t i = 0; i < sz; i++) dest[i] = (uint8_t)(gen() >> 7);
  }
};

struct SimRadio;
struct Sending { SimRadio* from; uint32_t start, end; std::vector<uint8_t> bytes; };

struct Air {
  std::vector<SimRadio*> radios;
  std::vector<std::vector<float>> snr;  // [from][to]
  std::vector<std::shared_ptr<Sending>> now;
  std::mt19937 gen;
  uint64_t sent_ms = 0, packets = 0, collided = 0;
  void send(SimRadio* from, const uint8_t* bytes, int len);
  void step();
};

struct SimRadio : mesh::Radio {
  Air& air;
  int id;
  std::shared_ptr<Sending> mine, hearing;
  float hearing_db = 0, last_db = 0;
  bool spoilt = false, cad = false;
  std::vector<uint8_t> arrived;
  uint64_t sent_ms = 0;
  SimRadio(Air& a, int i) : air(a), id(i) {}

  int recvRaw(uint8_t* bytes, int sz) override {
    int n = std::min(sz, (int)arrived.size());
    if (n > 0) memcpy(bytes, arrived.data(), n);
    arrived.clear();
    return n;
  }
  uint32_t getEstAirtimeFor(int len) override { return airtime(len); }
  float packetScore(float snr, int len) override {
    if (snr < kFloorDb) return 0;
    return std::max(0.0, std::min(1.0, (snr - kFloorDb) / 10.0 * (1 - len / 256.0)));
  }
  bool startSendRaw(const uint8_t* bytes, int len) override { air.send(this, bytes, len); return true; }
  bool isSendComplete() override { return mine && g_now >= mine->end; }
  void onSendFinished() override { mine.reset(); }
  void setCADEnabled(bool on) override { cad = on; }
  bool isInRecvMode() const override { return !mine; }
  float getLastSNR() const override { return last_db; }
  // Stock: only a packet this radio locked on to. With the channel check, any it can hear.
  bool isReceiving() override {
    if (hearing && g_now >= hearing->start + kDetect) return true;
    if (!cad) return false;
    for (auto& s : air.now) {
      if (s->from != this && g_now >= s->start + kDetect && g_now < s->end &&
          air.snr[s->from->id][id] >= kFloorDb) return true;
    }
    return false;
  }
};

void Air::send(SimRadio* from, const uint8_t* bytes, int len) {
  auto s = std::make_shared<Sending>();
  s->from = from;
  s->start = g_now;
  s->end = g_now + airtime(len);
  s->bytes.assign(bytes, bytes + len);
  from->mine = s;
  from->hearing.reset();  // A radio can't hear while it sends.
  from->sent_ms += s->end - s->start;
  sent_ms += s->end - s->start;
  packets++;
  std::normal_distribution<float> fade(0, 1.5f);
  for (SimRadio* r : radios) {
    if (r == from) continue;
    float db = snr[from->id][r->id] + fade(gen);
    if (db < kFloorDb || r->mine) continue;
    if (r->hearing) {
      bool early = g_now < r->hearing->start + kPreamble;
      if (db > r->hearing_db + kCaptureDb) {
        if (early) { r->hearing = s; r->hearing_db = db; r->spoilt = false; } else r->spoilt = true;
      } else if (db > r->hearing_db - kCaptureDb) {
        r->spoilt = true;
      }
      continue;
    }
    r->hearing = s;
    r->hearing_db = db;
    r->spoilt = false;
    for (auto& o : now) {  // Something already on the air can spoil it.
      if (o->from != r && g_now < o->end && snr[o->from->id][r->id] > db - kCaptureDb &&
          snr[o->from->id][r->id] >= kFloorDb) r->spoilt = true;
    }
  }
  now.push_back(s);
}

void Air::step() {
  for (SimRadio* r : radios) {
    if (!r->hearing || g_now < r->hearing->end) continue;
    if (r->spoilt) {
      collided++;
    } else {
      r->arrived = r->hearing->bytes;
      r->last_db = r->hearing_db;
    }
    r->hearing.reset();
  }
  now.erase(std::remove_if(now.begin(), now.end(), [](const std::shared_ptr<Sending>& s) { return g_now >= s->end; }),
            now.end());
}

struct Node {
  virtual ~Node() {}
  virtual void tick() = 0;
  virtual void advert() = 0;
};

// MeshCore's simple_repeater, with its default settings. Its own file needs a board to build, so the
// decisions that matter here are copied from it (examples/simple_repeater/MyMesh.cpp).
struct StockRepeater : mesh::Mesh, Node {
  StockRepeater(mesh::Radio& r, mesh::MillisecondClock& ms, mesh::RNG& rng, mesh::RTCClock& rtc)
      : mesh::Mesh(r, ms, rng, rtc, *new StaticPoolPacketManager(32), *new SimpleMeshTables()) {}
  float getAirtimeBudgetFactor() const override { return 1.0f; }
  int calcRxDelay(float, uint32_t) const override { return 0; }
  bool allowPacketForward(const mesh::Packet* p) override {
    if (!p->isRouteFlood()) return true;
    if (mesh::isFloodHopLimitExceeded(p, 64, 64, 8)) return false;
    static const uint8_t most[] = {0, 4, 2, 1};
    int n = 0;
    for (int i = 0; i < p->getPathHashCount(); i++) {
      if (self_id.isHashMatch(&p->path[i * p->getPathHashSize()], p->getPathHashSize())) n++;
    }
    return n < most[p->getPathHashSize()];
  }
  uint32_t getRetransmitDelay(const mesh::Packet* p) override {
    uint32_t t = _radio->getEstAirtimeFor(p->getPathByteLen() + p->payload_len + 2) * 0.5f;
    return getRNG()->nextInt(0, 5 * t + 1);
  }
  uint32_t getDirectRetransmitDelay(const mesh::Packet* p) override {
    uint32_t t = _radio->getEstAirtimeFor(p->getPathByteLen() + p->payload_len + 2) * 0.3f;
    return getRNG()->nextInt(0, 5 * t + 1);
  }
  void tick() override { mesh::Mesh::loop(); }
  void advert() override {
    AdvertDataBuilder b(ADV_TYPE_REPEATER, "Repeater");
    uint8_t data[MAX_ADVERT_DATA_SIZE];
    uint8_t n = b.encodeTo(data);
    if (auto* p = createAdvert(self_id, data, n)) sendFlood(p);
  }
};

struct Results {
  int channel_wanted = 0, channel_got = 0, direct_sent = 0, direct_got = 0, direct_confirmed = 0, tries = 0;
  uint64_t confirm_ms = 0;
  std::map<std::string, std::set<int>> channel_seen;
  std::set<std::string> direct_seen;
};

// MeshCore's companion, used as the phone app uses it: a message is tried up to three times, and if
// it went along a known path each time, once more to everyone.
struct StockCompanion : BaseChatMesh, Node {
  Results& results;
  int index;
  bool measured = false;
  struct Waiting { bool on = false; mesh::Identity to; std::string text; uint32_t stamp, began, until, ack; int tries = 0; bool pathed; };
  std::vector<Waiting> waiting;
  StockCompanion(Results& res, int i, mesh::Radio& r, mesh::MillisecondClock& ms, mesh::RNG& rng, mesh::RTCClock& rtc)
      : BaseChatMesh(r, ms, rng, rtc, *new StaticPoolPacketManager(16), *new SimpleMeshTables()), results(res), index(i) {
    ChannelDetails ch;
    memset(&ch, 0, sizeof(ch));
    memset(ch.channel.secret, 7, 16);
    strcpy(ch.name, "Public");
    setChannel(0, ch);
  }

  float getAirtimeBudgetFactor() const override { return 1.0f; }
  int calcRxDelay(float, uint32_t) const override { return 0; }
  void onDiscoveredContact(ContactInfo&, bool, uint8_t, const uint8_t*) override {}
  void onContactPathUpdated(const ContactInfo&) override {}
  void onCommandDataRecv(const ContactInfo&, mesh::Packet*, uint32_t, const char*) override {}
  void onCLICommandRecv(const ContactInfo&, mesh::Packet*, uint32_t, const char*, char*) override {}
  void onSignedMessageRecv(const ContactInfo&, mesh::Packet*, uint32_t, const uint8_t*, const char*) override {}
  uint32_t calcFloodTimeoutMillisFor(uint32_t t) const override { return 500 + 16.0f * t; }
  uint32_t calcDirectTimeoutMillisFor(uint32_t t, uint8_t path_len) const override {
    return 500 + (t * 6.0f + 250) * ((path_len & 63) + 1);
  }
  void onSendTimeout() override {}
  uint8_t onContactRequest(const ContactInfo&, uint32_t, const uint8_t*, uint8_t, uint8_t*) override { return 0; }
  void onContactResponse(const ContactInfo&, const uint8_t*, uint8_t) override {}
  void onChannelMessageRecv(const mesh::GroupChannel&, mesh::Packet*, uint32_t, const char* text) override {
    std::string t(text);
    auto it = results.channel_seen.find(t.substr(t.find(": ") + 2));
    if (it != results.channel_seen.end() && it->second.insert(index).second) results.channel_got++;
  }
  void onMessageRecv(const ContactInfo&, mesh::Packet*, uint32_t, const char* text) override {
    if (results.direct_seen.erase(text)) results.direct_got++;
  }
  ContactInfo* processAck(const uint8_t* data) override {
    uint32_t ack;
    memcpy(&ack, data, 4);
    for (auto& w : waiting) {
      if (!w.on || w.ack != ack) continue;
      w.on = false;
      if (w.text[0] == 'm') { results.direct_confirmed++; results.confirm_ms += g_now - w.began; }
      return lookupContactByPubKey(w.to.pub_key, PUB_KEY_SIZE);
    }
    return NULL;
  }
  void say(const std::string& text) {
    ChannelDetails ch;
    getChannel(0, ch);
    sendGroupMessage(getRTCClock()->getCurrentTimeUnique(), ch.channel, "Someone", text.c_str(), (int)text.size());
  }
  void sendPiece() {
    ChannelDetails ch;
    getChannel(0, ch);
    uint8_t data[140];
    getRNG()->random(data, sizeof(data));
    sendGroupData(ch.channel, NULL, OUT_PATH_UNKNOWN, 1, data, sizeof(data));
  }
  void tell(const mesh::Identity& to, const std::string& text) {
    Waiting w;
    w.on = true; w.to = to; w.text = text; w.began = g_now;
    w.stamp = getRTCClock()->getCurrentTimeUnique();
    attempt(w);
    waiting.push_back(w);
  }
  void attempt(Waiting& w) {
    ContactInfo* c = lookupContactByPubKey(w.to.pub_key, PUB_KEY_SIZE);
    if (!c) { w.on = false; return; }
    w.pathed = c->out_path_len != OUT_PATH_UNKNOWN;
    uint32_t wait = 0;
    sendMessage(*c, w.stamp, w.tries++, w.text.c_str(), w.ack, wait);
    w.until = g_now + wait + 250;  // The phone hears about it a moment later.
    if (w.text[0] == 'm') results.tries++;
  }
  void tick() override {
    BaseChatMesh::loop();
    for (size_t i = 0; i < waiting.size(); i++) {
      Waiting& w = waiting[i];
      if (!w.on || (int32_t)(g_now - w.until) < 0) continue;
      ContactInfo* c = lookupContactByPubKey(w.to.pub_key, PUB_KEY_SIZE);
      if (c && w.pathed && w.tries >= 3) {
        resetPathTo(*c);
        if (w.tries > 3) { w.on = false; continue; }
        attempt(w);
      } else if (w.tries >= 3) {
        w.on = false;
      } else {
        attempt(w);
      }
    }
    waiting.erase(std::remove_if(waiting.begin(), waiting.end(), [](const Waiting& w) { return !w.on; }), waiting.end());
  }
  void advert() override {
    if (auto* p = createSelfAdvert("Someone")) sendFlood(p);
  }
};

typedef lite::SmartRepeater<StockRepeater> SmartRepeater;
typedef lite::SmartCompanion<StockCompanion> SmartCompanion;

struct Place { double x, y; bool repeater; };

static std::vector<Place> layout(const std::string& name, std::mt19937& gen) {
  std::vector<Place> p;
  auto any = [&](double lo, double hi) { return std::uniform_real_distribution<double>(lo, hi)(gen); };
  auto people = [&](int n, double x, double y, double spread) {
    for (int i = 0; i < n; i++) p.push_back({x + any(-spread, spread), y + any(-spread, spread), false});
  };
  if (name == "town") {
    for (int i = 0; i < 12; i++) p.push_back({any(0, 8), any(0, 8), true});
    people(30, 4, 4, 4);
  } else if (name == "chain") {
    for (int i = 0; i < 8; i++) p.push_back({i * 7.0, any(-0.5, 0.5), true});
    for (int i = 0; i < 8; i++) people(3, i * 7.0, 0, 1.5);
  } else {  // mix: a town, and four places only one repeater reaches
    for (int i = 0; i < 8; i++) p.push_back({any(0, 6), any(0, 6), true});
    people(16, 3, 3, 3);
    const double at[4][2] = {{-7, 3}, {13, 3}, {3, -7}, {3, 13}};
    for (auto& a : at) {
      p.push_back({a[0], a[1], true});
      people(3, a[0], a[1], 1.5);
    }
  }
  return p;
}

int main(int argc, char** argv) {
  std::map<std::string, std::string> opt = {{"layout", "town"}, {"seed", "1"}, {"share", "0"}, {"people", "0"},
      {"gains", "quiet,channel,path"}, {"rate", "60"}, {"minutes", "60"}, {"warm", "60"}, {"silent", "0.25"}, {"bulk", "0"}, {"moving", "0"}, {"adverts", "1"}};
  for (int i = 1; i + 1 < argc; i += 2) opt[std::string(argv[i]).substr(2)] = argv[i + 1];
  auto num = [&](const char* k) { return atof(opt[k].c_str()); };
  auto gain = [&](const char* g) { return opt["gains"].find(g) != std::string::npos; };

  uint32_t seed = (uint32_t)num("seed");
  std::mt19937 world(seed * 7919 + 13);  // Places and traffic: the same for stock and ours.
  Air air;
  air.gen.seed(seed * 31 + 7);
  auto places = layout(opt["layout"], world);
  int count = (int)places.size();

  air.snr.assign(count, std::vector<float>(count, -99));
  std::normal_distribution<double> shadow(0, opt["layout"] == "chain" ? 1.5 : 5);
  auto link = [&](int a, int b, std::mt19937& gen) {
    double km = std::max(0.05, hypot(places[a].x - places[b].x, places[a].y - places[b].y));
    int reps = places[a].repeater + places[b].repeater;
    double db = (reps == 2 ? 25 : reps == 1 ? 10 : -5) - 35 * log10(km) + shadow(gen);
    air.snr[a][b] = air.snr[b][a] = (float)std::min(db, 15.0);
  };
  for (int a = 0; a < count; a++) for (int b = a + 1; b < count; b++) link(a, b, world);

  lite::Settings smart;
  smart.quiet_when_covered = gain("quiet");
  smart.check_channel = gain("channel");
  smart.known_path = gain("path");

  Clock clock;
  Results results;
  std::vector<std::unique_ptr<SimRadio>> radios;
  std::vector<Node*> nodes(count);
  std::vector<StockCompanion*> people;
  std::vector<SmartRepeater*> ours;
  std::vector<uint32_t> advert_at(count);
  std::vector<bool> silent(count);
  for (int i = 0; i < count; i++) {
    radios.emplace_back(new SimRadio(air, i));
    air.radios.push_back(radios.back().get());
  }
  int nth = 0;
  uint32_t warm = (uint32_t)num("warm") * 60000, run = (uint32_t)num("minutes") * 60000;
  for (int i = 0; i < count; i++) {
    Rng* rng = new Rng(seed * 1000 + i);
    Rtc* rtc = new Rtc();
    mesh::Mesh* m;
    if (places[i].repeater) {
      bool is_smart = (nth++ % 4) < num("share") * 4;
      if (is_smart) {
        auto* r = new SmartRepeater(smart, *radios[i], clock, *rng, *rtc);
        ours.push_back(r); nodes[i] = r; m = r;
      } else {
        auto* r = new StockRepeater(*radios[i], clock, *rng, *rtc);
        nodes[i] = r; m = r;
      }
    } else {
      StockCompanion* c;
      if ((i % 4) < num("people") * 4) {
        c = new SmartCompanion(smart, results, i, *radios[i], clock, *rng, *rtc);
      } else {
        c = new StockCompanion(results, i, *radios[i], clock, *rng, *rtc);
      }
      people.push_back(c); nodes[i] = c; m = c;
      silent[i] = std::uniform_real_distribution<double>(0, 1)(world) < num("silent");
    }
    m->self_id = mesh::LocalIdentity(rng);
    m->begin();
    advert_at[i] = g_now + world() % warm;
    bool adverts = std::uniform_real_distribution<double>(0, 1)(world) < num("adverts");
    if (!places[i].repeater && !adverts) advert_at[i] = 0xFFFFFFFF;
  }

  struct Message { uint32_t at; StockCompanion *from, *to; std::string text; };
  std::vector<StockCompanion*> talkers;
  for (auto* c : people) if (!silent[c->index]) talkers.push_back(c);
  std::vector<Message> messages;
  std::exponential_distribution<double> gap(num("rate") / 3600000.0);
  int serial = 0;
  // Each person talks to three friends, whose contacts they already have but with no path yet.
  std::map<int, std::vector<StockCompanion*>> friends;
  for (auto* c : talkers) {
    for (int k = 0; k < 3; k++) {
      StockCompanion* f = talkers[world() % talkers.size()];
      if (f != c) friends[c->index].push_back(f);
    }
  }
  auto befriend = [](StockCompanion* a, StockCompanion* b) {
    if (a->lookupContactByPubKey(b->self_id.pub_key, PUB_KEY_SIZE)) return;
    ContactInfo ci;
    memset((void*)&ci, 0, sizeof(ci));
    ci.id = b->self_id;
    strcpy(ci.name, "Someone");
    ci.type = ADV_TYPE_CHAT;
    ci.out_path_len = OUT_PATH_UNKNOWN;
    a->addContact(ci);
  };
  for (auto* a : talkers) {
    for (auto* b : friends[a->index]) { befriend(a, b); befriend(b, a); }
  }
  for (double t = g_now + warm + gap(world); t < g_now + warm + run; t += gap(world)) {
    Message m;
    m.at = (uint32_t)t;
    m.from = talkers[world() % talkers.size()];
    auto& mates = friends[m.from->index];
    m.to = (world() % 2 && !mates.empty()) ? mates[world() % mates.size()] : NULL;
    int len = 20 + world() % 80;
    m.text = (m.to ? "m" : "c") + std::to_string(serial++) + " ";
    m.text.resize(std::max((size_t)len, m.text.size()), 'x');
    messages.push_back(m);
  }
  if (num("bulk") > 0) {  // File traffic: packets on a data channel, in runs of ten.
    std::exponential_distribution<double> runs(num("bulk") / 10 / 3600000.0);
    for (double t = g_now + warm + runs(world); t < g_now + warm + run; t += runs(world)) {
      StockCompanion* c = talkers[world() % talkers.size()];
      for (int k = 0; k < 10; k++) messages.push_back({(uint32_t)t + k * 3000, c, NULL, "f"});
    }
    std::stable_sort(messages.begin(), messages.end(), [](const Message& a, const Message& b) { return a.at < b.at; });
  }

  uint32_t start = g_now + warm, stop = start + run + 120000;  // Two minutes for the last to arrive.
  uint64_t sent_before = 0, packets_before = 0, collided_before = 0;
  std::vector<uint64_t> node_before(count);
  size_t next = 0;
  std::mt19937 moves(seed * 101 + 3);
  const uint32_t kMove = 20 * 60000;  // People on the move turn up near somebody else this often.
  for (; g_now < stop; g_now += kTick) {
    if (g_now >= start && g_now < start + kTick) {
      sent_before = air.sent_ms; packets_before = air.packets; collided_before = air.collided;
      for (int i = 0; i < count; i++) node_before[i] = radios[i]->sent_ms;
    }
    if (g_now % kMove < kTick) {
      for (int i = 0; i < count; i++) {
        if (places[i].repeater || (i % 10) >= num("moving") * 10) continue;
        const Place& near = places[moves() % count];
        places[i].x = near.x + std::uniform_real_distribution<double>(-1, 1)(moves);
        places[i].y = near.y + std::uniform_real_distribution<double>(-1, 1)(moves);
        for (int k = 0; k < count; k++) if (k != i) link(i, k, moves);
      }
    }
    while (next < messages.size() && messages[next].at <= g_now) {
      Message& m = messages[next++];
      if (m.text[0] == 'f') {
        m.from->sendPiece();
      } else if (m.to) {
        results.direct_sent++;
        results.direct_seen.insert(m.text);
        m.from->tell(m.to->self_id, m.text);
      } else {
        results.channel_wanted += (int)people.size() - 1;
        results.channel_seen[m.text].insert(m.from->index);
        m.from->say(m.text);
      }
    }
    for (int i = 0; i < count; i++) {
      if (!silent[i] && g_now >= advert_at[i]) {
        nodes[i]->advert();
        advert_at[i] += 4 * 3600000;
      }
    }
    air.step();
    int first = (int)(g_now / kTick % count);
    for (int i = 0; i < count; i++) nodes[(first + i) % count]->tick();
  }

  uint64_t busiest = 0;
  for (int i = 0; i < count; i++) busiest = std::max(busiest, radios[i]->sent_ms - node_before[i]);
  uint64_t skipped = 0;
  for (auto* r : ours) skipped += r->counts.repeats_skipped;
  printf("{\"airtime_s\": %.1f, \"packets\": %llu, \"collided\": %llu, \"channel_wanted\": %d, \"channel_got\": %d, "
         "\"direct_sent\": %d, \"direct_got\": %d, \"direct_confirmed\": %d, \"tries\": %d, \"confirm_s\": %.1f, "
         "\"busiest_pct\": %.1f, \"skipped\": %llu}\n",
         (air.sent_ms - sent_before) / 1000.0, (unsigned long long)(air.packets - packets_before),
         (unsigned long long)(air.collided - collided_before), results.channel_wanted, results.channel_got,
         results.direct_sent, results.direct_got, results.direct_confirmed, results.tries,
         results.direct_confirmed ? results.confirm_ms / 1000.0 / results.direct_confirmed : 0.0,
         100.0 * busiest / (stop - start), (unsigned long long)skipped);
  return 0;
}
