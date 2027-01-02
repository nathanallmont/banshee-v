// Plays studio-online.js against a stand-in engine, and prints what the engine was asked and what came back.
import { readFileSync } from "node:fs";

const code = readFileSync(new URL("../online/studio-online.js", import.meta.url), "utf8");
const asked = [];
let engine;
globalThis.document = { currentScript: { src: "http://localhost/studio-online.js" } };
globalThis.Worker = class {
  constructor() {
    engine = this;
  }
  postMessage({ what }) {
    asked.push(what);
    setTimeout(() => this.onmessage({ data: { text: JSON.stringify({ ok: true, what }) } }), 5);
  }
  terminate() {}
};
globalThis.window = { BOT_STUDIO_PAGE: { version: "1", pyodide: "1" } };
globalThis.studio = new EventTarget();
globalThis.buttons = () => {};
globalThis.page = {};
const answers = [];
const ask = async (what) => answers.push([what, (await window.botStudioOnline.ask(what, {})).what]);
globalThis.check = () => void ask("check"); // As studio.js does, as soon as the engine is ready.
(0, eval)(code);
engine.onmessage({ data: { state: "ready" } });
await Promise.all([ask("names"), ask("file")]);
await new Promise((done) => setTimeout(done, 30));
console.log(JSON.stringify({ asked, answers }));
process.exit();
