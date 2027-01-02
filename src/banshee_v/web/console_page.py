"""The console in the house style shared with Amber Clad: a status strip, role tiles, panels."""

from __future__ import annotations

import ipaddress
from html import escape
from typing import Any

from banshee_v.alerts import AlertRules
from banshee_v.channel_keys import MAX_NAME
from banshee_v.settings import MAX_BOTS
from banshee_v.site_link import PORT
from banshee_v.web.forms import choice, field, form, hidden
from banshee_v.web.manage_pages import (
    add_role_form,
    admin_forms,
    airtime_editor,
    radio_editor,
    role_editor,
)
from banshee_v.web.monitor_pages import (
    alert_list,
    host_charts,
    host_tiles,
    role_charts,
    rules_form,
)
from banshee_v.web.pages import block

# Line icons drawn in the accent; one per kind of tile.
ICONS = {
    "companion": '<rect x="7" y="3" width="10" height="18" rx="2"/><path d="M11 17.5h2"/>',
    "room": '<path d="M4 5h16v11H9l-5 4z"/><path d="M8 9.5h8M8 12.5h5"/>',
    "repeater": '<path d="M9.5 21 12 10l2.5 11M10.4 17h3.2"/><circle cx="12" cy="8" r="1.2"/>'
    '<path d="M8.6 4.6a5 5 0 0 0 0 6.8M15.4 4.6a5 5 0 0 1 0 6.8"/>'
    '<path d="M6.2 2.6a8.4 8.4 0 0 0 0 10.8M17.8 2.6a8.4 8.4 0 0 1 0 10.8"/>',
    "radio": '<path d="M12 12v9M8.5 21h7"/>'
    '<path d="M8 8a5.5 5.5 0 0 1 8 0M5.5 5.5a9 9 0 0 1 13 0"/><circle cx="12" cy="11" r="1.2"/>',
    "app": '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/>'
    '<path d="m8 9.5 3 2.5-3 2.5M13 15h3.5"/>',
    "bot": '<rect x="4.5" y="8" width="15" height="11" rx="3"/><path d="M12 8V4.5M9 16h6"/>'
    '<circle cx="9" cy="12.5" r="1"/><circle cx="15" cy="12.5" r="1"/>',
    "data": '<path d="M4 8h13M13.5 4.5 17 8l-3.5 3.5M20 16H7M10.5 12.5 7 16l3.5 3.5"/>',
    "link": '<path d="M9.5 14.5l5-5M8 11l-2.5 2.5a3.5 3.5 0 0 0 5 5L13 16"/>'
    '<path d="M16 13l2.5-2.5a3.5 3.5 0 0 0-5-5L11 8"/>',
    "tag": '<path d="M4 4h8l8 8-8 8-8-8z"/><circle cx="8.5" cy="8.5" r="1.2"/>',
    "files": '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4M12 17v-6M9.5 13.5 12 11l2.5 2.5"/>',
    "alerts": '<path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 2h-15zM10 21h4M12 3v2"/>',
    "history": '<path d="M4 4v16h16"/><path d="m7.5 15 3.5-4.5 3 2.5 4.5-6"/>',
    "add": '<path d="M12 6v12M6 12h12"/>',
    "admin": '<rect x="5" y="10" width="14" height="10" rx="2"/>'
    '<path d="M8.5 10V7a3.5 3.5 0 0 1 7 0v3"/>',
}


ADD_KINDS = "companion, room server, repeater or app"


def icon(name: str) -> str:
    return (
        '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" '
        f'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        f"{ICONS[name]}</svg>"
    )


def _tile(key: str, label: str, opens: str = "") -> str:
    """One answer of the status strip; the figures arrive pushed (console.js)."""
    inner = (
        '<span class="corner tl"></span><span class="corner br"></span>'
        f'<span class="tile-head"><span class="tile-label">{escape(label)}</span>'
        '<span class="dot"></span></span>'
        f'<span class="tile-value" data-f="{key}-value">-</span>'
        f'<span class="tile-caption" data-f="{key}-caption">&nbsp;</span>'
        f'<span class="ruler"><span class="run" data-f="{key}-run"></span></span>'
    )
    if opens:
        return (
            f'<button type="button" class="tile" data-tile="{key}" data-opens="{opens}" '
            f'aria-expanded="false">{inner}</button>'
        )
    return f'<div class="tile" data-tile="{key}">{inner}</div>'


def _switch(name: str, running: bool, csrf: str) -> str:
    """Start and stop as one on/off switch."""
    token = f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
    start, stop = (" hidden", "") if running else ("", " hidden")
    return (
        f'<form method="post" action="/roles/{escape(name)}/start" class="act switch-form"{start}>'
        f'{token}<button type="submit" class="switch" role="switch" aria-checked="false" '
        f'aria-label="Start {escape(name)}" data-show="stopped"><span></span></button></form>'
        f'<form method="post" action="/roles/{escape(name)}/stop" class="act switch-form"{stop}>'
        f'{token}<button type="submit" class="switch on" role="switch" aria-checked="true" '
        f'aria-label="Stop {escape(name)}" data-show="running"><span></span></button></form>'
    )


def _role_tile(role: dict[str, Any], csrf: str) -> str:
    name = str(role["name"])
    running = role["state"] == "running"
    kind = str(role["kind"]) if role["kind"] in ("companion", "app", "bot") else "room"
    if role.get("send_rule") == "repeater":
        kind = "repeater"
    return (
        f'<div class="device{" lit" if running else ""}" data-role="{escape(name)}">'
        f'<button type="button" class="device-open" data-opens="role-{escape(name)}" '
        f'aria-expanded="false" aria-label="{escape(name)} settings"></button>'
        f'<div class="device-top"><span class="device-icon">{icon(kind)}</span>'
        f"{_switch(name, running, csrf)}</div>"
        '<span class="device-name" data-f="node_name">'
        f"{escape(str(role['node_name'] or name))}</span>"
        f'<span class="device-sub" data-f="sub">{escape(name)}</span>'
        '<span class="level"><span data-f="level"></span></span>'
        '<span class="device-air"><span data-f="air"></span>'
        '<span class="refusals" data-f="refused" hidden></span></span></div>'
    )


def _app_address(role: dict[str, Any], host: str | None) -> str:
    """Where the MeshCore app connects, shown first so it is obvious (companions only)."""
    if role["kind"] == "app":
        address = f"http://127.0.0.1:{role['port']}/v1/"
        return f'<div class="wide"><dt>The app connects to</dt><dd>{escape(address)}</dd></div>'
    if role["kind"] != "companion":
        return ""
    if not role.get("phone_access"):
        text = "Turn on phone access below first"
    else:
        bind = str(role.get("bind") or "")
        ip = host if not bind or ipaddress.ip_address(bind).is_unspecified else bind
        text = (
            f"IP address <b>{escape(ip)}</b>, TCP port <b>{escape(str(role['port']))}</b>"
            if ip
            else f"This computer's IP address, TCP port <b>{escape(str(role['port']))}</b>"
        )
    return f'<div class="wide"><dt>Connect the MeshCore app to</dt><dd>{text}</dd></div>'


def _connections(role: dict[str, Any], csrf: str) -> str:
    """Item 14: filled in by console.js, as text: app names and addresses are others' words."""
    if role["kind"] != "companion":
        return ""
    return (
        '<p class="note bad" data-f="swapping" hidden></p>'
        f'<form method="post" action="/roles/{escape(str(role["name"]))}/allow" class="act">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        '<div data-refused hidden><h3 class="facts-head">Refused, last 24 hours (UTC)</h3>'
        '<ul class="refused"></ul></div>'
        '<p data-f="message" role="status" aria-live="polite"></p></form>'
    )


def _role_panel(
    role: dict[str, Any], csrf: str, version: str | None, host: str | None = None
) -> str:
    name = str(role["name"])
    advert = ""
    if role["adverts"]:
        advert = (
            f'<form method="post" action="/roles/{escape(name)}/advert" class="act advert">'
            f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            '<select name="route" aria-label="Advert reach">'
            '<option value="zero-hop">Zero-hop (neighbours)</option>'
            '<option value="flood">Flood (across the mesh)</option></select>'
            '<button type="submit">Send advert</button></form>'
        )
    kept = role_charts(name) if role.get("refused_hour") is not None else ""
    facts = (
        '<dl class="facts">'
        + _app_address(role, host)
        + '<div><dt>State</dt><dd data-f="state">-</dd></div>'
        + (
            ""
            if role["kind"] == "bot"  # Nothing connects to it.
            else '<div><dt>TCP port</dt><dd data-f="port">-</dd></div>'
        )
        + '<div><dt>Heard</dt><dd data-f="packets_in">-</dd></div>'
        '<div><dt>Sent</dt><dd data-f="packets_out">-</dd></div>'
        '<div><dt>Airtime s</dt><dd data-f="airtime_s">-</dd></div>'
        '<div><dt>Share</dt><dd data-f="share">-</dd></div>'
        # Always shown, so the facts fill whole rows: four across, or two on a phone.
        '<div><dt>Last advert</dt><dd data-f="advert_at">-</dd></div>'
        '<div><dt>Heard repeated</dt><dd data-f="echoed">-</dd></div>'
        + (
            '<div class="half"><dt>App connected</dt><dd data-f="client">-</dd></div>'
            '<div class="half"><dt>Path hash</dt><dd data-f="path_hash_bytes">-</dd></div>'
            if role["kind"] == "companion"
            else ""
        )
        + (
            '<div class="half"><dt>App</dt><dd data-f="app-state">-</dd></div>'
            '<div class="half"><dt>Last active</dt><dd data-f="app-active">-</dd></div>'
            '<div class="wide"><dt>Messages waiting for it</dt><dd data-f="app-held">-</dd></div>'
            if role["kind"] == "app"
            else ""
        )
        + (
            '<div><dt>Last ran</dt><dd data-f="bot-ran">-</dd></div>'  # Where the port would be.
            '<div class="wide"><dt>Today</dt><dd data-f="bot-today">-</dd></div>'
            '<div class="wide"><dt>Needs attention</dt><dd data-f="bot-problem">-</dd></div>'
            if role["kind"] == "bot"
            else ""
        )
        + '<div class="wide"><dt>Sends refused, last hour</dt>'
        '<dd data-f="refused_hour">-</dd></div>'
        + '<div class="wide"><dt>Airtime by class</dt><dd data-f="airtime_by_class">-</dd></div>'
        + '<div class="wide"><dt>Repeaters</dt><dd data-f="repeaters">-</dd></div>'
        + "</dl>"
    )
    inner = _connections(role, csrf) + facts + kept + advert + role_editor(role, csrf, version)
    return _panel(f"role-{name}", name, inner, tag=str(role["kind"]), role=name)


def _airtime_panel(snapshot: dict[str, Any], csrf: str, version: str | None) -> str:
    """Item 17 AC7: the hour's airtime by class; AC6: its limits, for the admin to set."""
    facts = (
        '<dl class="facts">'
        '<div><dt>Urgent</dt><dd data-f="split-urgent">-</dd></div>'
        '<div><dt>Chat</dt><dd data-f="split-chat">-</dd></div>'
        '<div><dt>Bulk</dt><dd data-f="split-bulk">-</dd></div>'
        '<div><dt>Limit</dt><dd data-f="split-limit">-</dd></div>'
        "</dl>"
    )
    # Item 25 AC5: how often this hour's sends found the channel busy, and what came of it.
    channel = (
        '<h3 class="facts-head">Channel this hour</h3><dl class="facts">'
        '<div><dt>Busy</dt><dd data-f="listen-busy">-</dd></div>'
        '<div class="half"><dt>Wait</dt><dd data-f="listen-wait">-</dd></div>'
        '<div><dt>Sent anyway</dt><dd data-f="listen-forced">-</dd></div>'
        '<div class="half"><dt>Bulk held</dt><dd data-f="listen-held">-</dd></div>'
        '<div><dt>Scan failed</dt><dd data-f="listen-failed">-</dd></div>'
        "</dl>"
    )
    # Item 18 AC8: airtime not spent, by sending direct and by the repeater's limits.
    relays = (
        '<h3 class="facts-head">Airtime saved this hour</h3><dl class="facts">'
        '<div class="half"><dt>Floods avoided (sent direct)</dt>'
        '<dd data-f="floods-avoided">-</dd></div>'
        '<div class="half"><dt>Relays skipped</dt><dd data-f="relays-skipped">-</dd></div>'
        "</dl>"
    )
    inner = facts + channel + relays + airtime_editor(snapshot, csrf, version)
    return _panel("airtime", "Airtime by class", inner)


SAVED = (
    ("airtime", "Airtime saved"),
    ("messages", "Messages"),
    ("floods", "Floods avoided"),
    ("relays", "Relays skipped"),
    ("busy", "Channel busy"),
)


def _savings() -> str:
    """What the layer's features saved: a day in figures, with this hour below; they arrive
    pushed (console.js)."""
    tiles = "".join(
        f'<div class="tile"><span class="tile-label">{label}</span>'
        f'<span class="tile-value" data-f="saved-{key}">-</span>'
        f'<span class="tile-caption" data-f="saved-{key}-hour">&nbsp;</span>'
        f'<span class="tile-caption" data-f="saved-{key}-more">&nbsp;</span></div>'
        for key, label in SAVED
    )
    return (
        '<div class="section-head"><h2>Radio savings</h2>'
        f'<span class="section-note">last 24 hours</span></div><div class="savings">{tiles}</div>'
    )


def _checks(csrf: str) -> str:
    """Item 30: find the repeaters in range and check the signal to one. The list and its names
    are filled in by console.js, as text."""
    token = f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
    inner = (
        '<dl class="facts"><div class="half"><dt>Last asked</dt>'
        '<dd data-f="find-state">-</dd></div>'
        '<div class="half"><dt>Last signal check</dt><dd data-f="check-state">-</dd></div></dl>'
        '<form method="post" action="/checks/find" class="act advert">'
        f'{token}<button type="submit">Find repeaters</button></form>'
        '<h3 class="facts-head">In range, last 24 hours (UTC)</h3>'
        '<dl class="facts" data-list="repeaters"></dl>'
        '<form method="post" action="/checks/signal" class="act advert" data-needs="repeaters" '
        "hidden>"
        f'{token}<select name="repeater" aria-label="Repeater"></select>'
        '<button type="submit">Check signal</button></form>'
    )
    return (
        '<button type="button" class="fold" data-opens="checks" aria-expanded="false">'
        f'<span class="fold-icon">{icon("repeater")}</span>'
        '<span class="fold-title">Nearby repeaters</span>'
        '<span class="fold-note">who is in range, and how well</span></button>'
        + _panel("checks", "Nearby repeaters", inner)
    )


def _tagged() -> str:
    """Item 12 AC6: other nodes that carry the banshee-v tag; filled in by console.js, as text."""
    inner = (
        '<p class="hint" data-f="tagged-note">&nbsp;</p>'
        '<dl class="facts named" data-list="tagged"></dl>'
        '<p class="hint">Only adverts carry the tag, so a node shows here once its advert has been '
        "heard. Times are UTC.</p>"
    )
    return (
        '<button type="button" class="fold" data-opens="tagged" aria-expanded="false">'
        f'<span class="fold-icon">{icon("tag")}</span>'
        '<span class="fold-title">banshee-v nodes</span>'
        '<span class="fold-note">others heard that run banshee-v</span></button>'
        + _panel("tagged", "banshee-v nodes", inner)
    )


def _data(snapshot: dict[str, Any], csrf: str) -> str:
    """Item 26 AC9: the private data channels, and what banshee-v data has come in."""
    names = [str(name) for name in snapshot["data"]["channels"]]
    listed = "".join(
        f'<div class="wide"><dt>{escape(name)}</dt><dd>Private</dd></div>' for name in names
    )
    plain = hidden(csrf, None)
    inner = (
        '<dl class="facts"><div class="half"><dt>Messages received</dt>'
        '<dd data-f="data-received">-</dd></div>'
        '<div class="half"><dt>Dropped</dt><dd data-f="data-dropped">-</dd></div></dl>'
        # Item 20 AC10: filled in by console.js, as text.
        '<h3 class="facts-head">Last from each node, 24 hours (UTC)</h3>'
        '<dl class="facts named" data-list="reports"></dl>'
        '<h3 class="facts-head">Channels</h3><dl class="facts named">'
        '<div class="wide"><dt>Public</dt><dd>Every banshee-v; anyone can read it</dd></div>'
        f"{listed}</dl>"
    )
    forms = form(
        "/data/channels/add",
        plain
        + field(
            "name",
            "New private channel",
            scope="data",
            required="",
            maxlength=MAX_NAME,
            autocomplete="off",
            data_clear="",
        )
        + field(
            "key",
            "Key, if you were given one",
            scope="data",
            placeholder="Blank makes a new key",
            autocomplete="off",
            spellcheck="false",
            data_clear="",
        ),
        "Add channel",
    )
    if names:
        options = [(name, name) for name in names]
        forms += (
            '<form method="post" action="/data/channels/key" class="act edit-form show-key">'
            + plain
            + choice("channel", "Channel", options, names[0], "data-show")
            + field(
                "password",
                "Admin password, to show the key",
                kind="password",
                scope="data-show",
                required="",
                autocomplete="current-password",
            )
            + '<button type="submit" class="quiet">Show key</button>'
            '<output class="key" data-f="key"></output></form>'
        )
        forms += form(
            "/data/channels/remove",
            plain + choice("channel", "Channel", options, names[0], "data-remove"),
            "Remove channel",
            warn=True,
            confirm="Remove this channel? Its key is deleted here and cannot be brought back.",
        )
    return (
        '<button type="button" class="fold" data-opens="data" aria-expanded="false">'
        f'<span class="fold-icon">{icon("data")}</span>'
        '<span class="fold-title">Data channels</span>'
        '<span class="fold-note">data between banshee-v nodes</span></button>'
        + _panel("data", "Data channels", f'{inner}<div class="edit">{forms}</div>')
    )


def _files(snapshot: dict[str, Any], csrf: str) -> str:
    """Item 21 AC8: send a small file, and those offered. Rows are filled in by console.js."""
    plain = hidden(csrf, None)
    channels = [(str(name), str(name)) for name in snapshot["data"]["channels"]]
    nodes = [
        (str(role["name"]), str(role["node_name"] or role["name"]))
        for role in snapshot["roles"]
        if role["kind"] == "companion"
    ]
    if channels and nodes:
        send = form(
            "/files/offer",
            plain
            + field("file", "File or photo", kind="file", scope="files", required="")
            + choice("channel", "Channel", channels, channels[0][0], "files")
            + choice("node", "From", nodes, nodes[0][0], "files")
            + '<div class="file-note"><canvas data-preview hidden></canvas>'
            '<p data-f="file-cost" role="status">Up to 5,000 bytes. Photos are shrunk to fit.</p>'
            "</div>",
            "Offer file",
        )
    else:
        missing = "a private channel under Data channels" if nodes else "a companion"
        send = f'<p class="hint">To send files, add {missing} first.</p>'
    inner = (
        '<form method="post" action="/files/get" class="act files">'
        f'{plain}<ul class="refused" data-list="files"></ul>'
        '<p data-f="message" role="status" aria-live="polite"></p></form>'
        f'<div class="edit">{send}</div>'
    )
    return (
        '<button type="button" class="fold" data-opens="files" aria-expanded="false">'
        f'<span class="fold-icon">{icon("files")}</span>'
        '<span class="fold-title">Files</span>'
        '<span class="fold-note" data-f="files-note">between banshee-v systems</span></button>'
        + _panel("files", "Files", inner)
    )


def _link(csrf: str, host: str | None) -> str:
    """Item 22: link one other banshee-v site. State and names are filled in by console.js."""
    plain = hidden(csrf, None)
    inner = (
        '<p class="note" data-f="link-says" role="status" aria-live="polite"></p>'
        '<dl class="facts"><div class="half"><dt>State</dt><dd data-f="link-state">-</dd></div>'
        '<div class="half"><dt>Since</dt><dd data-f="link-since">-</dd></div>'
        '<div><dt>Sent, 24 hours</dt><dd data-f="link-sent">-</dd></div>'
        '<div><dt>Received</dt><dd data-f="link-received">-</dd></div>'
        '<div class="half"><dt>Airtime saved</dt><dd data-f="link-airtime">-</dd></div>'
        '<div class="half"><dt>Joined areas</dt><dd data-f="link-carries">-</dd></div></dl>'
        '<div data-link="nodes" hidden><h3 class="facts-head">Nodes at the other site</h3>'
        '<dl class="facts named" data-list="link-nodes"></dl></div>'
        # Item 34 AC12.
        '<div data-link="areas" hidden>'
        '<h3 class="facts-head">Packets between the areas, 24 hours</h3>'
        '<dl class="facts"><div><dt>Went across</dt><dd data-f="area-over">-</dd></div>'
        '<div><dt>Came across</dt><dd data-f="area-came">-</dd></div>'
        '<div><dt>Stayed here</dt><dd data-f="area-kept">-</dd></div>'
        '<div><dt>Not sent on</dt><dd data-f="area-refused">-</dd></div></dl>'
        '<dl class="facts named" data-list="area-refused"></dl>'
        '<h3 class="facts-head" data-f="area-here">In this area</h3>'
        '<dl class="facts named" data-list="area-here"></dl>'
        '<h3 class="facts-head" data-f="area-there">In the other area</h3>'
        # AC9.
        '<p class="hint">Announce here sends a node\'s advert in this area, once a day at most, '
        "so people here can add it.</p>"
        f'<form method="post" action="/link/announce" class="act files">{plain}'
        '<ul class="refused" data-list="area-there"></ul>'
        '<p data-f="message" role="status" aria-live="polite"></p></form></div>'
    )
    make = (
        '<form method="post" action="/link/code" class="act edit-form show-key" '
        'data-link="off waiting" hidden>'
        + plain
        + field(
            "address",
            "This site's address, as the other site reaches it",
            host or "",
            scope="link",
            required="",
            autocomplete="off",
            spellcheck="false",
        )
        + field("port", "Port", PORT, kind="number", scope="link", required="", min=1024, max=65535)
        + field(
            "password",
            "Admin password, to show the code",
            kind="password",
            scope="link",
            required="",
            autocomplete="current-password",
        )
        + '<button type="submit">Make a link code</button>'
        '<output class="key" data-f="key"></output></form>'
    )
    take = (
        '<form method="post" action="/link/join" class="act edit-form" data-link="off" hidden>'
        + plain
        + field(
            "code",
            "Or a link code from the other site",
            scope="link",
            required="",
            autocomplete="off",
            spellcheck="false",
            data_clear="",
        )
        + '<button type="submit">Link</button></form>'
    )
    share = "".join(
        f'<form method="post" action="/link/share" class="act edit-form" data-link="{when}" '
        f'hidden>{plain}<input type="hidden" name="share" value="{value}">'
        f'<button type="submit" class="quiet">{label}</button></form>'
        for when, value, label in (
            ("share", "on", "Join the two radio areas"),
            ("unshare", "off", "Stop joining the two radio areas"),
        )
    )
    end = (
        '<form method="post" action="/link/end" class="act edit-form" '
        f'data-link="waiting up down" hidden>{plain}'
        '<button type="submit" class="warn">End link</button></form>'
    )
    return (
        '<button type="button" class="fold" data-opens="link" aria-expanded="false">'
        f'<span class="fold-icon">{icon("link")}</span>'
        '<span class="fold-title">Site link</span>'
        '<span class="fold-note" data-f="link-note">messages to another site by internet</span>'
        "</button>"
        + _panel("link", "Site link", f'{inner}<div class="edit">{make}{take}{share}{end}</div>')
    )


def _alerts(rules: AlertRules, csrf: str, version: str | None) -> str:
    """Item 24: what is wrong now, in sight at the top; the rest on opening."""
    return (
        '<ul class="alerts-now" data-list="alerts-now" role="status" aria-live="polite" hidden>'
        "</ul>"
        '<button type="button" class="fold" data-opens="alerts" aria-expanded="false">'
        f'<span class="fold-icon">{icon("alerts")}</span><span class="fold-title">Alerts</span>'
        '<span class="fold-note always" data-f="alerts-note">none now</span></button>'
        + _panel("alerts", "Alerts", alert_list() + rules_form(rules, csrf, version))
    )


def _host() -> str:
    """Item 24 AC11, AC12."""
    return (
        '<div class="section-head"><h2>Host computer</h2></div>'
        + host_tiles()
        + '<button type="button" class="fold" data-opens="host" aria-expanded="false">'
        f'<span class="fold-icon">{icon("history")}</span>'
        '<span class="fold-title">Host computer over time</span>'
        '<span class="fold-note">up to 30 days</span></button>'
        + _panel("host", "Host computer", host_charts())
    )


def _panel(key: str, title: str, inner: str, *, tag: str = "", role: str = "") -> str:
    owner = f' data-role="{escape(role)}"' if role else ""
    return (
        f'<div class="panel" id="{escape(key)}" data-panel="{escape(key)}"{owner} hidden>'
        f"{block(title, inner, tag=tag, raised=True)}</div>"
    )


def console_body(
    snapshot: dict[str, Any] | None,
    csrf: str,
    version: str | None = None,
    *,
    editable: bool = False,
    has_guest: bool = False,
    free_ports: list[int] | None = None,
    host: str | None = None,
    rules: AlertRules | None = None,
) -> str:
    """host: this computer's address as the browser reached it, for the app's connect line."""
    if snapshot is None:
        return block("Console", "<p>The service has not started its roles.</p>")
    strip = (
        '<nav class="strip" aria-label="banshee-v at a glance">'
        + _tile("radio", "Radio", "radio" if editable else "")
        + _tile("airtime", "Airtime", "airtime")
        + _tile("roles", "Roles")
        + _tile("heard", "Heard")
        + _tile("sent", "Sent")
        + "</nav>"
    )
    roles = snapshot["roles"]
    tiles = "".join(_role_tile(role, csrf) for role in roles)
    panels = "".join(_role_panel(role, csrf, version if editable else None, host) for role in roles)
    if editable:
        tiles += (
            '<button type="button" class="device add" data-opens="add" aria-expanded="false">'
            f'<span class="device-icon">{icon("add")}</span>'
            '<span class="device-name">Add role</span>'
            f'<span class="device-sub">{ADD_KINDS if has_guest else "companion or app"}'
            "</span></button>"
        )
        bots = sum(role["kind"] == "bot" for role in roles)
        tiles += (
            '<a class="device add" href="/studio">'
            f'<span class="device-icon">{icon("bot")}</span>'
            '<span class="device-name">New bot</span>'
            '<span class="device-sub">drag blocks together in Bot Studio</span></a>'
            if bots < MAX_BOTS
            else ""
        )
        panels += _panel("add", "Add role", add_role_form(csrf, version, has_guest, free_ports))
    radio = _panel("radio", "Radio", radio_editor(snapshot, csrf, version)) if editable else ""
    radio += _airtime_panel(snapshot, csrf, version if editable else None)
    admin = (
        '<button type="button" class="fold" data-opens="admin" aria-expanded="false">'
        f'<span class="fold-icon">{icon("admin")}</span><span class="fold-title">Admin</span>'
        '<span class="fold-note">password and sessions</span></button>'
        + _panel("admin", "Admin", admin_forms(csrf))
        if editable
        else ""
    )
    alerts = (
        _alerts(rules or AlertRules(), csrf, version if editable else None)
        if snapshot.get("alerts") is not None
        else ""
    )
    return (
        strip
        + radio
        + (f'<section class="section">{alerts}</section>' if alerts else "")
        + '<section class="section"><div class="section-head"><h2>Roles</h2>'
        '<span class="section-note" data-f="roles-note">tap a role for its settings</span></div>'
        f'<div class="device-grid">{tiles}</div>{panels}</section>'
        + f'<section class="section">{_savings()}</section>'
        + (f'<section class="section">{_host()}</section>' if alerts else "")
        + f'<section class="section">{_checks(csrf)}</section>'
        + f'<section class="section">{_tagged()}</section>'
        + (f'<section class="section">{_data(snapshot, csrf)}</section>' if editable else "")
        + (f'<section class="section">{_files(snapshot, csrf)}</section>' if editable else "")
        + (
            f'<section class="section">{_link(csrf, host)}</section>'
            if editable and snapshot.get("link")
            else ""
        )
        + (f'<section class="section">{admin}</section>' if admin else "")
        + '<p class="live" data-f="live">Live</p>'
    )
