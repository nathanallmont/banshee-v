// Bot Studio (item 41). The blocks are data: names and texts are only ever set as text, and
// banshee-v itself checks and runs them, here in Try it and on the air.
"use strict";

const $ = (id) => document.getElementById(id);
const studio = $("studio");
const ONLINE = window.botStudioOnline; // Only on a page with no banshee-v behind it (online/).
const BOT = (!ONLINE && new URLSearchParams(location.search).get("bot")) || "";
const DRAFT = `bot-draft:${BOT}`;
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const MAX_UNDO = 50;

// What each block is called, how it starts, and what it reads like.
const WHENS = {
  message: { chip: "Someone messages me", make: {} },
  channel: { chip: "A word on a channel", make: { channel: "", word: "" } },
  time: { chip: "At a set time", make: { at: "19:00", days: [] } },
  every: { chip: "Every so often", make: { minutes: 60 } },
  heard: { chip: "A node is heard", make: {} },
};
const IFS = {
  text: { chip: "The message says", make: { how: "is", text: "" } },
  from: { chip: "It's from", make: { who: "", name: "" } },
  hours: { chip: "Time of day", make: { from: "09:00", to: "17:00", days: [] } },
  listed: { chip: "They're on a list", make: { list: "", has: true } },
};
const DOS = {
  reply: { chip: "Reply", make: { text: [] } },
  post: { chip: "Post to a channel", make: { channel: "", text: [] } },
  send: { chip: "Message someone", make: { who: "", name: "", text: [] } },
  add: { chip: "Add to a list", make: { list: "" } },
  remove: { chip: "Remove from a list", make: { list: "" } },
  empty: { chip: "Empty a list", make: { list: "" } },
  count: { chip: "Count", make: { counter: "", by: 1 } },
  wait: { chip: "Wait", make: { seconds: 10 } },
};
const KINDS = { when: WHENS, if: IFS, do: DOS };
const TITLES = { when: "When", if: "If", do: "Do" };
const PERSON = ["message", "channel", "heard"]; // A person started the rule.
const TEXT = ["message", "channel"]; // There is a message to look at.
const SAY_KINDS = [
  ["message", "Message it"],
  ["channel", "Say it on a channel"],
  ["heard", "Be heard nearby"],
];

let page; // What banshee-v told us about this bot.
let rules = [];
let problems = [];
let target = 0; // The rule a tapped block goes into.
let undo = [];
let chat = "";
let dirty = false;
let unkept = false; // The browser refused to keep the draft.
let noticing = 0; // The timer of a message being shown.

// Small helpers.

function el(tag, attrs = {}, ...children) {
  const made = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value === false || value === undefined || value === null) continue;
    if (name.startsWith("on")) made.addEventListener(name.slice(2), value);
    else if (name === "class") made.className = value;
    else if (name === "value") made.value = value;
    else made.setAttribute(name, value === true ? "" : value);
  }
  made.append(...children.filter((child) => child !== null && child !== undefined));
  return made;
}
const copy = (value) => JSON.parse(JSON.stringify(value));
const bytes = (text) => new TextEncoder().encode(text).length;
const design = () => ({ bot: 1, rules });
const botName = () => $("bot-name").value.trim();
const say = (text) => ($("said").textContent = text);

async function ask(what, body) {
  if (ONLINE) return ONLINE.ask(what, body);
  const answer = await fetch(`/studio/${what}`, {
    method: "POST",
    headers: { "X-CSRF": studio.dataset.csrf, "Content-Type": "application/json" },
    body: JSON.stringify(body),
    credentials: "same-origin",
  });
  // Signed out meanwhile: the draft is kept in this browser, so nothing is lost.
  if (answer.status === 401 || answer.status === 403) location.reload();
  if (!answer.headers.get("Content-Type")?.startsWith("application/json"))
    return { ok: false, message: "That did not work; reload and try again." };
  return answer.json();
}
const noAnswer = () => ({ ok: false, message: "No answer from banshee-v. Try again." });

// Changing the bot.

function remember() {
  undo.push(copy(rules));
  if (undo.length > MAX_UNDO) undo.shift();
  $("undo").disabled = false;
}

// A change of shape: the blocks are drawn again. Typing changes the data alone.
function change(act, focus) {
  remember();
  const first = !rules.length;
  act();
  if (first && rules.length) toggleStarts(false);
  draw();
  changed();
  if (focus) focusOn(focus);
}

let checking;
function changed() {
  dirty = JSON.stringify(rules) !== JSON.stringify(page.design?.rules ?? []);
  keepDraft();
  clearTimeout(checking);
  checking = setTimeout(check, 250);
  buttons();
  names();
}

function keepDraft() {
  try {
    if (!dirty && (BOT || !botName())) localStorage.removeItem(DRAFT);
    else
      localStorage.setItem(
        DRAFT,
        JSON.stringify({ version: page.version, name: botName(), rules }),
      );
    unkept = false;
  } catch {
    // No room, or not allowed: the page still works, but a reload starts again.
    if (!unkept && rules.length)
      notice("This browser will not keep your bot. Save it to a file before you leave.", false);
    unkept = true;
  }
}
// One draft is kept for each bot, so two windows on the same one would undo each other.
window.addEventListener("storage", ({ key, newValue }) => {
  if (key === DRAFT && newValue && rules.length)
    notice("This bot is open in another window too, and the last change wins. Save this one to a file.", false);
});

let checked = 0;
async function check() {
  const mine = ++checked;
  const body = { design: design(), node_name: botName(), name: BOT };
  const answer = await ask("check", body).catch(noAnswer);
  if (mine !== checked || answer.unready) return; // A newer check is on its way.
  problems = answer.ok ? answer.problems : [{ where: "rules", says: answer.message }];
  if (!botName()) problems.push({ where: "name", says: "Give your bot a name." });
  mark();
  buttons();
}

// AC3: what is missing is said on its block.
function mark() {
  for (const old of document.querySelectorAll(".missing")) old.remove();
  for (const block of document.querySelectorAll(".bad")) block.classList.remove("bad");
  for (const { where, says, later } of problems) {
    const at = document.querySelector(`[data-at="${CSS.escape(where)}"]`);
    if (!at) continue;
    if (!later) at.classList.add("bad");
    at.append(el("p", { class: later ? "missing later" : "missing" }, says));
  }
  $("bot-name").classList.toggle(
    "blank",
    problems.some((p) => p.where === "name"),
  );
}

function buttons() {
  const missing = problems.filter((problem) => !problem.later);
  const ready = missing.length === 0;
  const live = BOT && page.running;
  $("go").textContent = ONLINE ? "Run it" : live ? "Save changes" : "Go live";
  $("go").disabled = ONLINE ? !rules.length : !ready || (live && !dirty) || (!BOT && page.full);
  $("save").hidden = !BOT || page.running;
  $("save").disabled = !dirty;
  $("to-file").disabled = !rules.length;
  $("back").hidden = !page.previous || dirty;
  if (noticing) return; // What is being said stays up long enough to read.
  const todo = $("todo");
  todo.replaceChildren();
  if (ONLINE?.status(todo)) return;
  if (!BOT && page.full) {
    todo.append("You have 10 bots, the most there can be. Remove one to make another.");
  } else if (missing.length) {
    const count = missing.length;
    todo.append(
      el(
        "button",
        { type: "button", class: "link", onclick: () => jump(missing[0]) },
        `${count} ${count === 1 ? "thing" : "things"} to fill in`,
      ),
    );
  } else if (BOT) {
    todo.append(page.running ? "On the air" : "Switched off");
    if (dirty) todo.append(" · not saved yet");
  } else todo.append(ONLINE ? "Ready to run" : "Ready to go live");
}

function jump(problem) {
  show("build");
  const at =
    problem.where === "name"
      ? $("bot-name")
      : document.querySelector(`[data-at="${CSS.escape(problem.where)}"]`) || $("palette");
  at.scrollIntoView({ behavior: "smooth", block: "center" });
  const field = at.matches("input") ? at : at.querySelector("input, select, [contenteditable]");
  field?.focus({ preventScroll: true });
}

// The lists, counters and channels in use, offered as you type.
function names() {
  const found = { list: new Set(), counter: new Set(), channel: new Set(page.channels) };
  const look = (block) => {
    for (const kind of Object.keys(found)) if (block[kind]) found[kind].add(block[kind]);
    if (Array.isArray(block.text)) block.text.forEach((part) => part.fill && look(part));
  };
  found.channel.add("Public");
  for (const rule of rules)
    for (const block of [rule.when, ...(rule.if || []), ...rule.do, ...(rule.otherwise || [])])
      look(block);
  for (const kind of Object.keys(found))
    $(`known-${kind}s`).replaceChildren(
      ...[...found[kind]].sort().map((name) => el("option", { value: name })),
    );
  return found;
}

// The fields inside a block.

// One undo step for a run of typing in one field.
function typing(field, set) {
  let before;
  field.addEventListener("focus", () => (before = copy(rules)));
  field.addEventListener("input", () => {
    if (before) {
      undo.push(before);
      if (undo.length > MAX_UNDO) undo.shift();
      $("undo").disabled = false;
      before = null;
    }
    set(field);
    changed();
  });
  return field;
}

function textBox(block, key, label, more = {}) {
  const field = el("input", {
    class: "f",
    value: block[key],
    "aria-label": label,
    placeholder: label,
    autocomplete: "off",
    maxlength: more.maxlength ?? 32,
    list: more.list,
  });
  const spare = more.list ? 6 : 3; // The arrow that offers known names takes room.
  const fit = () =>
    (field.style.width = `${Math.min(26, Math.max(7, (field.value || label).length + spare))}ch`);
  fit();
  // A list's or channel's name is kept without spaces round it, as banshee-v asks.
  return typing(field, () => {
    if (more.set) more.set(field.value);
    else block[key] = more.keep ? field.value : field.value.trim();
    fit();
  });
}

function number(block, key, label, min, max) {
  const field = el("input", {
    class: "f num",
    type: "number",
    inputmode: "numeric",
    min,
    max,
    value: block[key],
    "aria-label": label,
  });
  field.addEventListener("change", () => (field.value = block[key]));
  return typing(field, () => {
    const value = Math.round(Number(field.value));
    block[key] = Math.min(max, Math.max(min, Number.isFinite(value) ? value : min));
  });
}

function pick(value, options, label, set) {
  const field = el(
    "select",
    { class: "f", "aria-label": label },
    ...options.map(([key, text]) => el("option", { value: key }, text)),
  );
  field.value = value;
  field.addEventListener("change", () => change(() => set(field.value)));
  return field;
}

function clock(block, key, label) {
  const field = el("input", {
    class: "f",
    type: "time",
    value: block[key],
    "aria-label": label,
  });
  return typing(field, () => {
    if (field.value) block[key] = field.value.slice(0, 5);
  });
}

function days(block) {
  const box = el("span", { class: "days", role: "group", "aria-label": "Days; none is every day" });
  DAYS.forEach((name, day) => {
    const on = block.days.includes(day);
    const button = el("button", { type: "button", "aria-pressed": String(on) }, name);
    button.addEventListener("click", () => {
      remember();
      const now = !block.days.includes(day);
      block.days = now ? [...block.days, day].sort() : block.days.filter((d) => d !== day);
      button.setAttribute("aria-pressed", String(now));
      changed();
    });
    box.append(button);
  });
  return box;
}

function person(block) {
  if (ONLINE) return ONLINE.person(block);
  const known = new Map(page.people.map((p) => [p.key, p.name]));
  if (block.who && !known.has(block.who)) known.set(block.who, block.name || block.who.slice(0, 8));
  const options = [["", "choose who"], ...known].map(([key, name]) => [key, name]);
  return pick(block.who, options, "Who", (key) => {
    block.who = key;
    // The bot's file holds a name of at most 32 bytes.
    block.name = key ? shorten((known.get(key) || "").trim(), 32) : "";
  });
}

function shorten(text, most) {
  let kept = "";
  for (const ch of text) {
    if (bytes(kept + ch) > most) break;
    kept += ch;
  }
  return kept.trim();
}

// A message: words, with fill-ins as pills that cannot be half deleted or typed by hand.
const FILLS = {
  name: "name",
  message: "message",
  rest: "rest of it",
  signal: "signal",
  time: "time",
  date: "date",
};
const fillLabel = (part) => FILLS[part.fill] || part[part.fill];

function pill(part) {
  const made = el("span", { class: "pill-in", contenteditable: "false" }, fillLabel(part));
  made.dataset.fill = JSON.stringify(part);
  return made;
}

function readMessage(box) {
  const parts = [];
  const words = (text) => {
    const clean = text.replace(/[\u00a0\r\n\t]/g, " ").replace(/[\u200b\ufeff]/g, "");
    if (!clean) return;
    if (typeof parts.at(-1) === "string") parts[parts.length - 1] += clean;
    else parts.push(clean);
  };
  const walk = (node) => {
    for (const child of node.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) words(child.data);
      else if (child.dataset?.fill) parts.push(JSON.parse(child.dataset.fill));
      else walk(child);
    }
  };
  walk(box);
  return parts;
}

function message(block, when) {
  const box = el("div", {
    class: "f words",
    contenteditable: "true",
    role: "textbox",
    "aria-label": "What to say",
    "data-placeholder": "Type what to say",
    spellcheck: "true",
  });
  box.append(...block.text.map((part) => (typeof part === "string" ? part : pill(part))));
  const room = el("span", { class: "room" });
  const onChannel = block.block === "post" || (block.block === "reply" && when === "channel");
  const count = () => {
    const typed = block.text.filter((part) => typeof part === "string").join("");
    const most = 160 - (onChannel ? bytes(`${botName()}: `) : 0);
    const fills = block.text.some((part) => typeof part !== "string");
    room.textContent = `${bytes(typed)} of ${most}${fills ? " + fill-ins" : ""}`;
    room.classList.toggle("over", bytes(typed) > most);
    box.classList.toggle("blank", block.text.length === 0);
  };
  count();
  box.recount = count;
  typing(box, () => {
    block.text = readMessage(box);
    count();
  });
  box.addEventListener("keydown", (event) => {
    if (event.key === "Enter") event.preventDefault(); // One message is one line.
  });
  // Only plain words come in, whatever was copied.
  const insert = (text) => {
    const selection = getSelection();
    if (!selection.rangeCount || !box.contains(selection.anchorNode)) return;
    const range = selection.getRangeAt(0);
    range.deleteContents();
    const node = document.createTextNode(text.replace(/\s+/g, " "));
    range.insertNode(node);
    range.setStartAfter(node);
    range.collapse(true);
    selection.removeAllRanges();
    selection.addRange(range);
    box.dispatchEvent(new Event("input"));
  };
  box.addEventListener("paste", (event) => {
    event.preventDefault();
    insert(event.clipboardData.getData("text/plain"));
  });
  box.addEventListener("drop", (event) => event.preventDefault());

  let caret = null;
  box.addEventListener("blur", () => {
    const selection = getSelection();
    if (selection.rangeCount && box.contains(selection.anchorNode))
      caret = selection.getRangeAt(0).cloneRange();
  });
  const menu = el("div", { class: "fills", hidden: true, role: "menu" });
  const open = el(
    "button",
    { type: "button", class: "plus", "aria-haspopup": "menu", "aria-expanded": "false" },
    "+ fill-in",
  );
  const close = () => {
    menu.hidden = true;
    open.setAttribute("aria-expanded", "false");
  };
  const put = (part) => {
    close();
    remember();
    const made = pill(part);
    if (caret && box.contains(caret.startContainer)) {
      caret.deleteContents();
      caret.insertNode(made);
    } else box.append(made);
    block.text = readMessage(box);
    count();
    box.focus();
    const after = document.createRange();
    after.setStartAfter(made);
    after.collapse(true);
    getSelection().removeAllRanges();
    getSelection().addRange(after);
    changed();
  };
  open.addEventListener("click", () => {
    if (!menu.hidden) return close();
    const known = names();
    const choices = [
      ...(PERSON.includes(when) ? [{ fill: "name" }] : []),
      ...(TEXT.includes(when) ? ["message", "rest", "signal"].map((fill) => ({ fill })) : []),
      { fill: "time" },
      { fill: "date" },
      ...[...known.list].map((list) => ({ fill: "list", list })),
      ...[...known.counter].map((counter) => ({ fill: "counter", counter })),
    ];
    const hints = { name: "the sender's name", message: "what they said", rest: "after the word" };
    hints.signal = "how well you were heard";
    hints.list = "a list, read out";
    hints.counter = "a counter";
    menu.replaceChildren(
      ...choices.map((part) =>
        el(
          "button",
          { type: "button", role: "menuitem", onclick: () => put(part) },
          el("b", {}, fillLabel(part)),
          hints[part.fill] ? ` ${hints[part.fill]}` : "",
        ),
      ),
    );
    menu.hidden = false;
    open.setAttribute("aria-expanded", "true");
    menu.querySelector("button").focus();
  });
  menu.addEventListener("keydown", (event) => {
    const items = [...menu.children];
    const at = items.indexOf(document.activeElement);
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (step) {
      event.preventDefault();
      items[(at + step + items.length) % items.length].focus();
    } else if (event.key === "Escape") {
      event.stopPropagation();
      close();
      open.focus();
    }
  });
  const whole = el("span", { class: "message" }, box, el("span", { class: "under" }, open, room), menu);
  whole.addEventListener("focusout", (event) => {
    if (!menu.hidden && !whole.contains(event.relatedTarget)) close();
  });
  return whole;
}

// Each block as a sentence.
function sentence(kind, block, when) {
  const b = (text) => el("b", {}, text);
  const list = () => textBox(block, "list", "list name", { list: "known-lists" });
  const channel = () => textBox(block, "channel", "#channel", { list: "known-channels" });
  const them = TEXT.includes(when) || when === "heard" ? "them" : "someone";
  switch (`${kind}.${block.block}`) {
    case "when.message":
      return [b("When"), "someone messages me"];
    case "when.channel":
      return [
        b("When"),
        textBox(block, "word", "a word", { keep: true }),
        "is said on",
        channel(),
      ];
    case "when.time":
      return [b("When"), "it's", clock(block, "at", "Time"), days(block)];
    case "when.every":
      return [
        b("Every"),
        pick(
          String(block.minutes),
          [15, 30, 60, 120, 180, 240, 360, 720, 1440, block.minutes]
            .filter((m, n, all) => all.indexOf(m) === n)
            .sort((x, y) => x - y)
            .map((m) => [
              String(m),
              m % 60 ? `${m} minutes` : m === 60 ? "hour" : m === 1440 ? "day" : `${m / 60} hours`,
            ]),
          "How often",
          (value) => (block.minutes = Number(value)),
        ),
      ];
    case "when.heard":
      return [b("When"), "a node is heard", el("small", {}, "once a day each")];
    case "if.text":
      return [
        b("If"),
        "the message",
        pick(
          block.how,
          [
            ["is", "is"],
            ["starts", "starts with"],
            ["contains", "contains"],
          ],
          "How it matches",
          (value) => (block.how = value),
        ),
        textBox(block, "text", "these words", { keep: true, maxlength: 160 }),
      ];
    case "if.from":
      return [
        b("If"),
        "it's from",
        person(block),
        when === "channel" ? el("small", {}, "by name only: anyone can use it") : null,
      ];
    case "if.hours":
      return [
        b("If"),
        "it's between",
        clock(block, "from", "From"),
        "and",
        clock(block, "to", "To"),
        days(block),
      ];
    case "if.listed":
      return [
        b("If"),
        "they",
        pick(
          block.has ? "yes" : "no",
          [
            ["yes", "are on"],
            ["no", "aren't on"],
          ],
          "On it or not",
          (value) => (block.has = value === "yes"),
        ),
        list(),
        when === "channel" ? el("small", {}, "by name only") : null,
      ];
    case "do.reply":
      return [b("Reply"), message(block, when)];
    case "do.post":
      return [b("Post"), "to", channel(), message(block, when)];
    case "do.send":
      return [b("Message"), person(block), message(block, when)];
    case "do.add":
      return [b("Add"), them, "to", list()];
    case "do.remove":
      return [b("Remove"), them, "from", list()];
    case "do.empty":
      return [b("Empty"), list()];
    case "do.count":
      return [
        b("Count"),
        number(block, "by", "How many", -1000, 1000),
        "on",
        textBox(block, "counter", "counter name", { list: "known-counters" }),
      ];
    case "do.wait":
      return [b("Wait"), number(block, "seconds", "Seconds", 1, 600), "seconds"];
  }
  return [b("?")];
}

// Each run of words is its own piece, so the gaps between pieces show.
const words = (parts) =>
  parts.filter(Boolean).map((part) => (typeof part === "string" ? el("span", {}, part) : part));

// Drawing.

const ARROWS = { up: "M6 14l6-6 6 6", down: "M6 10l6 6 6-6", bin: "M7 7l10 10M17 7L7 17" };
ARROWS.copy = "M9 9h10v10H9zM5 15V5h10";
function tool(icon, label, act, off = false) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", ARROWS[icon]);
  svg.append(path);
  const button = el(
    "button",
    { type: "button", class: "tool", "aria-label": label, title: label, disabled: off },
    svg,
  );
  button.dataset.tool = icon;
  button.addEventListener("click", act);
  return button;
}

function grip() {
  return el("span", { class: "grip", "aria-hidden": "true" });
}

function drawBlock(n, part, m) {
  const rule = rules[n];
  const blocks = rule[part];
  const block = blocks[m];
  const kind = part === "if" ? "if" : "do";
  const label = KINDS[kind][block.block].chip;
  const made = el("div", { class: `b ${kind}`, "data-at": `rules.${n}.${part}.${m}` });
  const move = (to) =>
    change(
      () => blocks.splice(to, 0, ...blocks.splice(m, 1)),
      `rules.${n}.${part}.${to} [data-tool="${to < m ? "up" : "down"}"]`,
    );
  made.append(
    grip(),
    el("div", { class: "line" }, ...words(sentence(kind, block, rule.when.block))),
    el(
      "span",
      { class: "tools-in" },
      tool("up", `Move ${label} up`, () => move(m - 1), m === 0),
      tool("down", `Move ${label} down`, () => move(m + 1), m === blocks.length - 1),
      tool("bin", `Remove ${label}`, () => {
        change(() => blocks.splice(m, 1), `rules.${n}.when select`);
        say(`${label} removed. Undo puts it back.`);
      }),
    ),
  );
  return made;
}

function drawList(n, part) {
  const blocks = rules[n][part] || [];
  const list = el("div", { class: `list ${part}`, "data-list": `${n}.${part}` });
  list.dataset.at = `rules.${n}.${part}`;
  list.append(...blocks.map((_, m) => drawBlock(n, part, m)));
  if (!blocks.length && part !== "if")
    list.append(el("p", { class: "hole" }, "Drop a Do block here"));
  return list;
}

function drawWhen(n) {
  const when = rules[n].when;
  const made = el("div", { class: "b when", "data-at": `rules.${n}.when` });
  const swap = pick(
    when.block,
    Object.entries(WHENS).map(([kind, { chip }]) => [kind, chip]),
    "What starts this rule",
    (kind) => (rules[n].when = { block: kind, ...copy(WHENS[kind].make) }),
  );
  swap.classList.add("swap");
  const move = (to) =>
    change(() => {
      rules.splice(to, 0, ...rules.splice(n, 1));
      target = to;
    }, `rules.${to}.when [data-tool="${to < n ? "up" : "down"}"]`);
  made.append(
    grip(),
    el("div", { class: "line" }, ...words(sentence("when", when, when.block))),
    el(
      "span",
      { class: "tools-in" },
      swap,
      tool("up", `Move rule ${n + 1} up`, () => move(n - 1), n === 0),
      tool("down", `Move rule ${n + 1} down`, () => move(n + 1), n === rules.length - 1),
      tool("copy", `Copy rule ${n + 1}`, () =>
        change(() => rules.splice(n + 1, 0, copy(rules[n])), `rules.${n + 1}.when select`),
      ),
      tool("bin", `Remove rule ${n + 1}`, () => {
        change(() => {
          rules.splice(n, 1);
          target = Math.max(0, Math.min(target, rules.length - 1));
        });
        say(`Rule ${n + 1} removed. Undo puts it back.`);
      }),
    ),
  );
  return made;
}

function drawRule(n) {
  const rule = rules[n];
  const made = el("article", { class: "rule", "data-rule": n, "aria-label": `Rule ${n + 1}` });
  made.classList.toggle("on", n === target);
  made.append(drawWhen(n), drawList(n, "if"), drawList(n, "do"));
  if (rule.otherwise) {
    made.append(
      el(
        "div",
        { class: "b else" },
        el("div", { class: "line" }, el("b", {}, "Otherwise")),
        el(
          "span",
          { class: "tools-in" },
          tool("bin", "Remove Otherwise", () => change(() => delete rule.otherwise)),
        ),
      ),
      drawList(n, "otherwise"),
    );
  } else if (rule.if?.length) {
    made.append(
      el(
        "button",
        { type: "button", class: "more", onclick: () => change(() => (rule.otherwise = [])) },
        "+ Otherwise",
      ),
    );
  }
  made.append(
    el(
      "button",
      { type: "button", class: "add-here", onclick: () => openPalette(n) },
      "+ Add a block",
    ),
  );
  const aim = () => {
    target = n;
    for (const other of document.querySelectorAll(".rule"))
      other.classList.toggle("on", other === made);
  };
  made.addEventListener("focusin", aim);
  made.addEventListener("pointerdown", aim);
  return made;
}

function draw() {
  const canvas = $("canvas");
  canvas.replaceChildren();
  if (!rules.length)
    canvas.append(
      el(
        "div",
        { class: "empty" },
        el("h2", {}, "Start with a When block"),
        el("p", {}, "Drag one here, tap one, or start from a template."),
        el(
          "button",
          { type: "button", class: "add-here", onclick: () => openPalette(0) },
          "+ Add a block",
        ),
      ),
    );
  rules.forEach((_, n) => {
    if (n) canvas.append(el("p", { class: "or" }, "if that didn't fit"));
    canvas.append(drawRule(n));
  });
  if (rules.length)
    canvas.append(
      el(
        "button",
        {
          type: "button",
          class: "more",
          disabled: rules.length >= 20,
          onclick: () => addBlock("when", "message"),
        },
        "+ Another rule",
      ),
    );
  mark();
}

function focusOn(selector) {
  const [at, ...inside] = selector.split(" ");
  const block = document.querySelector(`[data-at="${CSS.escape(at)}"]`);
  const found = inside.length ? block?.querySelector(inside.join(" ")) : block;
  // The arrow at an end is off, so the other one takes the keyboard.
  const use = found?.disabled ? block.querySelector(".tool:not(:disabled)") : found;
  use?.focus();
}

function drawPalette() {
  const palette = $("palette");
  palette.replaceChildren(
    el(
      "div",
      { class: "palette-top" },
      el("h2", {}, "Blocks"),
      el("button", { type: "button", class: "pill", onclick: closePalette }, "Close"),
    ),
  );
  for (const kind of ["when", "if", "do"]) {
    palette.append(el("h3", { class: kind }, TITLES[kind]));
    for (const [name, { chip }] of Object.entries(KINDS[kind]))
      palette.append(
        el(
          "button",
          {
            type: "button",
            class: `chip ${kind}`,
            "data-new": `${kind}.${name}`,
            onclick: () => addBlock(kind, name),
          },
          grip(),
          el("span", {}, chip),
        ),
      );
  }
}
function openPalette(n) {
  target = n;
  studio.classList.add("choosing");
  $("palette").querySelector(".chip").focus({ preventScroll: true });
}
function closePalette() {
  studio.classList.remove("choosing");
}

// Adding by a tap or the keyboard: into the rule last touched.
const fresh = (kind, name) => ({ block: name, ...copy(KINDS[kind][name].make) });
function addBlock(kind, name) {
  closePalette();
  if (kind === "when" || !rules.length) {
    if (rules.length >= 20) return notice("A bot has at most 20 rules.", false);
    const when = fresh("when", kind === "when" ? name : "message");
    change(
      () => {
        const rule = { when, do: [] };
        if (kind !== "when") rule[kind] = [fresh(kind, name)];
        rules.push(rule);
        target = rules.length - 1;
      },
      `rules.${rules.length}.when select`,
    );
  } else {
    const rule = rules[Math.min(target, rules.length - 1)];
    const n = rules.indexOf(rule);
    const why = refuses(n, kind, name);
    if (why) return notice(why, false);
    const part = kind === "do" && rule.otherwise && !rule.otherwise.length ? "otherwise" : kind;
    change(() => (rule[part] ||= []).push(fresh(kind, name)));
    const at = `rules.${n}.${part}.${rule[part].length - 1}`;
    const made = document.querySelector(`[data-at="${CSS.escape(at)}"]`);
    made.scrollIntoView({ behavior: "smooth", block: "nearest" });
    (made.querySelector("input, select, [contenteditable=true]") || made.querySelector(".tool"))?.focus({
      preventScroll: true,
    });
  }
  say(`${KINDS[kind][name].chip} added.`);
}

// AC3: where a block makes no sense it cannot go; the reason, or nothing if it fits.
function refuses(n, kind, name, part = kind, moving = false) {
  const rule = rules[n];
  const when = rule.when.block;
  if (kind === "if" && name === "text" && !TEXT.includes(when))
    return "There is no message to look at in this rule.";
  if (["from", "listed", "reply", "add", "remove"].includes(name) && !PERSON.includes(when))
    return "At a set time there is nobody to do that with.";
  const most = kind === "if" ? 10 : 20;
  if (!moving && (rule[part] || []).length >= most) return "That rule is full.";
  return "";
}

// AC2: dragging, by mouse, pen or finger. A finger drags by the grip, so the page still scrolls.
let drag = null;

function startDrag(event) {
  if (event.button || drag) return;
  const on = event.target;
  const source = on.closest(".chip, .canvas .b:not(.else)");
  if (!source) return;
  if (event.pointerType === "touch" && !on.closest(".grip")) return;
  if (on.closest("input, select, .tool, .days, [contenteditable], .plus, .fills")) return;
  const made = source.dataset.new;
  drag = { source, id: event.pointerId, x: event.clientX, y: event.clientY, on: false };
  if (made) [drag.kind, drag.name] = made.split(".");
  else {
    const [, n, part, m] = source.dataset.at.split(".");
    Object.assign(drag, { n: Number(n), part, m: Number(m) });
    drag.kind = part === "when" ? "when" : part === "if" ? "if" : "do";
    drag.name = part === "when" ? "" : rules[n][part][m].block;
  }
}

function liftOff() {
  const { source } = drag;
  const box = source.getBoundingClientRect();
  drag.on = true;
  getSelection().removeAllRanges();
  drag.dx = drag.x - box.left;
  drag.dy = drag.y - box.top;
  drag.ghost = source.cloneNode(true);
  drag.ghost.removeAttribute("data-at");
  drag.ghost.classList.add("ghost");
  drag.ghost.style.width = `${box.width}px`;
  drag.ghost.setAttribute("aria-hidden", "true");
  drag.slot = el("div", { class: `slot ${drag.kind}` });
  studio.append(drag.ghost);
  const lifted = drag.part === "when" ? source.closest(".rule") : source;
  lifted.classList.add("lifted");
  drag.lifted = lifted;
  closePalette();
  studio.classList.add("dragging");
  for (const list of document.querySelectorAll("[data-list]")) {
    const [n, part] = list.dataset.list.split(".");
    const fits =
      (drag.kind === "if") === (part === "if") &&
      drag.kind !== "when" &&
      !refuses(Number(n), drag.kind, drag.name, part, drag.part === part && drag.n === Number(n));
    list.classList.toggle("open", fits);
  }
  scroller();
}

function moveDrag(event) {
  if (!drag || event.pointerId !== drag.id) return;
  const far = Math.hypot(event.clientX - drag.x, event.clientY - drag.y);
  if (!drag.on) {
    if (far < 6) return;
    liftOff();
  }
  event.preventDefault();
  drag.atX = event.clientX;
  drag.atY = event.clientY;
  drag.ghost.style.transform = `translate(${event.clientX - drag.dx}px, ${event.clientY - drag.dy}px) rotate(-2deg)`;
  aimDrag();
}

// The nearest place it fits, so the slot is where it will land.
function aimDrag() {
  const { atX, atY } = drag;
  const canvas = $("canvas").getBoundingClientRect();
  drag.slot.remove();
  drag.to = null;
  drag.over = null;
  if (atX < canvas.left - 30 || atX > canvas.right + 30) return;
  if (atY < canvas.top - 30) return; // Anywhere below goes at the end.
  const middle = (node) => {
    const box = node.getBoundingClientRect();
    return box.top + box.height / 2;
  };
  if (drag.kind === "when") {
    const all = [...document.querySelectorAll(".rule:not(.lifted)")];
    const before = all.find((rule) => atY < middle(rule));
    drag.to = { rule: before ? Number(before.dataset.rule) : rules.length };
    if (before) before.before(drag.slot);
    else if (all.length) all.at(-1).after(drag.slot);
    else $("canvas").prepend(drag.slot);
    return;
  }
  // Over a rule it does not fit, it goes nowhere rather than into another rule.
  const over = [...document.querySelectorAll(".rule")].find((rule) => {
    const box = rule.getBoundingClientRect();
    return atY >= box.top && atY <= box.bottom;
  });
  drag.over = over ? Number(over.dataset.rule) : null;
  let best = null;
  for (const list of (over || document).querySelectorAll("[data-list].open")) {
    const box = list.getBoundingClientRect();
    const away = atY < box.top ? box.top - atY : atY > box.bottom ? atY - box.bottom : 0;
    if (!best || away < best.away) best = { list, away };
  }
  if (!best) return;
  const blocks = [...best.list.querySelectorAll(":scope > .b:not(.lifted)")];
  const before = blocks.find((block) => atY < middle(block));
  const [n, part] = best.list.dataset.list.split(".");
  const at = before ? Number(before.dataset.at.split(".")[3]) : (rules[n][part] || []).length;
  drag.to = { n: Number(n), part, at };
  if (before) before.before(drag.slot);
  else best.list.append(drag.slot);
}

// Held near the top or bottom, the page moves along.
function scroller() {
  if (!drag?.on) return;
  const edge = 70;
  const y = drag.atY ?? drag.y;
  const by = y < edge ? y - edge : y > innerHeight - edge ? y - innerHeight + edge : 0;
  if (by) {
    window.scrollBy(0, by / 5);
    if (drag.atX !== undefined) aimDrag();
  }
  requestAnimationFrame(scroller);
}

function endDrag(event, drop) {
  if (!drag || (event && event.pointerId !== undefined && event.pointerId !== drag.id)) return;
  const was = drag;
  drag = null;
  if (!was.on) return;
  // The click that follows a drag is not a tap.
  const swallow = (click) => {
    click.stopPropagation();
    click.preventDefault();
  };
  window.addEventListener("click", swallow, { capture: true, once: true });
  setTimeout(() => window.removeEventListener("click", swallow, { capture: true }), 50);
  was.ghost.remove();
  was.slot.remove();
  was.lifted.classList.remove("lifted");
  studio.classList.remove("dragging");
  for (const list of document.querySelectorAll(".open[data-list]")) list.classList.remove("open");
  if (!drop) return;
  if (!was.to) {
    if (was.kind !== "when" && was.over != null)
      notice(refuses(was.over, was.kind, was.name) || "That doesn't fit there.", false);
    return;
  }
  if (was.kind === "when") {
    if (was.part) {
      const to = was.to.rule > was.n ? was.to.rule - 1 : was.to.rule;
      if (to !== was.n)
        change(() => {
          rules.splice(to, 0, ...rules.splice(was.n, 1));
          target = to;
        });
    } else if (rules.length < 20)
      change(() => {
        rules.splice(was.to.rule, 0, { when: fresh("when", was.name), do: [] });
        target = was.to.rule;
      });
    return;
  }
  const { n, part } = was.to;
  let { at } = was.to;
  if (was.part && was.n === n && was.part === part) {
    if (at > was.m) at -= 1;
    if (at === was.m) return;
  }
  change(() => {
    const block = was.part
      ? rules[was.n][was.part].splice(was.m, 1)[0]
      : fresh(was.kind, was.name);
    (rules[n][part] ||= []).splice(at, 0, block);
    target = n;
  });
  say(`${KINDS[was.kind][was.name].chip} placed.`);
}

document.addEventListener("pointerdown", startDrag);
// The browser's own dragging of selected words would end ours.
studio.addEventListener("dragstart", (event) => event.preventDefault());
document.addEventListener("pointermove", moveDrag, { passive: false });
document.addEventListener("pointerup", (event) => endDrag(event, true));
document.addEventListener("pointercancel", (event) => endDrag(event, false));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (drag) endDrag(null, false);
    else closePalette();
  }
});

// Templates.

function drawStarts() {
  const box = $("starts");
  const choose = (template) => {
    change(() => {
      rules = copy(template.rules);
      target = 0;
    });
    if (!botName()) $("bot-name").value = template.name;
    changed();
    toggleStarts(false);
    say(`${template.name} is ready to change. Undo brings back what was here.`);
  };
  box.replaceChildren(
    el("h2", {}, "Start from"),
    el(
      "div",
      { class: "cards" },
      ...page.templates.map((template) =>
        el(
          "button",
          { type: "button", class: "card", onclick: () => choose(template) },
          el("strong", {}, template.name),
          el("span", {}, template.about),
        ),
      ),
      el(
        "button",
        {
          type: "button",
          class: "card",
          onclick: () => {
            if (rules.length) change(() => (rules = []));
            toggleStarts(false);
          },
        },
        el("strong", {}, "Empty page"),
        el("span", {}, "Build it your way"),
      ),
      el(
        "button",
        { type: "button", class: "card", onclick: () => $("file").click() },
        el("strong", {}, "Open a file"),
        el("span", {}, "A bot you saved, or one someone shared"),
      ),
    ),
  );
}
function toggleStarts(open) {
  $("starts").hidden = !open;
  $("templates").setAttribute("aria-expanded", String(open));
}

// A bot as a file, to keep or to share. banshee-v writes and checks it, never the page.

const MAX_FILE_BYTES = 256 * 1024;

$("to-file").addEventListener("click", async () => {
  const answer = await ask("file", { design: design(), node_name: botName() }).catch(noAnswer);
  if (!answer.ok) return notice(answer.message, false);
  const url = URL.createObjectURL(new Blob([answer.text], { type: "application/json" }));
  const link = el("a", { href: url, download: answer.file });
  studio.append(link); // Some browsers only follow a link that is on the page.
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  notice("Saved to a file, without your people or private channels.", true);
});

$("file").addEventListener("change", async () => {
  const [file] = $("file").files;
  if (!file) return;
  const big = file.size > MAX_FILE_BYTES;
  const text = big ? "" : await file.text().catch(() => "");
  $("file").value = ""; // So the same file can be opened again.
  if (big) return notice("That file is too big to be a bot.", false);
  const answer = await ask("open", { text }).catch(noAnswer);
  if (!answer.ok) return notice(answer.message, false);
  change(() => {
    rules = answer.design.rules;
    target = 0;
  });
  if (!BOT && answer.name) $("bot-name").value = answer.name;
  changed();
  toggleStarts(false);
  show("build");
  notice("Opened. Look it over before it goes live.", true);
});

// Going live, and saving.

function drawLaunch() {
  const box = $("launch");
  const percent = (part) => String(Math.round(part * 10000) / 100);
  const share = el("input", {
    type: "number",
    min: "0.1",
    max: "100",
    step: "0.1",
    value: percent(page.share),
    id: "share",
    required: true,
  });
  const from = el("select", { id: "take-from" });
  const giving = el(
    "div",
    { class: "field" },
    el("label", { for: "take-from" }, "Take it from"),
    from,
  );
  const note = el("p", { class: "note", role: "status", "aria-live": "polite" });
  const go = el("button", { type: "submit", class: "pill go" }, "Go live");
  const sync = () => {
    const want = Number(share.value) / 100;
    const short = Math.round((want - page.free) * 1e6) / 1e6;
    giving.hidden = !(short > 0);
    const able = page.givers.filter((giver) => giver.share - short >= page.min_share - 1e-9);
    from.replaceChildren(
      el("option", { value: "" }, "choose a node"),
      ...able.map((giver) =>
        el("option", { value: giver.name }, `${giver.node_name}, which has ${percent(giver.share)}%`),
      ),
    );
    from.required = short > 0;
    note.className = "note";
    note.textContent =
      short > 0
        ? able.length
          ? `${page.free ? `Only ${percent(page.free)}%` : "No airtime"} is free, so ${percent(short)}% comes from the node you choose.`
          : "No node has that much to give. Ask for less."
        : "";
  };
  share.addEventListener("input", sync);
  const form = el(
    "form",
    {
      onsubmit: async (event) => {
        event.preventDefault();
        go.disabled = true;
        const answer = await ask("live", {
          design: design(),
          node_name: botName(),
          share: Number(share.value),
          take_from: giving.hidden ? "" : from.value,
        }).catch(noAnswer);
        go.disabled = false;
        if (!answer.ok) {
          note.textContent = answer.message;
          note.className = "note bad";
          return;
        }
        forget();
        location.href = `/studio?bot=${encodeURIComponent(answer.name)}`;
      },
    },
    el(
      "div",
      { class: "field" },
      el("label", { for: "share" }, "Airtime share %"),
      share,
    ),
    giving,
    el(
      "div",
      { class: "acts" },
      el("button", { type: "button", class: "pill", onclick: () => (box.hidden = true) }, "Not yet"),
      go,
    ),
  );
  box.replaceChildren(
    el("h2", {}, `Put ${botName()} on the air`),
    el("p", {}, "It joins the mesh as its own node. Nothing else restarts."),
    form,
    note,
  );
  sync();
  box.hidden = false;
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  share.focus({ preventScroll: true });
}

function forget() {
  dirty = false;
  try {
    localStorage.removeItem(DRAFT);
  } catch {
    // Nothing was kept.
  }
}

async function store(what, more = {}) {
  for (const id of ["go", "save", "back"]) $(id).disabled = true;
  const body = { name: BOT, design: design(), version: page.version, ...more };
  const answer = await ask(what, body).catch(noAnswer);
  if (answer.ok) {
    forget();
    await load();
    undo = [];
    $("undo").disabled = true;
  } else buttons();
  $("back").disabled = false;
  notice(answer.message, answer.ok);
}

function notice(text, good) {
  const todo = $("todo");
  clearTimeout(noticing);
  todo.textContent = text;
  todo.classList.toggle("bad", !good);
  noticing = setTimeout(
    () => {
      noticing = 0;
      todo.classList.remove("bad");
      buttons();
    },
    good ? 4000 : 9000,
  );
}

// Try it.

function bubble(kind, ...inside) {
  const made = el("div", { class: kind }, ...inside);
  $("chat").append(made);
  while ($("chat").children.length > 200) $("chat").firstChild.remove();
  $("chat").scrollTop = $("chat").scrollHeight;
  return made;
}

const HIDDEN = { sent: 1 };
function showRun(run, started) {
  const from = started === "channel" || started === "message";
  for (const step of run.steps) {
    if (!step.text) continue;
    const mine = rules[run.rule]?.[run.part]?.[Number(step.where.split(".")[3])];
    const to = mine?.block === "send" ? `to ${mine.name || "them"}` : "";
    const on = mine?.block === "post" || (mine?.block === "reply" && started === "channel");
    const where = to || (on ? `on ${step.to}` : from ? "" : mine?.block === "reply" ? "to them" : "");
    bubble("m bot", where ? el("small", {}, where) : null, step.text);
  }
  const count = `${run.blocks} ${run.blocks === 1 ? "block" : "blocks"} ran`;
  const line = bubble("ran", el("i", { class: "when" }));
  if (rules[run.rule]?.if?.length) line.append(el("i", { class: "if" }));
  if (run.steps.length) line.append(el("i", { class: "do" }));
  line.append(count);
  for (const step of run.steps)
    if (!HIDDEN[step.what]) {
      const mine = rules[run.rule]?.[run.part]?.[Number(step.where.split(".")[3])];
      const label = mine ? DOS[mine.block].chip : "";
      bubble("ran note", `${label}: ${step.what}`);
    }
  const lit = [`rules.${run.rule}.when`, ...run.steps.map((step) => step.where)];
  if (run.part === "do")
    (rules[run.rule]?.if || []).forEach((_, m) => lit.push(`rules.${run.rule}.if.${m}`));
  for (const at of lit) {
    const block = document.querySelector(`[data-at="${CSS.escape(at)}"]`);
    block?.classList.remove("lit");
    void block?.offsetWidth; // Starts the glow again.
    block?.classList.add("lit");
  }
}

let trying = Promise.resolve();
function tryIt(event) {
  // One at a time, in order.
  trying = trying.then(async () => {
    const body = { chat, design: design(), node_name: botName(), event };
    const answer = await ask("try", body).catch(noAnswer);
    if (!answer.ok) return void bubble("ran note", answer.message);
    chat = answer.chat;
    $("clock").textContent = answer.clock;
    $("skip-next").hidden = !answer.timed;
    for (const run of answer.runs) showRun(run, event.kind);
    if (!answer.runs.length)
      bubble("ran note", ["hour", "day", "next"].includes(event.kind) ? `It's now ${answer.clock}` : "No rule fits that");
    $("chat").scrollTop = $("chat").scrollHeight;
  });
  return trying;
}

function sayAs() {
  const kind = $("say-kind").value;
  $("say-channel").hidden = kind !== "channel";
  $("say-text").hidden = kind === "heard";
  $("say-text").placeholder = kind === "channel" ? "Say it on the channel" : "Message your bot";
}

// A person a block names is tried as that person.
function keyOf(name) {
  for (const rule of rules)
    for (const block of rule.if || [])
      if (block.block === "from" && block.who && block.name === name) return block.who;
  return page.people.find((p) => p.name === name)?.key;
}

$("say").addEventListener("submit", (event) => {
  event.preventDefault();
  const kind = $("say-kind").value;
  const text = $("say-text").value;
  const name = $("say-name").value.trim() || "Sam";
  if (kind !== "heard" && !text.trim()) return $("say-text").focus();
  const said = { kind, name, text: kind === "heard" ? "" : text };
  const key = keyOf(name);
  if (key) said.key = key;
  if (kind === "channel") {
    said.channel =
      $("say-channel").value.trim() ||
      rules.find((rule) => rule.when.block === "channel")?.when.channel ||
      "Public";
    $("say-channel").value = said.channel;
  }
  const label = kind === "channel" ? `${name} on ${said.channel}` : name;
  bubble("m me", el("small", {}, label), kind === "heard" ? "is heard nearby" : text);
  $("say-text").value = "";
  tryIt(said);
});
for (const button of document.querySelectorAll("[data-skip]"))
  button.addEventListener("click", () => tryIt({ kind: button.dataset.skip }));
$("say-kind").append(...SAY_KINDS.map(([kind, text]) => el("option", { value: kind }, text)));
$("say-kind").addEventListener("change", sayAs);

function show(what) {
  document.querySelector(".grid").dataset.show = what;
  $("tab-build").setAttribute("aria-pressed", String(what === "build"));
  $("tab-try").setAttribute("aria-pressed", String(what === "try"));
}
$("tab-build").addEventListener("click", () => show("build"));
$("tab-try").addEventListener("click", () => show("try"));

// The buttons at the top.

$("undo").addEventListener("click", () => {
  if (!undo.length) return;
  rules = undo.pop();
  target = Math.max(0, Math.min(target, rules.length - 1));
  $("undo").disabled = !undo.length;
  draw();
  changed();
});
$("templates").addEventListener("click", () => toggleStarts($("starts").hidden));
$("go").addEventListener("click", () => {
  if (ONLINE) ONLINE.launch();
  else if (!BOT) drawLaunch();
  else store("save", { start: !page.running });
});
$("save").addEventListener("click", () => store("save", { start: false }));
$("back").addEventListener("click", () => store("back"));
$("bot-name").addEventListener("input", () => {
  for (const box of document.querySelectorAll(".words")) box.recount();
  changed();
});

// Starting up.

async function aboutBot() {
  if (ONLINE) return ONLINE.page;
  const answer = await fetch(`/studio/data?bot=${encodeURIComponent(BOT)}`);
  if (answer.redirected) return void location.reload();
  if (answer.ok) return answer.json();
  studio.replaceChildren(
    el("h1", {}, "That bot is gone"),
    el("p", {}, el("a", { href: "/" }, "Back to the home page")),
  );
}

async function load() {
  page = await aboutBot();
  if (!page) return;
  rules = copy(page.design?.rules ?? []);
  target = 0;
  $("bot-name").value = page.node_name;
  $("bot-name").readOnly = Boolean(BOT); // Renamed on its tile, like any other node.
  let kept = null;
  try {
    kept = JSON.parse(localStorage.getItem(DRAFT));
  } catch {
    kept = null;
  }
  // A draft of an older version would undo what another window saved.
  if (kept && kept.version === page.version && Array.isArray(kept.rules)) {
    rules = kept.rules;
    if (!BOT) $("bot-name").value = kept.name || "";
  }
  $("skip-next").hidden = true;
  drawPalette();
  drawStarts();
  toggleStarts(!BOT && !rules.length);
  try {
    draw();
  } catch {
    forget(); // A draft that cannot be shown.
    rules = copy(page.design?.rules ?? []);
    draw();
  }
  changed();
  if (page.problem) notice(`${page.problem}: what you save here replaces it.`, false);
}
sayAs();
load();
