// banshee-v console: figures arrive pushed over server-sent events; nothing here polls.
"use strict";

const fmt = {
  airtime_s: (r) => r.airtime_s.toFixed(2),
  share: (r) => (r.share * 100).toFixed(1) + "%",
  node_name: (r) => r.node_name || "-",
  advert_at: (r) => r.advert_at || "-",
  packets_in: (r) => String(r.packets_in),
  client: (r) => r.client || "none",
  // Item 17 AC7: this role's airtime in the hour, by class.
  airtime_by_class: (r) =>
    r.airtime_by_class
      ? ["urgent", "chat", "bulk"]
          .map((k) => `${k} ${r.airtime_by_class[k].toFixed(2)} s`)
          .join(" · ")
      : "-",
  path_hash_bytes: (r) =>
    r.path_hash_bytes
      ? `${r.path_hash_bytes} byte${r.path_hash_bytes > 1 ? "s" : ""} per hop`
      : "-",
  // Item 6: sent packets heard passed on by a repeater, and which repeaters (by path hash).
  echoed: (r) =>
    r.echoes && r.echoes.sent ? `${r.echoes.echoed} of ${r.echoes.sent} sent` : "-",
  repeaters: (r) =>
    r.echoes && r.echoes.repeaters.length
      ? r.echoes.repeaters
          .slice(0, 8)
          .map(
            (p) =>
              `${p.hash} ×${p.count}` +
              (p.best_snr === null ? "" : ` (best ${p.best_snr.toFixed(1)} dB)`),
          )
          .join(" · ")
      : "none heard",
};

function setText(root, field, text) {
  for (const el of root.querySelectorAll(`[data-f="${field}"]`)) {
    if (el.textContent !== text) el.textContent = text;
  }
}

// One answer per status tile: value, caption, an optional ruler run (0-100) and whether it needs a look.
function setTile(
  key,
  { value, caption, run = null, warn = false, bright = false },
) {
  const tile = document.querySelector(`[data-tile="${key}"]`);
  if (!tile) return;
  setText(tile, `${key}-value`, value);
  setText(tile, `${key}-caption`, caption);
  const bar = tile.querySelector(".run");
  if (run === null) bar.removeAttribute("style");
  else bar.style.width = `max(14px, ${Math.max(0, Math.min(100, run))}%)`;
  tile.classList.toggle("warn", warn);
  tile.classList.toggle("bright", bright && !warn);
}

// Item 14: refused addresses, each with Allow, and two apps pushing each other off.
function showConnections(el, c) {
  const box = el.querySelector("[data-refused]");
  if (!c || !box) return;
  const swapping = el.querySelector('[data-f="swapping"]');
  swapping.hidden = !c.swapping;
  if (c.swapping)
    setText(
      el,
      "swapping",
      `${c.swapping.join(" and ")} keep pushing each other off: a companion takes one app at a time. Close one, or add a companion for it.`,
    );
  const text = JSON.stringify(c.refused);
  if (text === box.dataset.shown) return;
  box.dataset.shown = text;
  box.hidden = !c.refused.length;
  box.querySelector("ul").replaceChildren(
    ...c.refused.map((r) => {
      const item = document.createElement("li");
      const what = document.createElement("span");
      const address = document.createElement("b");
      address.textContent = r.address;
      const tries = `${r.tries}\u00a0${r.tries === 1 ? "try" : "tries"}`;
      what.append(address, ` · ${r.last.slice(0, 5)} · ${tries}`);
      item.append(what);
      if (r.home) {
        const allow = document.createElement("button");
        allow.type = "submit";
        allow.name = "address";
        allow.value = r.address;
        allow.textContent = "Allow";
        allow.setAttribute("aria-label", `Allow ${r.address}`);
        item.append(allow);
      } else what.append(" · not on your home network, so it can't be allowed");
      return item;
    }),
  );
}

// Item 32: a companion's joined channels, by name, and the bytes left for text.
function showSay(el, say) {
  const form = el.querySelector("form.say");
  if (!form) return;
  form.hidden = !say;
  if (!say) return closeSay(form);
  const text = JSON.stringify(say);
  if (text === form.dataset.shown) return;
  form.dataset.shown = text;
  form.dataset.node = say.name;
  form.dataset.room = say.room;
  const picker = form.elements.channel;
  const chosen = picker.value;
  picker.replaceChildren(
    picker.options[0],
    ...say.channels.map((c) => new Option(c.name || "(no name)", c.ref)),
  );
  picker.value = say.channels.some((c) => c.ref === chosen) ? chosen : "";
  closeSay(form);
  countSay(form);
}

function sayText(form) {
  return form.elements.text.value.trim();
}

function countSay(form) {
  const left =
    Number(form.dataset.room) - new TextEncoder().encode(sayText(form)).length;
  const bytes = Math.abs(left) === 1 ? "byte" : "bytes";
  setText(
    form,
    "say-left",
    left < 0 ? `${-left} ${bytes} too long` : `${left} ${bytes} left`,
  );
  form.querySelector('[data-f="say-left"]').classList.toggle("over", left < 0);
  form.querySelector('[data-say="ask"]').disabled = left < 0;
}

function closeSay(form) {
  if (form.dataset.sending) return;
  form.querySelector(".say-sure").hidden = true;
  form.querySelector('[data-say="ask"]').hidden = false;
}

function noteSay(form, text, bad = false) {
  setText(form, "say-note", text);
  form.querySelector('[data-f="say-note"]').classList.toggle("bad", bad);
}

const CHANNEL_KINDS = {
  public: "Anyone can read it",
  hashtag: "Hashtag: anyone who types the name can join",
  private: "Private: only people with the key",
};

// Item 33: the channels joined, as text. Rebuilt only when they change, so an open question stays.
function showChannels(el, say, client) {
  const box = el.querySelector("[data-channels]");
  if (!box) return;
  box.hidden = el.querySelector("form.add-channel").hidden = !say;
  box.dataset.client = client && client !== "none" ? client : "";
  const text = say ? JSON.stringify([say.name, say.channels]) : "";
  if (text === box.dataset.shown) return;
  box.dataset.shown = text;
  const rows = say ? say.channels.map((c) => channelRow(box, c, say.name)) : [];
  if (say && !rows.length) rows.push(make("li", "", "None yet"));
  box.querySelector("ul").replaceChildren(...rows);
}

function make(tag, className = "", text = "") {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text) el.textContent = text;
  return el;
}

function channelRow(box, channel, node) {
  const row = make("li");
  const what = make("span", "what");
  what.append(
    make("b", "", channel.name || "(no name)"),
    make("small", "", CHANNEL_KINDS[channel.kind]),
  );
  row.append(what);
  const button = (text, className, onClick) => {
    const b = make("button", className, text);
    b.type = "button";
    if (onClick) b.addEventListener("click", onClick);
    return b;
  };
  let opener = null;
  const close = () => {
    row.querySelector(".ask")?.remove();
    opener?.focus();
  };
  const open = (event, form, focus) => {
    row.querySelector(".ask")?.remove();
    opener = event.currentTarget;
    row.append(form);
    focus.focus();
  };
  if (channel.kind === "private")
    row.append(
      button("Show key", "quiet", (event) => {
        const form = make("form", "ask");
        const field = make("div", "field");
        const label = make("label", "", "Admin password, to show the key");
        const input = make("input");
        input.type = "password";
        input.autocomplete = "current-password";
        input.required = true;
        input.id = `f-key-${channel.ref}`;
        label.htmlFor = input.id;
        field.append(label, input);
        const show = make("button", "", "Show key");
        const cancel = button("Cancel", "quiet", close);
        form.append(field, cancel, show);
        form.addEventListener("submit", async (submitted) => {
          submitted.preventDefault();
          const password = input.value;
          input.value = "";
          show.disabled = true;
          const reply = await askChannel(box, "key", channel.ref, { password });
          show.disabled = false;
          if (!reply?.key) return input.focus();
          field.remove();
          show.remove();
          form.prepend(make("output", "key", reply.key));
          cancel.textContent = "Hide key";
          cancel.focus();
        });
        open(event, form, input);
      }),
    );
  row.append(
    button("Remove", "quiet", (event) => {
      const form = make("div", "ask");
      const app = box.dataset.client;
      const warning =
        channel.kind === "private"
          ? "Its key is deleted here, so save the key first if you may want it back."
          : app
            ? `${app} is connected: it may need this channel, and may add it again.`
            : "An app that uses this node may need it, and may add it again.";
      const cancel = button("Cancel", "quiet", close);
      const now = button("Remove now", "warn", async () => {
        now.disabled = true;
        await askChannel(box, "remove", channel.ref);
        now.disabled = false;
      });
      form.append(
        make("p", "", `Remove ${channel.name}? ${node} stops hearing it. ${warning}`),
        cancel,
        now,
      );
      open(event, form, cancel);
    }),
  );
  return row;
}

async function askChannel(box, action, ref, more = {}) {
  const note = box.querySelector('[data-f="channel-note"]');
  const csrf = box.parentElement.querySelector('form.add-channel [name="csrf"]').value;
  note.textContent = "";
  try {
    const response = await fetch(`${box.dataset.channels}/${action}`, {
      method: "POST",
      headers: { "X-CSRF": csrf },
      body: new URLSearchParams({ csrf, channel: ref, ...more }),
      credentials: "same-origin",
    });
    if (response.status === 401 || response.status === 403)
      return window.location.reload();
    const reply = await response.json();
    note.textContent = reply.message;
    note.classList.toggle("bad", !response.ok);
    return reply;
  } catch {
    note.textContent = "banshee-v did not answer; look at the list before trying again.";
    note.classList.add("bad");
  }
}

function showRole(el, role, limit) {
  const running = role.state === "running";
  for (const key of [
    "port",
    "packets_in",
    "packets_out",
    "airtime_s",
    "share",
    "advert_at",
    "client",
    "path_hash_bytes",
    "echoed",
    "repeaters",
    "airtime_by_class",
  ]) {
    setText(el, key, fmt[key] ? fmt[key](role) : String(role[key]));
  }
  // Item 27 AC8: an app's connection, last activity and the messages kept for it.
  if (role.app) {
    setText(el, "app-state", role.app.connected ? "connected" : "not connected");
    setText(el, "app-active", role.app.last_active || "not yet");
    setText(el, "app-held", `${role.app.held} · ${role.app.dropped} dropped`);
  }
  showConnections(el, role.connections);
  showSay(el, role.say);
  showChannels(el, role.say, role.client);
  setText(el, "state", role.stale ? "stale" : role.state);
  const state = el.querySelector('[data-f="state"]');
  if (state) state.className = running && !role.stale ? "on" : "off";
  setText(
    el,
    "sub",
    `${role.name} · ${running ? `heard ${role.packets_in} · sent ${role.packets_out}` : role.state}`,
  );
  // The bar: airtime used in the last hour against this node's own allowance.
  const level = el.querySelector('[data-f="level"]');
  const allowance = Math.max(0.001, role.airtime_share_s);
  const used = (100 * role.airtime_s) / allowance;
  if (level) level.style.width = `${Math.min(100, used)}%`;
  const shown = used > 0 && used < 1 ? "<1" : Math.round(used);
  setText(el, "air", `airtime ${shown}%`);
  if (el.classList.contains("device")) el.classList.toggle("lit", running);
  for (const button of el.querySelectorAll("[data-show]")) {
    const wanted = button.dataset.show === "running" ? running : !running;
    button.closest("form").hidden = !wanted;
  }
}

// A phone tile is half or a third of the width: it gets the short form of each answer, as in Amber Clad.
const narrow = window.matchMedia("(max-width: 520px)");
let lastSnapshot = null;
narrow.addEventListener(
  "change",
  () => lastSnapshot && showStrip(lastSnapshot),
);

function showStrip(s) {
  lastSnapshot = s;
  const short = narrow.matches;
  const roles = s.roles;
  const running = roles.filter((r) => r.state === "running").length;
  const heard = roles.reduce((sum, r) => sum + r.packets_in, 0);
  const sent = roles.reduce((sum, r) => sum + r.packets_out, 0);
  const lastAdvert = roles
    .map((r) => r.advert_at)
    .filter(Boolean)
    .sort()
    .pop();
  const used = (100 * s.airtime_used_s) / Math.max(0.001, s.airtime_limit_s);
  const ok = s.modem === "ok";
  const mhz = (s.frequency_hz / 1e6).toFixed(3);
  setTile("radio", {
    value: ok ? "On air" : s.modem,
    caption: short ? `${mhz} MHz` : `${mhz} MHz · power ${s.tx_power_dbm}`,
    warn: !ok,
    bright: ok,
  });
  // As a % of the hour: small figures keep two places so a few seconds still show.
  const hour = Math.max(0.001, s.airtime_window_s);
  const pct = (seconds, places) => `${+((100 * seconds) / hour).toFixed(places)}%`;
  const usedPct = (100 * s.airtime_used_s) / hour;
  setTile("airtime", {
    value: pct(s.airtime_used_s, usedPct < 1 ? 2 : 1),
    caption: short
      ? `of ${pct(s.airtime_limit_s, 1)}`
      : `of ${pct(s.airtime_limit_s, 1)} an hour`,
    run: used,
    warn: used >= 80,
  });
  // Item 17 AC7: the run is split by class, Urgent then Chat then Bulk, each its own shade;
  // near the limit it stays ember, as every warning does.
  const split = s.airtime_by_class;
  const run = document.querySelector('[data-tile="airtime"] .run');
  if (split && run) {
    const all = Math.max(0.001, split.urgent + split.chat + split.bulk);
    const u = (100 * split.urgent) / all;
    const c = u + (100 * split.chat) / all;
    run.style.background =
      used >= 80
        ? ""
        : `linear-gradient(to right, var(--split-urgent) 0 ${u}%, var(--split-chat) ${u}% ${c}%, var(--split-bulk) ${c}% 100%)`;
    for (const k of ["urgent", "chat", "bulk"])
      setText(
        document,
        `split-${k}`,
        `${pct(split[k], split[k] && (100 * split[k]) / hour < 1 ? 2 : 1)}`,
      );
    setText(document, "split-limit", `${pct(s.airtime_limit_s, 1)}`);
  }
  // Item 25 AC5: this hour's sends that found the channel busy, and what came of them.
  const l = s.listen;
  if (l) {
    setText(document, "listen-busy", `${l.busy} of ${l.sends} sends`);
    setText(
      document,
      "listen-wait",
      l.busy ? `${l.wait_avg_ms} ms avg · ${l.wait_max_ms} ms longest` : "none",
    );
    setText(document, "listen-forced", String(l.forced));
    setText(document, "listen-held", `${l.put_back} put back · ${l.dropped} dropped`);
    setText(document, "listen-failed", String(l.scan_failed));
  }
  // Item 18 AC8: this hour's floods avoided by sending direct, and relays not worth sending.
  if (s.relays) {
    const skipped = s.relays.skipped;
    setText(document, "floods-avoided", String(s.relays.floods_avoided));
    setText(
      document,
      "relays-skipped",
      skipped
        ? `${skipped.hop_limit} too many hops · ${skipped.already_relayed} already relayed`
        : "no repeater",
    );
  }
  setTile("roles", {
    value: short ? `${running}/${roles.length}` : `${running} running`,
    caption: short ? "running" : `of ${roles.length}`,
    run: roles.length ? (100 * running) / roles.length : 0,
    warn: running < roles.length,
  });
  setTile("heard", {
    value: String(heard),
    caption: short ? "packets" : "packets since start",
  });
  setTile("sent", {
    value: String(sent),
    caption: lastAdvert
      ? short
        ? lastAdvert.slice(0, 5)
        : `last advert ${lastAdvert}`
      : short
        ? "no advert"
        : "no advert yet",
  });
  setText(
    document,
    "roles-note",
    `${running} of ${roles.length} running · tap a role for its settings`,
  );
}

// The mark's mouth flashes when packets are heard (bright accent) or sent (ember resin) since the last update.
const mark = document.querySelector(".bv-mark");
const before = { heard: null, sent: null };
const flashTimers = {};
function flash(kind, total, className) {
  if (mark && before[kind] !== null && total > before[kind]) {
    mark.classList.add(className);
    clearTimeout(flashTimers[kind]);
    flashTimers[kind] = setTimeout(
      () => mark.classList.remove(className),
      1200,
    );
  }
  before[kind] = total;
}
function showActivity(snapshot) {
  flash(
    "heard",
    snapshot.roles.reduce((sum, role) => sum + role.packets_in, 0),
    "is-receiving",
  );
  flash(
    "sent",
    snapshot.roles.reduce((sum, role) => sum + role.packets_out, 0),
    "is-transmitting",
  );
}

// Item 30: the repeaters in range. Names are other nodes' own words, so only ever set as text.
const signalWord = (snr, levels) =>
  snr >= levels.good ? "🟢 Good" : snr >= levels.ok ? "🟠 OK" : "🔴 Weak";
const signal = (snr, levels) =>
  snr === null
    ? "unknown"
    : `${snr.toFixed(1)} dB ${signalWord(snr, levels)}`;
const hhmm = (at) => at.slice(0, 5);
const repeaterName = (r) =>
  r.name ? `${r.name} (${r.key.slice(0, 8)})` : r.key.slice(0, 8);
function row(term, detail) {
  const div = document.createElement("div");
  div.className = "wide";
  const dt = document.createElement("dt");
  const dd = document.createElement("dd");
  dt.textContent = term;
  dd.textContent = detail;
  div.append(dt, dd);
  return div;
}
let listed = "";
function showChecks(c, levels) {
  if (!c) return;
  setText(
    document,
    "find-state",
    c.answered === null
      ? "not yet"
      : `${hhmm(c.asked_at)} UTC · ${c.answered} answered${c.finding ? ", listening" : ""}`,
  );
  const k = c.check;
  setText(
    document,
    "check-state",
    !k
      ? "not yet"
      : `${hhmm(k.at)} UTC · ${repeaterName(k)} · ` +
          (k.state === "answered"
            ? `hears us ${signal(k.heard_us, levels)} · we hear it ${signal(k.we_heard, levels)}`
            : k.state),
  );
  const text = JSON.stringify([c.repeaters, levels]);
  if (text === listed) return;
  listed = text;
  const list = document.querySelector('[data-list="repeaters"]');
  const form = document.querySelector('[data-needs="repeaters"]');
  if (!list || !form) return;
  list.replaceChildren(
    ...(c.repeaters.length
      ? c.repeaters.map((r) =>
          row(
            repeaterName(r),
            `we hear it ${signal(r.we_heard, levels)} (${hhmm(r.we_heard_at)})` +
              (r.heard_us_at
                ? ` · hears us ${signal(r.heard_us, levels)} (${hhmm(r.heard_us_at)})`
                : ""),
          ),
        )
      : [row("None yet", "Find repeaters asks who is there")]),
  );
  const select = form.elements.repeater;
  const chosen = select.value;
  select.replaceChildren(
    ...c.repeaters.map((r) => new Option(repeaterName(r), r.key)),
  );
  if (c.repeaters.some((r) => r.key === chosen)) select.value = chosen;
  form.hidden = !c.repeaters.length;
}

// Item 26: banshee-v data received, and what was dropped, since the service started.
const dropped = {
  unknown: "unknown kind",
  malformed: "damaged",
  incomplete: "incomplete",
  conflict: "pieces disagreed",
  crowded: "too many at once",
  bad_signature: "bad signature",
  not_allowed: "wrong channel",
};
function showData(d) {
  if (!d) return;
  setText(document, "data-received", String(d.received));
  const reasons = Object.entries(d.dropped).map(
    ([reason, count]) => `${count} ${dropped[reason] || reason}`,
  );
  setText(document, "data-dropped", reasons.join(" · ") || "none");
  showReports(d.reports);
}

// Item 20: the last readings, position and status from each node.
const sender = (r) =>
  r.name
    ? `${r.name} (${r.sender})`
    : r.sender + (r.shared ? " (more than one node fits)" : "");
function reading([name, value], units) {
  const unit = units[name];
  if (unit === undefined) return `measurement ${name}: ${value}`;
  const gap = unit && !/^[%°]/.test(unit) ? " " : "";
  return `${name.replaceAll("_", " ")} ${value}${gap}${unit}`;
}
function reportText(r) {
  const place = r.position;
  return [
    hhmm(r.at),
    typeof r.status === "number" ? `status ${r.status}` : r.status,
    place &&
      `at ${place.latitude.toFixed(5)}, ${place.longitude.toFixed(5)}`,
    ...Object.entries(r.readings).map((one) => reading(one, r.units)),
  ]
    .filter(Boolean)
    .join(" · ");
}
let reported = "";
function showReports(reports) {
  const text = JSON.stringify(reports);
  const list = document.querySelector('[data-list="reports"]');
  if (!list || text === reported) return;
  reported = text;
  list.replaceChildren(
    ...(reports.length
      ? reports.map((r) =>
          row(
            `${sender(r)} · ${r.channel === null ? "to one node here" : r.channel}`,
            reportText(r),
          ),
        )
      : [row("None yet", "Readings, positions and statuses show here")]),
  );
}

// Item 21: files offered on private channels. Names are other people's words, only ever set as text.
let filesNow = null;
let filesShown = "";
const bytes = (n) => `${n.toLocaleString("en-GB")} byte${n === 1 ? "" : "s"}`;
function fileCost(size, f, node) {
  const pieces = Math.ceil(size / f.piece_bytes);
  const air = (pieces + Math.ceil(pieces / 4)) * f.piece_s;
  const allowed = f.allowance_s[node];
  const hours = allowed ? Math.floor(air / allowed) * (f.window_s / 3600) : 0;
  const over = hours >= 1 ? `, over about ${Math.round(hours)} hour${hours < 1.5 ? "" : "s"}` : "";
  return `up to ${Math.ceil(air)} s on the air${over}`;
}
function fileState(r) {
  if (r.state === "getting")
    return `${r.pieces} of ${r.needed} pieces${r.note ? ` · ${r.note}` : ""}`;
  if (r.note) return r.note;
  if (r.paused_min) return `Paused; carries on in about ${r.paused_min} min`;
  if (r.to_send) return `Sending; ${r.to_send} pieces to go`;
  if (r.mine) return "Offered by you";
  return r.state === "ready" ? "Here, ready to save" : "Not fetched";
}
function fileRow(r) {
  const item = document.createElement("li");
  const what = document.createElement("span");
  const name = document.createElement("b");
  name.textContent = r.name;
  what.append(
    name,
    ` · ${bytes(r.size)} · ${r.channel} · ${hhmm(r.at)} UTC · ${fileState(r)}`,
  );
  item.append(what);
  const press = {
    offered: [["get", "Get"], ["remove", "Remove"]],
    failed: [["get", "Get"], ["remove", "Remove"]],
    getting: [["cancel", "Cancel"]],
    ready: [...(r.mine ? [] : [["save", "Save"]]), ["remove", "Remove"]],
  }[r.state];
  for (const [action, label] of press) {
    const button = document.createElement("button");
    button.type = "submit";
    button.name = "id";
    button.value = r.id;
    button.formAction = `/files/${action}`;
    button.textContent = label;
    button.setAttribute("aria-label", `${label} ${r.name}`);
    if (action === "remove" || action === "cancel") button.className = "quiet";
    item.append(button);
  }
  return item;
}
function showFiles(f) {
  if (!f) return;
  filesNow = f;
  const list = document.querySelector('[data-list="files"]');
  const text = JSON.stringify(f.list);
  if (!list || text === filesShown) return;
  filesShown = text;
  const waiting = f.list.filter((r) => r.state === "offered").length;
  setText(
    document,
    "files-note",
    waiting ? `${waiting} offered to you` : "between banshee-v systems",
  );
  const none = document.createElement("li");
  none.textContent = "None yet. Files show here for 24 hours.";
  list.replaceChildren(...(f.list.length ? f.list.map(fileRow) : [none]));
}

// A photo is drawn again, small enough to send; that also leaves its location out.
const canvasBlob = (canvas, type, quality) =>
  new Promise((done) => canvas.toBlob(done, type, quality));
async function shrink(photo, canvas, most) {
  const picture = await createImageBitmap(photo);
  for (const side of [480, 400, 320, 256, 200, 160, 120, 80]) {
    const scale = Math.min(1, side / Math.max(picture.width, picture.height));
    canvas.width = Math.max(1, Math.round(picture.width * scale));
    canvas.height = Math.max(1, Math.round(picture.height * scale));
    const pen = canvas.getContext("2d");
    pen.fillStyle = "#fff";
    pen.fillRect(0, 0, canvas.width, canvas.height);
    pen.drawImage(picture, 0, 0, canvas.width, canvas.height);
    for (const quality of [0.6, 0.4, 0.25]) {
      let blob = await canvasBlob(canvas, "image/webp", quality);
      if (blob?.type !== "image/webp")
        blob = await canvasBlob(canvas, "image/jpeg", quality);
      if (blob && blob.size <= most) return blob;
    }
  }
  throw new Error("too big");
}
for (const input of document.querySelectorAll('input[type="file"][name="file"]')) {
  const form = input.form;
  const button = form.querySelector('button[type="submit"]');
  const preview = form.querySelector("[data-preview]");
  const hint = form.querySelector('[data-f="file-cost"]').textContent;
  const say = (text) => setText(form, "file-cost", text);
  const cost = () => {
    const file = input.files[0];
    if (!file || !filesNow) return say(hint);
    const fits = file.size && file.size <= filesNow.max_bytes;
    button.disabled = !fits;
    return say(
      fits
        ? `${file.name}: ${bytes(file.size)}, ${fileCost(file.size, filesNow, form.elements.node.value)}`
        : `${bytes(file.size)} is ${file.size ? "too big" : "empty"}; at most ${bytes(filesNow.max_bytes)}.`,
    );
  };
  input.addEventListener("change", async () => {
    preview.hidden = true;
    button.disabled = false;
    const file = input.files[0];
    if (file && filesNow && /^image\/(?!svg)/.test(file.type)) {
      button.disabled = true;
      say("Shrinking the photo");
      try {
        const small = await shrink(file, preview, filesNow.max_bytes);
        if (input.files[0] !== file) return; // Another was chosen meanwhile.
        const ending = small.type === "image/webp" ? ".webp" : ".jpg";
        const swap = new DataTransfer();
        const name = file.name.replace(/\.[^.]*$/, "") + ending;
        swap.items.add(new File([small], name, { type: small.type }));
        input.files = swap.files;
        preview.hidden = false;
      } catch {
        if (input.files[0] !== file) return;
        input.value = ""; // Never send the original: it may say where it was taken.
        button.disabled = false;
        say("That photo can't be read or shrunk here. Try a JPEG or PNG.");
        return;
      }
    }
    cost();
  });
  form.elements.node.addEventListener("change", cost);
}

// What the layer's features saved: the day's figure, this hour's, and what it is made of.
function showSavings(savings) {
  if (!savings) return;
  const { hour, day } = savings;
  const count = (n) => n.toLocaleString("en-GB");
  const seconds = (s) => `${s.toFixed(s && s < 100 ? 1 : 0)} s`;
  const size = (n) => (n < 1000 ? `${n} bytes` : `${(n / 1000).toFixed(1)} KB`);
  const sent = (s) => s.compact_sent + s.notes_sent + s.chat_sent;
  const heard = (s) => s.compact_heard + s.notes_heard + s.chat_heard;
  const put = (key, value, inHour, more) => {
    setText(document, `saved-${key}`, value);
    setText(document, `saved-${key}-hour`, `${inHour} this hour`);
    setText(document, `saved-${key}-more`, more);
  };
  put(
    "airtime",
    seconds(day.airtime_s),
    seconds(hour.airtime_s),
    `${size(day.bytes)} fewer`,
  );
  put(
    "messages",
    count(sent(day) + heard(day)),
    count(sent(hour) + heard(hour)),
    `${count(sent(day))} sent, ${count(heard(day))} heard`,
  );
  put("floods", count(day.floods_avoided), count(hour.floods_avoided), "sent direct");
  if (day.relays_skipped === null) {
    setText(document, "saved-relays", "-");
    setText(document, "saved-relays-hour", "no repeater");
    setText(document, "saved-relays-more", "");
  } else {
    put(
      "relays",
      count(day.relays_skipped),
      count(hour.relays_skipped),
      "by your repeater",
    );
  }
  put("busy", count(day.busy), count(hour.busy), "waited first");
}

function show(snapshot) {
  showActivity(snapshot);
  showStrip(snapshot);
  showChecks(snapshot.checks, snapshot.signal_levels);
  showData(snapshot.data);
  showSavings(snapshot.savings);
  showFiles(snapshot.files);
  for (const role of snapshot.roles) {
    for (const el of document.querySelectorAll(
      `[data-role="${CSS.escape(role.name)}"]`,
    ))
      showRole(el, role, snapshot.airtime_limit_s);
  }
}

// Tiles open their panel under the grid; one panel is open at a time, and opening the same one again closes it.
function openPanel(key) {
  for (const panel of document.querySelectorAll("[data-panel]")) {
    const open = panel.dataset.panel === key && panel.hidden;
    panel.hidden = !open;
    if (open) panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  for (const opener of document.querySelectorAll("[data-opens]")) {
    const open = !document.querySelector(
      `[data-panel="${CSS.escape(opener.dataset.opens)}"]`,
    )?.hidden;
    opener.setAttribute("aria-expanded", String(open));
    opener.closest(".device")?.classList.toggle("open", open);
  }
}
for (const opener of document.querySelectorAll("[data-opens]")) {
  opener.addEventListener("click", () => openPanel(opener.dataset.opens));
}

const live = document.querySelector('[data-f="live"]');
// Custom radio settings show only when Custom is the chosen preset.
for (const picker of document.querySelectorAll('select[name="preset"]')) {
  const custom = picker.form.querySelector("[data-custom]");
  const sync = () => {
    if (custom) custom.hidden = picker.value !== "custom";
  };
  picker.addEventListener("change", sync);
  sync();
}

// A room server's passwords show, and are required, only when Room server is the kind.
for (const kind of document.querySelectorAll('select[name="kind"]')) {
  const room = kind.form.querySelector("[data-room]");
  const sync = () => {
    if (!room) return;
    room.hidden = !["room_server", "repeater"].includes(kind.value);
    for (const input of room.querySelectorAll("input"))
      input.disabled = room.hidden;
  };
  kind.addEventListener("change", sync);
  sync();
}

const source = new EventSource("/events");
source.onmessage = (event) => {
  show(JSON.parse(event.data));
  live.textContent = "Live";
  live.className = "live";
};
source.onerror = () => {
  live.textContent = "Reconnecting";
  live.className = "live lost";
};

// Each form's reply is shown beside its own button.
function noteFor(form) {
  let note = form.querySelector(
    ':scope > [data-f="message"], :scope > .act-row > [data-f="message"]',
  );
  if (!note) {
    note = document.createElement("p");
    note.dataset.f = "message";
    note.setAttribute("role", "status");
    note.setAttribute("aria-live", "polite");
    const buttons = form.querySelectorAll(':scope > button[type="submit"]');
    if (buttons.length) {
      const row = document.createElement("div");
      row.className = "act-row";
      buttons[0].replaceWith(row);
      row.append(...buttons, note);
    }
  }
  return note;
}

// After a save the form keeps what was saved; only passwords, keys and files are cleared.
function settle(form) {
  for (const el of form.elements) {
    if (el.type === "password" || el.type === "file" || "clear" in el.dataset) {
      el.value = "";
      if (el.type === "file") el.dispatchEvent(new Event("change"));
    } else if (el.tagName === "SELECT")
      for (const option of el.options) option.defaultSelected = option.selected;
    else if ("defaultValue" in el) el.defaultValue = el.value;
  }
}

for (const form of document.querySelectorAll("form.act")) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) return;
    const button = event.submitter || form.querySelector("button");
    const note = noteFor(form);
    const submitter = event.submitter;
    const body = new FormData(form, submitter); // First: a disabled button's value is left out.
    button.disabled = true;
    try {
      // A button's own formaction, if it has one (formAction alone falls back to the page).
      const action = submitter?.hasAttribute("formaction")
        ? submitter.formAction
        : form.action;
      const response = await fetch(action, {
        method: "POST",
        headers: { "X-CSRF": form.elements.csrf.value },
        body,
        credentials: "same-origin",
      });
      if (response.status === 401 || response.status === 403)
        window.location.reload();
      const saved = response.headers.get("Content-Disposition") || "";
      if (response.ok && saved.startsWith("attachment")) {
        // A file to keep: save it under the name the screen gave it.
        const name = /filename\*=UTF-8''([^;]+)/.exec(saved);
        const link = document.createElement("a");
        link.href = URL.createObjectURL(await response.blob());
        link.download = name ? decodeURIComponent(name[1]) : "download";
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      }
      const reply = response.headers
        .get("Content-Type")
        ?.startsWith("application/json")
        ? await response.json()
        : null;
      if (note) {
        note.textContent =
          reply?.message ||
          (response.ok ? "" : "That did not work; try again.");
        note.className = "note" + (response.ok ? "" : " bad");
      }
      const shown = form.querySelector('[data-f="key"]');
      if (shown && reply?.key) shown.textContent = reply.key;
      if (response.ok) settle(form);
      if (reply?.reload) setTimeout(() => window.location.reload(), 1200);
    } finally {
      button.disabled = false;
    }
  });
}

// Item 32: Send asks first, in the tile; Send now sends. The id made for a confirmation stays until
// the server has answered, so trying again after a lost connection cannot send it twice.
for (const form of document.querySelectorAll("form.say")) {
  const { channel, text } = form.elements;
  const sure = form.querySelector(".say-sure");
  const now = form.querySelector('[data-say="now"]');
  let once = "";
  const changed = () => {
    once = "";
    closeSay(form);
    noteSay(form, "");
    countSay(form);
  };
  channel.addEventListener("change", changed);
  text.addEventListener("input", () => {
    if (/[\r\n]/.test(text.value)) text.value = text.value.replace(/[\r\n]+/g, " ");
    changed();
  });
  text.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    form.requestSubmit();
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (form.dataset.sending) return;
    if (!sayText(form)) return noteSay(form, "Type a message first.", true);
    noteSay(form, "");
    setText(
      form,
      "say-sure",
      `Send to ${channel.selectedOptions[0].text} as ${form.dataset.node}? Everyone on it will see this, and it can't be taken back.`,
    );
    form.querySelector('[data-say="ask"]').hidden = true;
    sure.hidden = false;
    now.focus();
  });
  form.querySelector('[data-say="cancel"]').addEventListener("click", () => {
    closeSay(form);
    text.focus();
  });
  now.addEventListener("click", async () => {
    if (form.dataset.sending) return;
    once ||= Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
      b.toString(16).padStart(2, "0"),
    ).join("");
    const body = new FormData(form);
    body.set("once", once);
    const buttons = sure.querySelectorAll("button");
    form.dataset.sending = "yes";
    channel.disabled = text.disabled = true;
    for (const button of buttons) button.disabled = true;
    noteSay(form, "Sending…");
    try {
      const response = await fetch(form.action, {
        method: "POST",
        headers: { "X-CSRF": form.elements.csrf.value },
        body,
        credentials: "same-origin",
      });
      if (response.status === 401 || response.status === 403)
        return window.location.reload();
      const reply = await response.json();
      once = "";
      if (response.ok) text.value = "";
      noteSay(form, reply.message, !response.ok);
    } catch {
      noteSay(
        form,
        "Not known if it was sent: banshee-v did not answer. Trying again here won't send it twice.",
        true,
      );
    } finally {
      delete form.dataset.sending;
      channel.disabled = text.disabled = false;
      for (const button of buttons) button.disabled = false;
      closeSay(form);
      countSay(form);
    }
  });
}

// Item 33: each kind of channel shows only the boxes it needs.
const CHANNEL_HINTS = {
  public: "Adds Public back if it is missing.",
  hashtag: "The key comes from the name. Type it exactly: capitals make a different channel.",
  join: "Ask someone on the channel for its name and key.",
  create: "banshee-v makes a random key. Use Show key to share it.",
};
for (const form of document.querySelectorAll("form.add-channel")) {
  const { kind, name, key } = form.elements;
  const sync = () => {
    for (const [input, wanted] of [
      [name, kind.value !== "public"],
      [key, kind.value === "join"],
    ]) {
      input.disabled = !wanted;
      input.closest(".field").hidden = !wanted;
    }
    name.placeholder = kind.value === "hashtag" ? "#football" : "";
    setText(form, "channel-hint", CHANNEL_HINTS[kind.value]);
  };
  kind.addEventListener("change", sync);
  sync();
}

// Free-port buttons fill the port box of their own form.
document.addEventListener("click", (event) => {
  const pick = event.target.closest("[data-port]");
  if (!pick) return;
  const input = pick.closest(".field").querySelector("input");
  input.value = pick.dataset.port;
  input.focus();
});
