"""The admin screen's editing forms (AC15); every value passes through escape."""

from __future__ import annotations

from html import escape
from typing import Any

from banshee_v.advert import NAME_MAX_BYTES
from banshee_v.regions import REGIONS


def _hidden(csrf: str, version: str | None) -> str:
    out = f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
    if version is not None:
        out += f'<input type="hidden" name="version" value="{escape(version)}">'
    return out


def _input(name: str, label: str, value: Any = "", kind: str = "text", **extra: Any) -> str:
    ident = f"f-{extra.pop('scope', '')}-{name}"
    attrs = "".join(f' {key.replace("_", "-")}="{escape(str(v))}"' for key, v in extra.items())
    return (
        f'<div class="field"><label for="{escape(ident)}">{escape(label)}</label>'
        f'<input id="{escape(ident)}" name="{name}" type="{kind}" '
        f'value="{escape(str(value))}"{attrs}></div>'
    )


def _select(name: str, label: str, options: list[tuple[str, str]], chosen: str, scope: str) -> str:
    ident = f"f-{scope}-{name}"
    items = "".join(
        f'<option value="{escape(v)}"{" selected" if v == chosen else ""}>{escape(t)}</option>'
        for v, t in options
    )
    return (
        f'<div class="field"><label for="{escape(ident)}">{escape(label)}</label>'
        f'<select id="{escape(ident)}" name="{name}">{items}</select></div>'
    )


def _form(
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


def role_editor(role: dict[str, Any], csrf: str, version: str | None) -> str:
    """The Edit panel on a role card."""
    if version is None:
        return ""
    name = str(role["name"])
    scope = name
    base = f"/roles/{name}"
    main = (
        _hidden(csrf, version)
        + _input(
            "node_name",
            f"Node name (up to {NAME_MAX_BYTES} bytes)",
            role["node_name"],
            scope=scope,
            maxlength=NAME_MAX_BYTES,
            required="",
        )
        + _input(
            "share",
            "Airtime share %",
            f"{role['share'] * 100:g}",
            "number",
            scope=scope,
            min="0.1",
            max="100",
            step="0.1",
            required="",
        )
    )
    if role["kind"] == "guest":
        hours = role["advert_interval_hours"]
        main += _input(
            "advert_interval_hours",
            "Flood advert every (hours; 0 off, or 3 to 168)",
            "" if hours is None else hours,
            "number",
            scope=scope,
            min="0",
            max="168",
            step="1",
        )
    parts = [_form(f"{base}/edit", main, "Save")]
    if role["kind"] == "companion":
        where = role["location"] or ["", ""]
        place = (
            _hidden(csrf, None)
            + _input(
                "latitude",
                "Latitude",
                where[0],
                "number",
                scope=scope,
                min="-90",
                max="90",
                step="any",
                required="",
            )
            + _input(
                "longitude",
                "Longitude",
                where[1],
                "number",
                scope=scope,
                min="-180",
                max="180",
                step="any",
                required="",
            )
        )
        parts.append(_form(f"{base}/location", place, "Save location"))
        none = _hidden(csrf, None) + '<input type="hidden" name="clear" value="1">'
        parts.append(_form(f"{base}/location", none, "No location", quiet=True))
    gone = _hidden(csrf, version)
    parts.append(
        _form(
            f"{base}/remove",
            gone,
            "Remove role",
            warn=True,
            confirm=f"Remove {name}? It goes off the air; its key and state files are kept.",
        )
    )
    return f'<details class="edit"><summary>Edit</summary>{"".join(parts)}</details>'


def radio_editor(snapshot: dict[str, Any], csrf: str, version: str | None) -> str:
    """Region preset, power (capped by region), receive amplifier, restart."""
    region_name = snapshot["region"] or next(iter(REGIONS))
    region = REGIONS[region_name]
    regions = [(key, r.label) for key, r in REGIONS.items()]
    presets = [(key, p.label) for key, p in region.presets.items()]
    amp = {True: "on", False: "off", None: "unset"}[snapshot["receive_amplifier"]]
    restart = _form(
        "/radio/restart",
        _hidden(csrf, None),
        "Restart radio",
        warn=True,
        confirm="Restart the radio? Every role goes off the air for a few seconds.",
    )
    if version is None:
        return f'<details class="edit"><summary>Edit radio</summary>{restart}</details>'
    inner = (
        _hidden(csrf, version)
        + _select("region", "Region", regions, region_name, "radio")
        + _select("preset", "Preset", presets, next(iter(region.presets)), "radio")
        + _input(
            "tx_power_dbm",
            f"Power (at most {region.max_tx_power_dbm})",
            min(snapshot["tx_power_dbm"], region.max_tx_power_dbm),
            "number",
            scope="radio",
            min="-9",
            max=region.max_tx_power_dbm,
            step="1",
            required="",
        )
        + _select(
            "receive_amplifier",
            "Receive amplifier",
            [("on", "On"), ("off", "Off"), ("unset", "Leave as the modem has it")],
            amp,
            "radio",
        )
    )
    save = _form(
        "/radio",
        inner,
        "Save radio",
        confirm="Save the radio settings? The radio restarts; every role is off the air briefly.",
    )
    return f'<details class="edit"><summary>Edit radio</summary>{save}{restart}</details>'


def add_role_form(csrf: str, version: str | None, has_guest: bool) -> str:
    if version is None:
        return "<p>The settings file cannot be read; fix it by hand to make changes here.</p>"
    kinds = [("companion", "Companion")]
    if has_guest:
        kinds.append(("room_server", "Room server"))
    inner = (
        _hidden(csrf, version)
        + _select("kind", "Kind", kinds, "companion", "add")
        + _input(
            "name",
            "Role name (letters, digits, - or _)",
            scope="add",
            required="",
            pattern="[A-Za-z0-9_-]+",
            maxlength=40,
        )
        + _input("node_name", "Node name", scope="add", required="", maxlength=NAME_MAX_BYTES)
        + _input("port", "Port", "", "number", scope="add", min="1024", max="65535", required="")
        + _input(
            "share",
            "Airtime share %",
            "",
            "number",
            scope="add",
            min="0.1",
            max="100",
            step="0.1",
            required="",
        )
    )
    return _form("/roles/add", inner, "Add role")


def admin_forms(csrf: str) -> str:
    password = (
        _hidden(csrf, None)
        + _input(
            "current",
            "Current password",
            kind="password",
            scope="pw",
            autocomplete="current-password",
            required="",
        )
        + _input(
            "new",
            "New password (12 or more characters)",
            kind="password",
            scope="pw",
            autocomplete="new-password",
            required="",
            minlength="12",
        )
        + _input(
            "confirm",
            "New password again",
            kind="password",
            scope="pw",
            autocomplete="new-password",
            required="",
            minlength="12",
        )
    )
    everywhere = _form(
        "/admin/sign-out-all",
        _hidden(csrf, None),
        "Sign out everywhere",
        warn=True,
        confirm="Sign out every browser, this one too?",
    )
    return (
        _form("/admin/password", password, "Change password")
        + everywhere
        + '<p class="note" data-f="message" role="status" aria-live="polite"></p>'
    )
