"""The admin screen's editing forms (AC15); every value passes through escape."""

from __future__ import annotations

from typing import Any

from banshee_v.advert import NAME_MAX_BYTES
from banshee_v.regions import REGIONS
from banshee_v.web.forms import choice, field, form, hidden
from banshee_v.web.identity_pages import identity_forms


def role_editor(role: dict[str, Any], csrf: str, version: str | None) -> str:
    """The Edit panel on a role card."""
    if version is None:
        return ""
    name = str(role["name"])
    scope = name
    base = f"/roles/{name}"
    main = (
        hidden(csrf, version)
        + field(
            "node_name",
            f"Node name (up to {NAME_MAX_BYTES} bytes)",
            role["node_name"],
            scope=scope,
            maxlength=NAME_MAX_BYTES,
            required="",
        )
        + field(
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
        main += field(
            "advert_interval_hours",
            "Flood advert every (hours; 0 off, or 3 to 168)",
            "" if hours is None else hours,
            "number",
            scope=scope,
            min="0",
            max="168",
            step="1",
        )
    parts = [form(f"{base}/edit", main, "Save")]
    if role["kind"] == "companion":
        where = role["location"] or ["", ""]
        place = (
            hidden(csrf, None)
            + field(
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
            + field(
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
        parts.append(form(f"{base}/location", place, "Save location"))
        none = hidden(csrf, None) + '<input type="hidden" name="clear" value="1">'
        parts.append(form(f"{base}/location", none, "No location", quiet=True))
    if role["kind"] == "companion":
        phone = (
            hidden(csrf, version)
            + choice(
                "access",
                "Phone access (MeshCore app over Wi-Fi)",
                [("off", "Off: this host only"), ("on", "On: the addresses below")],
                "on" if role["phone_access"] else "off",
                scope,
            )
            + field(
                "allow",
                "Phone addresses allowed (home network, space or comma between)",
                " ".join(role["allow"]),
                scope=scope,
                autocomplete="off",
            )
        )
        parts.append(form(f"{base}/phone", phone, "Save phone access"))
    parts.append(identity_forms(role, csrf))
    gone = hidden(csrf, version)
    parts.append(
        form(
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
    restart = form(
        "/radio/restart",
        hidden(csrf, None),
        "Restart radio",
        warn=True,
        confirm="Restart the radio? Every role goes off the air for a few seconds.",
    )
    if version is None:
        return f'<details class="edit"><summary>Edit radio</summary>{restart}</details>'
    inner = (
        hidden(csrf, version)
        + choice("region", "Region", regions, region_name, "radio")
        + choice("preset", "Preset", presets, next(iter(region.presets)), "radio")
        + field(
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
        + choice(
            "receive_amplifier",
            "Receive amplifier",
            [("on", "On"), ("off", "Off"), ("unset", "Leave as the modem has it")],
            amp,
            "radio",
        )
    )
    save = form(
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
        hidden(csrf, version)
        + choice("kind", "Kind", kinds, "companion", "add")
        + field(
            "name",
            "Role name (letters, digits, - or _)",
            scope="add",
            required="",
            pattern="[A-Za-z0-9_-]+",
            maxlength=40,
        )
        + field("node_name", "Node name", scope="add", required="", maxlength=NAME_MAX_BYTES)
        + field("port", "Port", "", "number", scope="add", min="1024", max="65535", required="")
        + field(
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
    upload = (
        hidden(csrf, version)
        + field(
            "backup",
            "MeshCore backup file (version 2 JSON)",
            kind="file",
            scope="imp",
            accept=".json,application/json",
            required="",
        )
        + field(
            "name", "Role name", scope="imp", required="", pattern="[A-Za-z0-9_-]+", maxlength=40
        )
        + field("port", "Port", "", "number", scope="imp", min="1024", max="65535", required="")
        + field(
            "share",
            "Airtime share %",
            "",
            "number",
            scope="imp",
            min="0.1",
            max="100",
            step="0.1",
            required="",
        )
    )
    return form("/roles/add", inner, "Add role") + (
        '<details class="edit"><summary>Import a companion from a backup</summary>'
        + form("/roles/import", upload, "Import backup")
        + "</details>"
    )


def admin_forms(csrf: str) -> str:
    password = (
        hidden(csrf, None)
        + field(
            "current",
            "Current password",
            kind="password",
            scope="pw",
            autocomplete="current-password",
            required="",
        )
        + field(
            "new",
            "New password (12 or more characters)",
            kind="password",
            scope="pw",
            autocomplete="new-password",
            required="",
            minlength="12",
        )
        + field(
            "confirm",
            "New password again",
            kind="password",
            scope="pw",
            autocomplete="new-password",
            required="",
            minlength="12",
        )
    )
    everywhere = form(
        "/admin/sign-out-all",
        hidden(csrf, None),
        "Sign out everywhere",
        warn=True,
        confirm="Sign out every browser, this one too?",
    )
    return (
        form("/admin/password", password, "Change password")
        + everywhere
        + '<p class="note" data-f="message" role="status" aria-live="polite"></p>'
    )
