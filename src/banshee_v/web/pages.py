"""The admin screen's HTML, built on the server; every value passes through escape."""

from __future__ import annotations

from html import escape

MARK = (
    '<svg class="mark" viewBox="0 0 32 32" aria-hidden="true" fill="none" stroke-linecap="round">'
    '<path d="M5 6 16 26 27 6" class="mark-v"/>'
    '<path d="M12.2 19a5 5 0 0 1 7.6 0" class="mark-a1"/>'
    '<path d="M9.6 14.6a9.5 9.5 0 0 1 12.8 0" class="mark-a2"/>'
    '<path d="M7.6 10.3a13.6 13.6 0 0 1 16.8 0" class="mark-a3"/>'
    '<circle cx="16" cy="26" r="1.9" class="mark-dot"/></svg>'
)


def brand() -> str:
    return f'<div class="brand">{MARK}<span class="word">BANSHEE<b>-V</b></span></div>'


def layout(title: str, body: str, *, wide: bool = False, script: str | None = None) -> str:
    tail = f'<script src="/static/{escape(script)}" defer></script>' if script else ""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)} · banshee-v</title>"
        '<link rel="icon" href="/static/logo.svg" type="image/svg+xml">'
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
        f'<header class="top">{brand()}'
        '<form method="post" action="/sign-out">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        '<button type="submit" class="quiet">Sign out</button></form></header>'
    )
