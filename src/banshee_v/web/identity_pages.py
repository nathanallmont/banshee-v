"""The identity part of a role's Edit panel (AC6); every value passes through escape."""

from __future__ import annotations

from html import escape
from typing import Any

from banshee_v.web.forms import field, form, hidden


def identity_forms(role: dict[str, Any], csrf: str) -> str:
    """AC6: the role's identity belongs to the user, as in the MeshCore app."""
    name = str(role["name"])
    base = f"/roles/{name}"
    plain = hidden(csrf, None)
    # Console security AC6: nothing that holds the key leaves without the admin password again.
    again = field(
        "password",
        "Admin password, to export",
        kind="password",
        scope=f"{name}-export",
        required="",
        autocomplete="current-password",
    )
    backup = (
        f'<button type="submit" class="quiet" formaction="{escape(base)}/backup">'
        "Download backup</button>"
        if role["kind"] == "companion"
        else ""
    )
    exports = (
        f'<form method="post" action="{escape(base)}/key" class="act edit-form show-key">'
        f"{plain}{again}"
        '<button type="submit" class="quiet">Show private key</button>'
        f'<button type="submit" class="quiet" formaction="{escape(base)}/key/download">'
        f"Download private key</button>{backup}"
        '<output class="key" data-f="key"></output></form>'
    )
    paste = plain + field(
        "key",
        "Private key to import",
        scope=name,
        placeholder="128 hex characters",
        required="",
        autocomplete="off",
        spellcheck="false",
        data_clear="",
    )
    load = form(
        f"{base}/key/import",
        paste,
        "Import key",
        warn=True,
        confirm=f"Give {name} this identity? It restarts; the old key file is kept.",
    )
    return f'<div class="identity"><h3>Identity</h3>{exports}{load}</div>'
