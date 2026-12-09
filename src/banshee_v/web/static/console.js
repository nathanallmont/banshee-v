// banshee-v console: figures arrive pushed over server-sent events; nothing here polls.
"use strict";

const fmt = {
  airtime_s: (r) => r.airtime_s.toFixed(2),
  share: (r) => (r.share * 100).toFixed(1) + "%",
  node_name: (r) => r.node_name || "-",
};

function setText(root, field, text) {
  const el = root.querySelector(`[data-f="${field}"]`);
  if (el && el.textContent !== text) el.textContent = text;
}

function showRole(card, role) {
  for (const key of ["state", "node_name", "port", "packets_in", "packets_out", "airtime_s", "share"]) {
    setText(card, key, fmt[key] ? fmt[key](role) : String(role[key]));
  }
  const state = card.querySelector('[data-f="state"]');
  state.className = "state " + (role.state === "running" ? "on" : "off") + (role.stale ? " stale" : "");
  for (const button of card.querySelectorAll("[data-show]")) {
    const wanted = button.dataset.show === "running" ? role.state === "running" : role.state !== "running";
    button.closest("form").hidden = !wanted;
  }
}

// The mark's mouth turns ember resin briefly whenever a role has sent since the last update.
const mark = document.querySelector(".bv-mark");
let sentBefore = null;
let markTimer = 0;
function showSending(snapshot) {
  const sent = snapshot.roles.reduce((sum, role) => sum + role.packets_out, 0);
  if (mark && sentBefore !== null && sent > sentBefore) {
    mark.classList.add("is-transmitting");
    clearTimeout(markTimer);
    markTimer = setTimeout(() => mark.classList.remove("is-transmitting"), 700);
  }
  sentBefore = sent;
}

function show(snapshot) {
  showSending(snapshot);
  setText(document, "modem", snapshot.modem);
  setText(document, "frequency", (snapshot.frequency_hz / 1e6).toFixed(3));
  setText(document, "tx_power_dbm", String(snapshot.tx_power_dbm));
  setText(document, "airtime", `${snapshot.airtime_used_s.toFixed(1)} / ${snapshot.airtime_limit_s.toFixed(0)}`);
  for (const role of snapshot.roles) {
    const card = document.querySelector(`[data-role="${CSS.escape(role.name)}"]`);
    if (card) showRole(card, role);
  }
}

const live = document.querySelector('[data-f="live"]');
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

for (const form of document.querySelectorAll("form.act")) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) return;
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const response = await fetch(form.action, {
        method: "POST",
        headers: { "X-CSRF": form.elements.csrf.value },
        credentials: "same-origin",
      });
      if (response.status === 401 || response.status === 403) window.location.reload();
    } finally {
      button.disabled = false;
    }
  });
}
