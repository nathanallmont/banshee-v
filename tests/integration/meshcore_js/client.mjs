// Acts as a meshcore.js client over TCP and prints what it saw as one JSON line.
// Usage: node client.mjs <port>; the test makes the companion hear an advert once "ready" is printed.
import { TCPConnection } from "@liamcottle/meshcore.js";

const port = Number(process.argv[2]);
const conn = new TCPConnection("127.0.0.1", port);
const within = (promise, ms, what) =>
  Promise.race([promise, new Promise((_, reject) => setTimeout(() => reject(new Error(`${what} timed out`)), ms))]);

const ready = new Promise((resolve) => conn.once("connected", resolve));
await conn.connect();
await within(ready, 10_000, "connect");
const info = await within(conn.deviceQuery(3), 5_000, "device query");
const self = await within(conn.getSelfInfo(), 5_000, "self info");
const before = await within(conn.getContacts(), 5_000, "contacts");
const channels = await within(conn.getChannels(), 10_000, "channels");
const waiting = await within(conn.syncNextMessage(), 5_000, "message sync");
// Every packet heard, with its signal (LogRxData, 0x88).
const rxLog = new Promise((resolve) => conn.on(0x88, (rx) => resolve({ snr: rx.lastSnr, rssi: rx.lastRssi, bytes: rx.raw.length })));
const advert = new Promise((resolve) => {
  conn.on(0x80, () => resolve("advert"));
  conn.on(0x8a, () => resolve("new advert"));
});
process.stdout.write("ready\n");
const push = await within(advert, 10_000, "advert push");
const heard = await within(rxLog, 10_000, "packet log push");
const after = await within(conn.getContacts(), 5_000, "contacts after advert");
process.stdout.write(
  JSON.stringify({
    maxContacts: info.reserved?.[0] ?? null,
    model: info.manufacturerModel,
    name: self.name,
    publicKey: Buffer.from(self.publicKey).toString("hex"),
    radio: { freq: self.radioFreq, bw: self.radioBw, sf: self.radioSf, cr: self.radioCr, txPower: self.txPower },
    contactsBefore: before.map((c) => c.advName),
    channels: channels.filter((c) => c.name).map((c) => c.name),
    messageWaiting: waiting ?? null,
    push,
    rxLog: heard,
    contactsAfter: after.map((c) => c.advName),
    // The heard advert as the app reads it (item 12: a marked advert reads as before).
    visitor: after
      .filter((c) => c.advName === "Visitor")
      .map((c) => ({ type: c.type, lat: c.advLat, lon: c.advLon, publicKey: Buffer.from(c.publicKey).toString("hex") }))[0] ?? null,
  }) + "\n",
);
await conn.close();
process.exit(0);
