"""The admin screen's HTML, built on the server; every value passes through escape."""

from __future__ import annotations

import functools
import hashlib
from html import escape
from pathlib import Path

STATIC = Path(__file__).with_name("static")

# The locked mark (brand hand-off, 9 Dec 2026); its mouth flashes on receive and send.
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
    '<ellipse class="bv-mouth" cx="32" cy="42" rx="3.5" ry="5.5" fill="#f2a33a"/></g></svg>'
)


def brand() -> str:
    """The full lockup, for the first-run and sign-in pages."""
    return (
        f'<div class="brand centred"><img class="lockup" src="{asset("lockup.svg")}" '
        'alt="banshee-v" width="327" height="56"></div>'
    )


def header_brand() -> str:
    """The live mark and the lockup's own wordmark (speed lines included), for the header bar."""
    return (
        f'<div class="brand">{MARK}<img class="wordmark" src="{asset("wordmark.svg")}" '
        'alt="banshee-v" width="249" height="38"></div>'
    )


@functools.cache
def asset(name: str) -> str:
    """A static file's address with its content hash, so browsers load it fresh after an update."""
    digest = hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:10]
    return escape(f"/static/{name}?v={digest}")


def layout(
    title: str, body: str, *, wide: bool = False, script: str | None = None, style: str = ""
) -> str:
    more = f'<link rel="stylesheet" href="{asset(style)}">' if style else ""
    tail = f'<script src="{asset(script)}" defer></script>' if script else ""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)} · banshee-v</title>"
        '<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">'
        '<link rel="icon" href="/static/favicon.ico" sizes="16x16 32x32 48x48">'
        '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">'
        f'<link rel="stylesheet" href="{asset("harbour-ink.css")}">'
        f'<link rel="stylesheet" href="{asset("app.css")}">'
        f'{more}{tail}</head><body><main class="{"wide" if wide else "narrow"}">'
        f"{body}</main><footer>© 2026 banshee-v</footer></body></html>"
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


def _field(name: str, label: str, kind: str = "password", auto: str = "off", hint: str = "") -> str:
    extra = f' placeholder="{escape(hint)}"' if hint else ""
    return (
        f'<label for="{name}">{escape(label)}</label>'
        f'<input id="{name}" name="{name}" type="{kind}" autocomplete="{auto}" required{extra}>'
    )


def setup_page(csrf: str, error: str | None = None) -> str:
    form = (
        '<form method="post" action="/setup">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        "<p>Create the admin password to finish setting up this radio.</p>"
        f"{_error(error)}"
        + _field("code", "Setup code", kind="text", hint="From journalctl -u banshee-v")
        + _field("password", "Password", auto="new-password", hint="At least 12 characters")
        + _field("confirm", "Confirm password", auto="new-password")
        + '<button type="submit">Create password</button></form>'
    )
    return layout("Welcome", brand() + block("Welcome to banshee-v", form, raised=True))


def sign_in_page(csrf: str, error: str | None = None) -> str:
    form = (
        '<form method="post" action="/sign-in">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        f"{_error(error)}"
        + _field("password", "Admin password", auto="current-password")
        + '<button type="submit">Sign in</button></form>'
    )
    return layout("Sign in", brand() + block("Sign in", form, raised=True))


def top_bar(csrf: str, *, home: bool = False) -> str:
    """With home, the brand leads back to the home page."""
    mark = header_brand()
    if home:
        mark = f'<a class="home" href="/" aria-label="banshee-v home">{mark}</a>'
    return (
        f'<header class="top">{mark}'
        '<form method="post" action="/sign-out">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        '<button type="submit" class="quiet">Sign out</button></form></header>'
    )
