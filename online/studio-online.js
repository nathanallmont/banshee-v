// Bot Studio with no banshee-v behind it: it runs in the visitor's browser, and nothing they
// make leaves it. Loaded before studio.js, which asks here instead of asking banshee-v.
"use strict";

window.botStudioOnline = (() => {
  const LONGEST_MS = 5000; // One question; then the engine is stopped and started afresh.
  const SLOW_MS = 20000;
  const GET = "https://high-charity.online/banshee-v";
  const given = window.BOT_STUDIO_PAGE; // From page.js, which the build writes.
  const source = new URL("studio-worker.js", document.currentScript.src);
  source.searchParams.set("v", given.version);
  source.searchParams.set("pyodide", given.pyodide);

  let worker;
  let state = "loading";
  let slow = false;
  let slowly;
  let waiting = []; // Asked, not answered yet.
  let asked = false; // The first of them is with the engine, which takes one at a time.
  let late;
  const NOT_LOADED = "Try it could not load. Your blocks are safe: check your connection.";

  function turn(to) {
    state = to;
    slow = false;
    asked = false;
    clearTimeout(slowly);
    clearTimeout(late);
    if (state === "loading")
      slowly = setTimeout(() => {
        slow = true;
        buttons();
      }, SLOW_MS);
    if (state === "failed")
      for (const one of waiting.splice(0)) one.done({ ok: false, message: NOT_LOADED });
    if (typeof page === "undefined" || !page) return; // studio.js asks when it is up.
    buttons();
    if (state === "ready") check();
  }

  function start() {
    worker?.terminate();
    turn("loading");
    try {
      worker = new Worker(source, { type: "module" });
    } catch {
      return turn("failed");
    }
    worker.onerror = () => turn("failed");
    worker.onmessage = ({ data }) => {
      if (data.state) turn(data.state);
      else {
        clearTimeout(late);
        asked = false;
        waiting.shift().done(JSON.parse(data.text));
      }
      next();
    };
  }

  function next() {
    if (asked || state !== "ready" || !waiting.length) return;
    asked = true;
    const { what, text } = waiting[0];
    late = setTimeout(() => {
      waiting.shift().done({ ok: false, message: "That took too long, so it was stopped." });
      start();
    }, LONGEST_MS);
    worker.postMessage({ what, text });
  }

  const tell = (did) => studio.dispatchEvent(new CustomEvent("bot-studio", { detail: did }));

  async function ask(what, body) {
    // What is missing is looked for again as soon as the engine is ready.
    if (what === "check" && state !== "ready") return { ok: false, unready: true };
    if (state === "failed") start();
    const wait = what === "try" && state !== "ready" ? bubble("ran note", "Getting ready…") : null;
    const answer = await new Promise((done) => {
      waiting.push({ what, text: JSON.stringify(body), done });
      next();
    });
    wait?.remove();
    if (answer.ok && (what === "try" || what === "file")) tell(what === "try" ? "try" : "save");
    return answer;
  }

  // How the engine is doing, in the line under the buttons; false when there is nothing to say.
  function status(line) {
    if (state === "ready") return false;
    const again = el("button", { type: "button", class: "link", onclick: start }, "Try again");
    if (state === "failed") line.append(`${NOT_LOADED} `, again);
    else if (slow) line.append("Still getting Try it ready. Keep building. ", again);
    else line.append("Getting Try it ready…");
    return true;
  }

  // Nobody is known here, so a person is a name to try the bot with. The name makes the key.
  function person(block) {
    return textBox(block, "name", "someone", {
      set: (name) => {
        block.name = shorten(name, 32).trim();
        block.who = [...new TextEncoder().encode(block.name)]
          .map((byte) => byte.toString(16).padStart(2, "0"))
          .join("")
          .padEnd(block.name ? 64 : 0, "0");
      },
    });
  }

  function launch() {
    const box = $("launch");
    const step = (title, text, button) =>
      el("li", {}, el("div", {}, el("strong", {}, title), el("p", {}, text)), button);
    box.setAttribute("aria-label", "Run it");
    box.replaceChildren(
      el("h2", {}, `Run ${botName() || "your bot"} on your own mesh`),
      el(
        "ol",
        { class: "steps" },
        step(
          "Save your bot",
          "It's one small file, yours to keep or share.",
          el("button", { type: "button", class: "pill", onclick: () => $("to-file").click() }, "Save to file"),
        ),
        step(
          "Open it in banshee-v",
          "In its Bot Studio, press Open a file, then Go live.",
          el("a", { class: "pill go", href: GET }, "Get banshee-v"),
        ),
      ),
      el(
        "div",
        { class: "acts" },
        el("button", { type: "button", class: "pill", onclick: () => (box.hidden = true) }, "Keep building"),
      ),
    );
    box.hidden = false;
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    box.querySelector("button").focus({ preventScroll: true });
    tell("run");
  }

  start();
  return { page: given, ask, status, person, launch };
})();
