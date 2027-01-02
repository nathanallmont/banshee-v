"""The admin screen's editing forms (AC15); every value passes through escape."""

from __future__ import annotations

from html import escape
from typing import Any

from banshee_v.advert import NAME_MAX_BYTES
from banshee_v.airtime import BANDWIDTHS_HZ
from banshee_v.presets import (
    CODING_RATES,
    CUSTOM,
    MAX_TX_POWER_DBM,
    PRESETS,
    SPREADING_FACTORS,
    matching,
)
from banshee_v.send_rules import MAX_HOPS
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
        + f'<input type="hidden" name="node_name_shown" value="{escape(str(role["node_name"]))}">'
        + field(
            "node_name",
            "Node name",
            role["node_name"],
            scope=scope,
            title=f"Up to {NAME_MAX_BYTES} bytes",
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
    if role["kind"] in ("guest", "app", "bot"):
        hours = role["advert_interval_hours"]
        main += field(
            "advert_interval_hours",
            "Flood advert (hours)",
            "" if hours is None else hours,
            "number",
            scope=scope,
            placeholder="0 for off, or 3 to 168",
            title="0 for off, or 3 to 168",
            min="0",
            max="168",
            step="1",
        )
    if role["kind"] == "app":
        main += field(
            "data_channels",
            "Private data channels",
            ", ".join(role["data_channels"]),
            scope=scope,
            placeholder="none",
            autocomplete="off",
            hint="Names from Data channels, separated by commas.",
        )
    if role["max_hops"] is not None:
        low, high = MAX_HOPS
        main += field(
            "max_hops",
            "Relay hop limit",
            role["max_hops"],
            "number",
            scope=scope,
            title=f"{low} to {high}: a flood that has come this many hops is not relayed",
            min=str(low),
            max=str(high),
            step="1",
            required="",
        )
    parts = [form(f"{base}/edit", main, "Save")]
    if role["kind"] == "guest":
        parts.append(
            form(
                f"{base}/passwords", hidden(csrf, None) + _passwords(scope, False), "Save passwords"
            )
        )
    if role["kind"] in ("companion", "guest", "app", "bot"):
        where = role["location"] or ["", ""]
        # A guest's location is in the settings file, so its forms carry the file's version.
        kept = version if role["kind"] == "guest" else None
        place = (
            hidden(csrf, kept)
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
        parts.append(form(f"{base}/location/clear", hidden(csrf, kept), "No location", quiet=True))
    if role["kind"] == "companion":
        phone = (
            hidden(csrf, version)
            + choice(
                "access",
                "Phone access",
                [("off", "Off: the banshee-v computer only"), ("on", "On: the phone addresses")],
                "on" if role["phone_access"] else "off",
                scope,
            )
            + field(
                "allow",
                "Your phone's IP address",
                " ".join(role["allow"]),
                scope=scope,
                placeholder="e.g. 192.168.1.20",
                title="Home network addresses, separated by spaces or commas",
                autocomplete="off",
                hint="On the phone: Wi-Fi settings, your network, IP address."
                " For more than one phone, separate them with spaces.",
            )
        )
        parts.append(form(f"{base}/phone", phone, "Save phone access"))
    if role["kind"] == "app":
        parts.append(_token_forms(name, csrf))
    if role["kind"] == "bot":
        parts.insert(
            0, f'<a class="open-studio" href="/studio?bot={escape(name)}">Open in Bot Studio</a>'
        )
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
    return f'<div class="edit">{"".join(parts)}</div>'


def _token_forms(name: str, csrf: str) -> str:
    """Item 27 AC1: the token the app connects with, shown after the password; or a new one."""
    show = (
        f'<form method="post" action="/roles/{escape(name)}/token" class="act edit-form show-key">'
        + hidden(csrf, None)
        + field(
            "password",
            "Admin password, to show the token",
            kind="password",
            scope=f"{name}-token",
            required="",
            autocomplete="current-password",
        )
        + '<button type="submit" class="quiet">Show token</button>'
        '<output class="key" data-f="key"></output></form>'
    )
    renew = form(
        f"/roles/{name}/token/new",
        hidden(csrf, None),
        "New token",
        warn=True,
        confirm=f"Make a new token for {name}? The app stops until it has the new one.",
    )
    return f'<div class="identity"><h3>Token</h3>{show}{renew}</div>'


def _chosen_preset(snapshot: dict[str, Any]) -> str:
    """The preset saved, else the one the settings match, else custom."""
    if snapshot["preset"]:
        return str(snapshot["preset"])
    found = matching(
        snapshot["frequency_hz"],
        snapshot["bandwidth_hz"],
        snapshot["spreading_factor"],
        snapshot["coding_rate"],
    )
    return found.key if found else CUSTOM


def _khz(bandwidth_hz: float) -> str:
    return f"{bandwidth_hz / 1000:g}"


def custom_fields(snapshot: dict[str, Any]) -> str:
    """Hand-set LoRa settings, shown only when Custom is the preset."""
    bandwidths = [(_khz(bw), f"{_khz(bw)} kHz") for bw in sorted(BANDWIDTHS_HZ)]
    return (
        '<div class="custom-radio" data-custom>'
        + field(
            "frequency_mhz",
            "Frequency (MHz)",
            f"{snapshot['frequency_hz'] / 1e6:.3f}",
            "number",
            scope="radio",
            min="863",
            max="928",
            step="0.001",
        )
        + choice("bandwidth_khz", "Bandwidth", bandwidths, _khz(snapshot["bandwidth_hz"]), "radio")
        + choice(
            "spreading_factor",
            "Spreading factor",
            [(str(n), str(n)) for n in SPREADING_FACTORS],
            str(snapshot["spreading_factor"]),
            "radio",
        )
        + choice(
            "coding_rate",
            "Coding rate",
            [(str(n), str(n)) for n in CODING_RATES],
            str(snapshot["coding_rate"]),
            "radio",
        )
        + "</div>"
    )


def airtime_editor(snapshot: dict[str, Any], csrf: str, version: str | None) -> str:
    """Item 17 AC6: Bulk's and Chat's ceilings and a repeater's part per source node."""
    if version is None:
        return ""
    limits = snapshot["airtime_limits"]

    def percent(name: str, label: str, value: float, hint: str, low: str = "1") -> str:
        return field(
            name,
            label,
            f"{value * 100:g}",
            "number",
            scope="airtime",
            min=low,
            max="100",
            step="1",
            required="",
            hint=hint,
        )

    inner = (
        hidden(csrf, version)
        + percent(
            "bulk_ceiling",
            "Bulk ceiling %",
            limits["bulk"],
            "Adverts and other bulk send only while the hour is under this part of the total.",
        )
        + percent(
            "chat_ceiling",
            "Chat ceiling %",
            limits["chat"],
            "Messages and requests send while under this; ACKs and paths may use it all.",
        )
        + percent(
            "node_part",
            "Repeater per node %",
            limits["node_part"],
            "One source node may use at most this part of a repeater's share.",
        )
    )
    return f'<div class="edit">{form("/airtime", inner, "Save limits")}</div>'


def radio_editor(snapshot: dict[str, Any], csrf: str, version: str | None) -> str:
    """MeshCore's presets or custom settings, power (capped), receive amplifier, restart."""
    presets = [(key, p.label) for key, p in PRESETS.items()] + [(CUSTOM, "Custom settings")]
    amp = {True: "on", False: "off", None: "unset"}[snapshot["receive_amplifier"]]
    restart = form(
        "/radio/restart",
        hidden(csrf, None),
        "Restart radio",
        warn=True,
    )
    if version is None:
        return f'<div class="edit">{restart}</div>'
    inner = (
        hidden(csrf, version)
        + choice("preset", "Preset", presets, _chosen_preset(snapshot), "radio")
        + field(
            "tx_power_dbm",
            f"Power (at most {MAX_TX_POWER_DBM})",
            min(snapshot["tx_power_dbm"], MAX_TX_POWER_DBM),
            "number",
            scope="radio",
            min="-9",
            max=MAX_TX_POWER_DBM,
            step="1",
            required="",
        )
        + choice(
            "receive_amplifier",
            "Receive amplifier" + (" (not fitted)" if snapshot.get("no_amplifier") else ""),
            [("on", "On"), ("off", "Off"), ("unset", "Leave as the modem has it")],
            amp,
            "radio",
        )
        + custom_fields(snapshot)
    )
    save = form(
        "/radio",
        inner,
        "Save radio",
    )
    return f'<div class="edit">{save}{restart}</div>'


def _passwords(scope: str, required: bool) -> str:
    """A room server's admin and guest passwords; on a tile, a blank one is kept."""
    extra = {"required": ""} if required else {"placeholder": "Blank keeps it"}
    return "".join(
        field(
            name,
            label,
            kind="password",
            scope=scope,
            autocomplete="new-password",
            **extra,
        )
        for name, label in (
            ("admin_password", "Admin password"),
            ("guest_password", "Guest password"),
        )
    )


def port_field(scope: str, free: list[int]) -> str:
    """A role's local TCP port, with free ones on this computer offered to pick."""
    picks = "".join(
        f'<button type="button" class="pick" data-port="{p}">{p}</button>' for p in free
    )
    hint = "A free port on this computer, used inside it only." + (
        f' Free now: <span class="picks">{picks}</span>' if free else ""
    )
    return field(
        "port",
        "Local TCP port",
        free[0] if free else "",
        "number",
        scope=scope,
        min="1024",
        max="65535",
        required="",
        hint=hint,
    )


def add_role_form(
    csrf: str, version: str | None, has_guest: bool, free: list[int] | None = None
) -> str:
    if version is None:
        return "<p>The settings file cannot be read; fix it by hand to make changes here.</p>"
    kinds = [("companion", "Companion")]
    if has_guest:
        kinds.append(("room_server", "Room server"))
        kinds.append(("repeater", "Repeater"))
    kinds.append(("app", "App (a program on this computer)"))
    inner = (
        hidden(csrf, version)
        + (choice("kind", "Kind", kinds, "companion", "add"))
        + field("node_name", "Node name", scope="add", required="", maxlength=NAME_MAX_BYTES)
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
        + port_field("add", free or [])
        + (
            f'<div class="room-only" data-room hidden>{_passwords("add", True)}</div>'
            if has_guest
            else ""
        )
    )
    upload = (
        hidden(csrf, version)
        + field(
            "backup",
            "Backup file",
            kind="file",
            scope="imp",
            accept=".json,application/json",
            required="",
        )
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
        + port_field("imp", free or [])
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
            "New password",
            kind="password",
            scope="pw",
            placeholder="12 or more characters",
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
    )
    return (
        form("/admin/password", password, "Change password")
        + everywhere
        + '<p class="note" data-f="message" role="status" aria-live="polite"></p>'
    )
