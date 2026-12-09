"""Small form builders shared by the admin screen's pages; every value passes through escape."""

from __future__ import annotations

from html import escape
from typing import Any


def hidden(csrf: str, version: str | None) -> str:
    out = f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
    if version is not None:
        out += f'<input type="hidden" name="version" value="{escape(version)}">'
    return out


def field(name: str, label: str, value: Any = "", kind: str = "text", **extra: Any) -> str:
    ident = f"f-{extra.pop('scope', '')}-{name}"
    hint = extra.pop("hint", "")  # Trusted markup from the page code, never user input.
    attrs = "".join(f' {key.replace("_", "-")}="{escape(str(v))}"' for key, v in extra.items())
    return (
        f'<div class="field"><label for="{escape(ident)}">{escape(label)}</label>'
        f'<input id="{escape(ident)}" name="{name}" type="{kind}" '
        f'value="{escape(str(value))}"{attrs}>'
        + (f'<p class="hint">{hint}</p>' if hint else "")
        + "</div>"
    )


def choice(name: str, label: str, options: list[tuple[str, str]], chosen: str, scope: str) -> str:
    ident = f"f-{scope}-{name}"
    items = "".join(
        f'<option value="{escape(v)}"{" selected" if v == chosen else ""}>{escape(t)}</option>'
        for v, t in options
    )
    return (
        f'<div class="field"><label for="{escape(ident)}">{escape(label)}</label>'
        f'<select id="{escape(ident)}" name="{name}">{items}</select></div>'
    )


def form(
    action: str,
    inner: str,
    button: str,
    *,
    confirm: str = "",
    warn: bool = False,
    quiet: bool = False,
) -> str:
    ask = f' data-confirm="{escape(confirm)}"' if confirm else ""
    kind = ' class="warn"' if warn else ' class="quiet"' if quiet else ""
    return (
        f'<form method="post" action="{escape(action)}" class="act edit-form"{ask}>'
        f'{inner}<button type="submit"{kind}>{escape(button)}</button></form>'
    )
