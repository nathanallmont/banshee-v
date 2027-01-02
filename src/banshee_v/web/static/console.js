// banshee-v console: figures arrive pushed over server-sent events; nothing here polls.
"use strict";

const fmt = {
  airtime_s: (r) => r.airtime_s.toFixed(2),
  share: (r) => (r.share * 100).toFixed(1) + "%",
  node_name: (r) => r.node_name || r.name,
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

function showRole(el, role, limit) {
  const running = role.state === "running";
  for (const key of [
    "node_name",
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
  if (role.bot) {
    const bot = role.bot;
    const notes = [];
    if (bot.problem) notes.push(bot.problem);
    for (const name of bot.missing_channels || []) notes.push(`not on the channel ${name}`);
    if (bot.limited_today) notes.push(`${bot.limited_today} held back by the limits today`);
    if (bot.refused_today) notes.push(`${bot.refused_today} refused by the radio today`);
    if (bot.dropped_today) notes.push(`${bot.dropped_today} dropped, too many at once`);
    setText(el, "bot-ran", bot.last_ran || "not yet");
    setText(el, "bot-today", `ran ${bot.runs_today || 0} · sent ${bot.sent_today || 0}`);
    setText(el, "bot-problem", notes.join(" · ") || "nothing");
  }
  if (role.app) {
    setText(el, "app-state", role.app.connected ? "connected" : "not connected");
    setText(el, "app-active", role.app.last_active || "not yet");
    setText(el, "app-held", `${role.app.held} · ${role.app.dropped} dropped`);
  }
  showConnections(el, role.connections);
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
  // Item 24 AC4: sends refused in the last hour, on the tile only when there are any.
  if (role.refused_hour !== null) {
    setText(el, "refused_hour", String(role.refused_hour));
    const refusals = el.querySelector('[data-f="refused"]');
    if (refusals) {
      setText(el, "refused", ` · ${role.refused_hour} refused`);
      refusals.hidden = !role.refused_hour;
    }
  }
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
  const lastAdvert = s.last_advert;
  const used = (100 * s.airtime_used_s) / Math.max(0.001, s.airtime_limit_s);
  const ok = s.modem === "ok";
  const mhz = (s.frequency_hz / 1e6).toFixed(3);
  setTile("radio", {
    value: ok ? "On air" : s.modem === "not connected" ? "Lost" : s.modem,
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

// Item 12: other nodes that carry the banshee-v tag. Names are their own words, only ever set as text.
let taggedShown = "";
function taggedText(n, levels) {
  const parts = [];
  if (n.kind) parts.push(n.kind);
  if (n.hops === 0) parts.push(`direct, ${signal(n.snr, levels)}`);
  else if (n.hops) parts.push(`${n.hops} repeater${n.hops > 1 ? "s" : ""} away`);
  const today = new Date().toISOString().slice(0, 10);
  parts.push(
    n.at === null
      ? "heard before names were kept"
      : n.at.startsWith(today)
        ? `heard ${n.at.slice(11, 16)}`
        : `heard ${n.at.slice(0, 10)} ${n.at.slice(11, 16)}`,
  );
  return parts.join(" · ");
}
function showTagged(t, levels) {
  const list = document.querySelector('[data-list="tagged"]');
  const text = JSON.stringify([t, levels]);
  if (!t || !list || text === taggedShown) return;
  taggedShown = text;
  const more = t.count > t.nodes.length ? `, the latest ${t.nodes.length} shown` : "";
  setText(
    document,
    "tagged-note",
    `${t.count} other node${t.count === 1 ? "" : "s"} heard${more}.`,
  );
  list.replaceChildren(
    ...(t.nodes.length
      ? t.nodes.map((n) => row(repeaterName(n), taggedText(n, levels)))
      : [row("None yet", "Shows when one is heard")]),
  );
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

// Item 22: the link to another site. Its nodes' names are other people's words, set as text.
const linkStates = {
  off: "Off",
  waiting: "Waiting for the other site",
  up: "Up",
  down: "Down",
};
// Item 34: whether ordinary radios near one site can message those near the other.
const areaStates = {
  off: "No",
  no_repeater: "Needs a repeater here",
  no_radio: "No radio here",
  waiting: "Waiting for the other site",
  on: "Yes",
};
// Item 34 AC12: why a packet for the other area, or from it, was not sent on.
const areaRefusals = {
  heard: "Already heard here",
  late: "Held up on the way",
  airtime: "Airtime limit reached",
  too_many: "Too many at once",
  not_needed: "Passed on by another repeater, or too many hops",
  not_allowed: "Not a kind that may cross",
  line: "Internet link too slow",
  radio: "Radio could not send",
};
const nodeKinds = { 1: "Companion", 2: "Repeater", 3: "Room server", 4: "Sensor" };
function showAreas(a) {
  const half = (term, detail) => {
    const div = row(term, detail);
    div.className = "half"; // Two to a line, as an area may have many nodes.
    return div;
  };
  const refused = Object.entries(a.refused).sort((x, y) => y[1] - x[1]);
  setText(document, "area-over", String(a.over));
  setText(document, "area-came", String(a.came));
  setText(document, "area-kept", String(a.kept));
  setText(document, "area-refused", String(refused.reduce((n, [, m]) => n + m, 0)));
  document
    .querySelector('[data-list="area-refused"]')
    .replaceChildren(...refused.map(([why, n]) => half(areaRefusals[why] || why, String(n))));
  const kind = (n) => `${nodeKinds[n.kind] || "Node"} ${n.key}`;
  const more = (list) => list.count - list.nodes.length;
  setText(document, "area-here", `In this area: ${a.here.count}`);
  const here = a.here.nodes.map((n) => half(n.name || "No name", kind(n)));
  if (more(a.here) > 0) here.push(half("And more", String(more(a.here))));
  document.querySelector('[data-list="area-here"]').replaceChildren(...here);
  setText(document, "area-there", `In the other area: ${a.there.count}`);
  const there = a.there.nodes.map((n) => {
    const item = document.createElement("li");
    const what = document.createElement("span");
    const name = document.createElement("b");
    name.textContent = n.name || "No name";
    what.append(name, ` · ${kind(n)}`);
    if (n.announced) what.append(` · announced ${n.announced}`);
    else if (n.picked) what.append(" · to be announced");
    const button = document.createElement("button");
    button.type = "submit";
    button.name = "key";
    button.value = n.id;
    button.formAction = n.picked ? "/link/announce/stop" : "/link/announce";
    button.textContent = n.picked ? "Stop announcing" : "Announce here";
    button.setAttribute("aria-label", `${button.textContent}: ${name.textContent}`);
    if (n.picked) button.className = "quiet";
    item.append(what, button);
    return item;
  });
  if (more(a.there) > 0) {
    const item = document.createElement("li");
    item.textContent = `And ${more(a.there)} more`;
    there.push(item);
  }
  document.querySelector('[data-list="area-there"]').replaceChildren(...there);
}
let linkShown = "";
function showLink(l) {
  if (!l || !document.querySelector('[data-panel="link"]')) return;
  const text = JSON.stringify(l);
  if (text === linkShown) return;
  linkShown = text;
  setText(document, "link-state", linkStates[l.state]);
  setText(document, "link-since", l.since || "-");
  setText(document, "link-sent", String(l.sent));
  setText(document, "link-received", String(l.received));
  setText(document, "link-airtime", `${l.airtime_s.toFixed(1)} s`);
  const says = l.note && `${l.note[0].toUpperCase()}${l.note.slice(1)}.`;
  setText(document, "link-says", says);
  const off = "messages to another site by internet";
  setText(document, "link-note", l.state === "off" ? off : linkStates[l.state]);
  setText(document, "link-carries", areaStates[l.carries]);
  const linked = l.state === "up" || l.state === "down";
  const parts = [l.state];
  if (l.nodes.length) parts.push("nodes");
  if (linked) parts.push(l.shares ? "unshare" : "share");
  if (linked && l.shares) parts.push("areas");
  showAreas(l.areas);
  for (const part of document.querySelectorAll("[data-link]")) {
    const show = part.dataset.link.split(" ").some((p) => parts.includes(p));
    if (show && part.hidden) {
      setText(part, "message", "");
      setText(part, "key", ""); // A code from the last link is no use now.
    }
    part.hidden = !show;
  }
  document
    .querySelector('[data-list="link-nodes"]')
    .replaceChildren(...l.nodes.map((n) => row(n.name, n.key)));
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

// Item 24: alerts, this computer, and the charts. Names in alerts are set as text only.
const when = (seconds) =>
  new Date(seconds * 1000).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
  });
const times = (n) => (n > 1 ? ` · ${n} times` : "");
function alertRow(a) {
  const item = document.createElement("li");
  const text = document.createElement("b");
  text.textContent = a.text;
  const at = document.createElement("span");
  at.textContent =
    a.cleared === null
      ? `since ${when(a.started)}`
      : a.cleared - a.started < 60
        ? when(a.started) + times(a.count)
        : `${when(a.started)} to ${when(a.cleared)}${times(a.count)}`;
  item.append(text, at);
  item.classList.toggle("on", a.cleared === null);
  return item;
}
let alertsRevision = null;
let alertsListed = null;
function showAlerts(alerts) {
  if (!alerts) return;
  if (alerts.revision !== alertsRevision) {
    alertsRevision = alerts.revision;
    const now = document.querySelector('[data-list="alerts-now"]');
    now.replaceChildren(...alerts.active.map(alertRow));
    now.hidden = !alerts.active.length;
    setText(document, "alerts-note", alerts.active.length ? `${alerts.active.length} now` : "none now");
  }
  listAlerts();
}
async function listAlerts() {
  const panel = document.querySelector('[data-panel="alerts"]');
  if (!panel || panel.hidden || alertsListed === alertsRevision) return;
  const asked = (alertsListed = alertsRevision);
  const list = panel.querySelector('[data-list="alerts"]');
  try {
    const response = await fetch("/alerts");
    const { alerts } = await response.json();
    if (asked !== alertsListed) return;
    const none = document.createElement("li");
    none.textContent = "None yet.";
    list.replaceChildren(...(alerts.length ? alerts.map(alertRow) : [none]));
  } catch {
    if (asked === alertsListed) alertsListed = null; // Tried again with the next figures.
  }
}

const gigabytes = (n) => (n / 1e9).toFixed(n < 1e10 ? 1 : 0);
function duration(seconds) {
  const hours = Math.floor(seconds / 3600);
  if (hours >= 48) return `${Math.floor(hours / 24)} days`;
  return hours ? `${hours} h` : `${Math.floor(seconds / 60)} min`;
}
function showHost(h) {
  if (!h) return;
  const put = (key, value, more, warn = false) => {
    setText(document, `host-${key}`, value);
    setText(document, `host-${key}-more`, more);
    document.querySelector(`[data-host="${key}"]`)?.classList.toggle("warn", warn);
  };
  const figure = (n, unit) => (n === null ? "-" : `${Math.round(n)}${unit}`);
  const missing = "not reported";
  put("cpu", figure(h.cpu, "%"), "last minute");
  put(
    "memory",
    figure(h.memory, "%"),
    h.memory_total ? `of ${gigabytes(h.memory_total)} GB` : missing,
  );
  put("temperature", figure(h.temperature, " °C"), h.temperature === null ? missing : "processor");
  const known = h.low_power !== null || h.throttled !== null;
  put(
    "power",
    h.low_power ? "Weak" : h.throttled ? "Slowed" : known ? "OK" : "-",
    h.low_power ? "supply too weak" : h.throttled ? "by heat or power" : known ? "full speed" : missing,
    Boolean(h.low_power || h.throttled),
  );
  put("disk", figure(h.disk_free, "%"), h.disk_free_bytes === null ? missing : `${gigabytes(h.disk_free_bytes)} GB`);
  put("uptime", h.uptime_s === null ? "-" : duration(h.uptime_s), h.uptime_s === null ? missing : "since it started");
}

const SVG = "http://www.w3.org/2000/svg";
const PLOT = { width: 480, height: 120, left: 4, right: 476, top: 8, bottom: 112 };
function draw(tag, attributes, parent) {
  const el = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
  parent.append(el);
  return el;
}
const units = {
  heard: (n) => n.toLocaleString("en-GB"),
  sent: (n) => n.toLocaleString("en-GB"),
  refused: (n) => n.toLocaleString("en-GB"),
  airtime_s: (n) => `${n.toFixed(1)} s`,
  cpu: (n) => `${n.toFixed(0)}%`,
  memory: (n) => `${n.toFixed(0)}%`,
  disk_free: (n) => `${n.toFixed(1)}%`,
  temperature: (n) => `${n.toFixed(0)} °C`,
};
const counted = ["heard", "sent", "airtime_s", "refused"]; // Added up; the rest are readings.
const perStep = { 5: "5 min", 60: "hour", 180: "3 hours" };
function chart(figure, data, down) {
  const key = figure.dataset.chart;
  const values = data[key];
  const say = units[key];
  const known = values.filter((n) => n !== null);
  const readout = figure.querySelector("[data-readout]");
  const box = figure.querySelector("[data-plot]");
  const label = figure.querySelector("figcaption span").textContent;
  if (!known.length) {
    readout.textContent = "nothing kept yet";
    box.replaceChildren();
    return;
  }
  const adds = counted.includes(key);
  const most = Math.max(...known);
  const least = Math.min(...known);
  const total = known.reduce((sum, n) => sum + n, 0);
  const summary = adds
    ? `${say(total)} in all · most ${say(most)} in ${perStep[data.step_min]}`
    : `${say(least)} to ${say(most)}`;
  readout.textContent = summary;
  // Counts start at 0; percentages run 0 to 100; heat gets a fixed span wide enough for any board.
  const top = adds ? Math.max(most, 1) : key === "temperature" ? Math.max(100, most) : 100;
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", `0 0 ${PLOT.width} ${PLOT.height}`);
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("role", "img");
  svg.setAttribute("tabindex", "0");
  svg.setAttribute("aria-label", `${label}: ${summary}. Left and right arrows read each point.`);
  const step = (PLOT.right - PLOT.left) / values.length;
  const x = (i) => PLOT.left + (i + 0.5) * step;
  const y = (n) => PLOT.bottom - (n / top) * (PLOT.bottom - PLOT.top);
  data.down.forEach((off, i) => {
    if (off)
      draw("rect", { class: "off", x: PLOT.left + i * step, y: PLOT.top, width: step, height: PLOT.bottom - PLOT.top }, svg);
  });
  for (const part of [0, 0.5, 1]) {
    const at = PLOT.bottom - part * (PLOT.bottom - PLOT.top);
    draw("line", { class: part ? "grid" : "base", x1: PLOT.left, x2: PLOT.right, y1: at, y2: at }, svg);
  }
  // One line for each run of points, so a gap in the record stays a gap.
  for (let i = 0; i < values.length; i++) {
    if (values[i] === null) continue;
    const from = i;
    let line = "";
    for (; i < values.length && values[i] !== null; i++)
      line += `${line ? "L" : "M"}${x(i).toFixed(1)} ${y(values[i]).toFixed(1)}`;
    if (i - from === 1) line += `h${Math.max(step, 2).toFixed(1)}`;
    if (adds)
      draw("path", { class: "area", d: `${line}L${x(i - 1).toFixed(1)} ${PLOT.bottom}L${x(from).toFixed(1)} ${PLOT.bottom}Z` }, svg);
    draw("path", { class: "line", d: line }, svg);
  }
  const cursor = draw("line", { class: "cursor", y1: PLOT.top, y2: PLOT.bottom, visibility: "hidden" }, svg);
  let at = null;
  const read = (i) => {
    at = i === null ? null : Math.max(0, Math.min(values.length - 1, i));
    if (at === null) {
      cursor.setAttribute("visibility", "hidden");
      readout.textContent = summary;
      return;
    }
    cursor.setAttribute("x1", x(at));
    cursor.setAttribute("x2", x(at));
    cursor.setAttribute("visibility", "visible");
    const value = values[at] === null ? "nothing kept" : say(values[at]);
    const off = data.down[at] ? ` · ${down}` : "";
    readout.textContent = `${when(data.start + at * data.step_min * 60)} · ${value}${off}`;
  };
  svg.addEventListener("pointermove", (event) => {
    const place = svg.getBoundingClientRect();
    const across = ((event.clientX - place.left) / place.width) * PLOT.width;
    read(Math.floor((across - PLOT.left) / step));
  });
  svg.addEventListener("pointerleave", () => read(null));
  svg.addEventListener("blur", () => read(null));
  svg.addEventListener("keydown", (event) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!move) return;
    event.preventDefault();
    read(at === null ? values.length - 1 : at + move);
  });
  const axis = document.createElement("div");
  axis.className = "axis";
  for (const seconds of [data.start, data.start + values.length * data.step_min * 60]) {
    const end = document.createElement("span");
    end.textContent = when(seconds);
    axis.append(end);
  }
  const scale = document.createElement("span");
  scale.className = "top";
  scale.textContent = say(top).replace(".0", "");
  box.replaceChildren(scale, svg, axis);
}
async function loadHistory(box, span) {
  box.dataset.span = span;
  for (const pick of box.querySelectorAll("[data-span]"))
    pick.setAttribute("aria-pressed", String(pick.dataset.span === span));
  const says = box.querySelector('[data-f="history-says"]');
  let failed = "The history can't be read just now.";
  try {
    const response = await fetch(`${box.dataset.history}?span=${span}`);
    const data = await response.json();
    if (box.dataset.span !== span) return; // Another span was picked meanwhile.
    if (response.ok) {
      failed = "";
      for (const figure of box.querySelectorAll("[data-chart]"))
        chart(figure, data, box.dataset.down);
      box.querySelector("[data-shaded]").hidden = !data.down.includes(true);
    } else failed = data.message || failed;
  } catch {
    if (box.dataset.span !== span) return;
  }
  says.textContent = failed;
  says.hidden = !failed;
}
for (const box of document.querySelectorAll("[data-history]"))
  box.addEventListener("click", (event) => {
    const pick = event.target.closest("[data-span]");
    if (pick && pick !== box) loadHistory(box, pick.dataset.span);
  });

function show(snapshot) {
  showActivity(snapshot);
  showStrip(snapshot);
  showChecks(snapshot.checks, snapshot.signal_levels);
  showTagged(snapshot.tagged, snapshot.signal_levels);
  showData(snapshot.data);
  showSavings(snapshot.savings);
  showFiles(snapshot.files);
  showLink(snapshot.link);
  showAlerts(snapshot.alerts);
  showHost(snapshot.host);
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
    if (!open) continue;
    panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    const history = panel.querySelector("[data-history]");
    if (history) loadHistory(history, history.dataset.span || "day");
    if (key === "alerts") listAlerts();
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

// The passwords show, and are required, only for a room server or a repeater.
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

let source;
function listen() {
  source = new EventSource("/events");
  source.onmessage = (event) => {
    show(JSON.parse(event.data));
    live.textContent = "Live";
    live.className = "live";
  };
  source.onerror = () => {
    live.textContent = "Reconnecting";
    live.className = "live lost";
    // The browser tries again by itself, unless it was refused: then it gives up for good.
    if (source.readyState === EventSource.CLOSED) setTimeout(relisten, 3000);
  };
}
async function relisten() {
  const home = await fetch("/", { redirect: "manual" }).catch(() => null);
  if (home?.type === "opaqueredirect") window.location.reload(); // Signed out: to sign-in.
  else listen();
}
listen();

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
    } catch {
      if (note) {
        note.textContent = "No answer from banshee-v. Reload to see if it was saved.";
        note.className = "note bad";
      }
    } finally {
      button.disabled = false;
    }
  });
}

// Free-port buttons fill the port box of their own form.
document.addEventListener("click", (event) => {
  const pick = event.target.closest("[data-port]");
  if (!pick) return;
  const input = pick.closest(".field").querySelector("input");
  input.value = pick.dataset.port;
  input.focus();
});
