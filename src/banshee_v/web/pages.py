"""The admin screen's HTML, built on the server; every value passes through escape."""

from __future__ import annotations

from html import escape
from typing import Any

from banshee_v.web.manage_pages import add_role_form, admin_forms, radio_editor, role_editor

# The locked mark (brand hand-off, 9 Dec 2026); its mouth turns ember resin while transmitting.
MARK = (
    '<svg class="bv-mark" viewBox="0 0 64 64" aria-hidden="true">'
    '<path d="M32 2 C35 4 57 6 57 30 L57 44 L32 62 L7 44 L7 30 C7 6 29 4 32 2 Z" '
    'transform="translate(32 32) scale(0.97) translate(-32 -32)" stroke="#2e9488" '
    'stroke-width="1.649" fill="none"/>'
    '<g transform="translate(32 32) scale(0.82) translate(-32 -32)">'
    '<path d="M32 2 C35 4 57 6 57 30 L57 44 L32 62 L7 44 L7 30 C7 6 29 4 32 2 Z '
    "M18 20 L21 16 L24 19 L27 14 L30 18 L32 13 L34 18 L37 14 L40 19 L43 16 L46 20 "
    'L46 40 L32 52 L18 40 Z" fill="#2e9488" fill-rule="evenodd"/>'
    '<path d="M20 24 L31 30 L31 34 L21 28 Z M44 24 L33 30 L33 34 L43 28 Z" fill="#2e9488"/>'
    '<ellipse class="bv-mouth" cx="32" cy="42" rx="3.5" ry="5.5" fill="#2e9488"/></g></svg>'
)


def brand() -> str:
    """The full lockup, for the first-run and sign-in pages."""
    return (
        '<div class="brand"><img class="lockup" src="/static/lockup.svg" '
        'alt="banshee-v" width="327" height="56"></div>'
    )


def header_brand() -> str:
    """The live mark and the small wordmark, for the console's header bar."""
    return (
        f'<div class="brand">{MARK}<img class="wordmark" src="/static/wordmark-small.svg" '
        'alt="banshee-v" width="114" height="22"></div>'
    )


def layout(title: str, body: str, *, wide: bool = False, script: str | None = None) -> str:
    tail = f'<script src="/static/{escape(script)}" defer></script>' if script else ""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)} · banshee-v</title>"
        '<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">'
        '<link rel="icon" href="/static/favicon.ico" sizes="16x16 32x32 48x48">'
        '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">'
        '<link rel="stylesheet" href="/static/harbour-ink.css">'
        '<link rel="stylesheet" href="/static/app.css">'
        f'{tail}</head><body><main class="{"wide" if wide else "narrow"}">'
        f"{body}</main></body></html>"
    )


def block(title: str, inner: str, *, tag: str = "", raised: bool = False) -> str:
    tag_html = f'<span class="tag">{escape(tag)}</span>' if tag else ""
    kind = "block raised" if raised else "block"
    lead = '<span class="dot"></span>' if raised else '<span class="bracket"></span>'
    return (
        f'<section class="{kind}"><header>{lead}<h2>{escape(title)}</h2>'
        f'<span class="rule"></span>{tag_html}</header><div class="body">{inner}</div></section>'
    )


def _error(message: str | None) -> str:
    return f'<p class="error" role="alert">{escape(message)}</p>' if message else ""


def _field(name: str, label: str, kind: str = "password", auto: str = "off") -> str:
    return (
        f'<label for="{name}">{escape(label)}</label>'
        f'<input id="{name}" name="{name}" type="{kind}" autocomplete="{auto}" required>'
    )


def setup_page(csrf: str, error: str | None = None) -> str:
    form = (
        '<form method="post" action="/setup">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        "<p>First run. The setup code is in the service log: "
        "<code>journalctl -u banshee-v | grep setup</code></p>"
        f"{_error(error)}"
        + _field("code", "Setup code", "text")
        + _field("password", "Admin password (12 or more characters)", auto="new-password")
        + _field("confirm", "Password again", auto="new-password")
        + '<button type="submit">Set password</button></form>'
    )
    return layout("First run", brand() + block("First run", form, raised=True))


def sign_in_page(csrf: str, error: str | None = None) -> str:
    form = (
        '<form method="post" action="/sign-in">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        f"{_error(error)}"
        + _field("password", "Admin password", auto="current-password")
        + '<button type="submit">Sign in</button></form>'
    )
    return layout("Sign in", brand() + block("Sign in", form, raised=True))


def top_bar(csrf: str) -> str:
    return (
        f'<header class="top">{header_brand()}'
        '<form method="post" action="/sign-out">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        '<button type="submit" class="quiet">Sign out</button></form></header>'
    )


def _figure(label: str, value: str, field: str) -> str:
    return (
        f'<div class="figure"><span class="label">{escape(label)}</span>'
        f'<span class="num" data-f="{escape(field)}">{escape(value)}</span></div>'
    )


def _role_card(role: dict[str, Any], csrf: str, version: str | None) -> str:
    name = str(role["name"])
    running = role["state"] == "running"
    hide_start, hide_stop = (" hidden", "") if running else ("", " hidden")
    buttons = (
        f'<form method="post" action="/roles/{escape(name)}/start" class="act"{hide_start}>'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        f'<button type="submit" data-show="stopped">Start</button></form>'
        f'<form method="post" action="/roles/{escape(name)}/stop" class="act"{hide_stop} '
        f'data-confirm="Stop {escape(name)}? It goes off the air until started again.">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        f'<button type="submit" class="warn" data-show="running">Stop</button></form>'
    )
    if role["adverts"]:
        buttons += (
            f'<form method="post" action="/roles/{escape(name)}/advert" class="act advert"'
            f'{hide_stop} data-confirm="Send an advert from {escape(name)}?">'
            f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            f'<select name="route" aria-label="Advert reach">'
            '<option value="zero-hop">Zero-hop (neighbours)</option>'
            '<option value="flood">Flood (across the mesh)</option></select>'
            '<button type="submit" data-show="running">Send advert</button></form>'
        )
    sent = role["advert_at"]
    state = escape(str(role["state"]))
    inner = (
        f'<div class="state {"on" if running else "off"}" data-f="state">{state}</div>'
        '<div class="figures">'
        + _figure("Node", str(role["node_name"] or "-"), "node_name")
        + _figure("Port", str(role["port"]), "port")
        + _figure("Heard", str(role["packets_in"]), "packets_in")
        + _figure("Sent", str(role["packets_out"]), "packets_out")
        + _figure("Airtime s", f"{role['airtime_s']:.2f}", "airtime_s")
        + _figure("Share", f"{role['share'] * 100:.1f}%", "share")
        + f'</div><div class="actions">{buttons}</div>'
        + (
            '<p class="when">Last advert '
            f'<span data-f="advert_at">{escape(str(sent or "-"))}</span></p>'
            if role["adverts"]
            else ""
        )
        + (
            '<p class="when">App connected '
            f'<span data-f="client">{escape(str(role.get("client") or "none"))}</span></p>'
            if role["kind"] == "companion"
            else ""
        )
        + '<p class="note" data-f="message" role="status" aria-live="polite"></p>'
        + role_editor(role, csrf, version)
    )
    card = block(name, inner, tag=str(role["kind"]))
    return f'<div class="role" data-role="{escape(name)}">{card}</div>'


MESSAGE = '<p class="note" data-f="message" role="status" aria-live="polite"></p>'


def console_body(
    snapshot: dict[str, Any] | None,
    csrf: str,
    version: str | None = None,
    *,
    editable: bool = False,
    has_guest: bool = False,
) -> str:
    if snapshot is None:
        return block("Console", "<p>The service has not started its roles.</p>")
    used, limit = snapshot["airtime_used_s"], snapshot["airtime_limit_s"]
    radio = (
        '<div class="figures">'
        + _figure("Modem", str(snapshot["modem"]), "modem")
        + _figure("Frequency MHz", f"{snapshot['frequency_hz'] / 1e6:.3f}", "frequency")
        + _figure("Power", str(snapshot["tx_power_dbm"]), "tx_power_dbm")
        + _figure("Airtime s", f"{used:.1f} / {limit:.0f}", "airtime")
        + "</div>"
    )
    if editable:
        radio += MESSAGE + radio_editor(snapshot, csrf, version)
    roles = "".join(
        _role_card(role, csrf, version if editable else None) for role in snapshot["roles"]
    )
    tail = ""
    if editable:
        tail = (
            '<div class="roles">'
            + block("Add role", add_role_form(csrf, version, has_guest) + MESSAGE)
            + block("Admin", admin_forms(csrf))
            + "</div>"
        )
    return (
        f'<div class="hero">{block("Radio", radio, raised=True)}</div>'
        f'<div class="roles">{roles}</div>{tail}'
        '<p class="live" data-f="live">Live</p>'
    )
