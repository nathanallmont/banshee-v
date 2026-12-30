"""Item 24: the alerts, this computer's card and the charts; figures and rows come by console.js."""

from __future__ import annotations

from typing import Any

from banshee_v.alerts import AlertRules
from banshee_v.settings import ALERT_NUMBERS
from banshee_v.web.forms import choice, field, form, hidden

SPANS = (("day", "Day"), ("week", "Week"), ("month", "30 days"))
ROLE_CHARTS = (
    ("heard", "Packets heard"),
    ("sent", "Packets sent"),
    ("airtime_s", "Airtime"),
    ("refused", "Sends refused"),
)
HOST_CHARTS = (
    ("cpu", "CPU"),
    ("memory", "Memory"),
    ("temperature", "Temperature"),
    ("disk_free", "Storage free"),
)
HOST_TILES = (
    ("cpu", "CPU"),
    ("memory", "Memory"),
    ("temperature", "Temperature"),
    ("power", "Power"),
    ("disk", "Storage free"),
    ("uptime", "Running for"),
)
NUMBERS = (
    ("share_percent", "Airtime share used %", "Of a role's own share."),
    ("total_percent", "Total airtime used %", "Of what the whole radio may use in an hour."),
    ("quiet_minutes", "Role quiet, minutes", "It has heard and sent nothing for this long."),
    ("hot_c", "Computer hot, °C", "At this heat or more."),
    ("disk_free_percent", "Storage left %", "Less than this free."),
)
SWITCHES = (
    ("radio", "Radio lost or not answering"),
    ("crash", "A role stops by itself"),
    ("restart", "banshee-v restarts"),
    ("power", "Weak power, or slowed down"),
)


def charts(url: str, shown: tuple[tuple[str, str], ...], down: str) -> str:
    """Small charts over one span; loaded when their panel opens."""
    spans = "".join(
        f'<button type="button" class="pick" data-span="{key}" '
        f'aria-pressed="{"true" if key == "day" else "false"}">{label}</button>'
        for key, label in SPANS
    )
    plots = "".join(
        f'<figure class="chart" data-chart="{key}"><figcaption><span>{label}</span>'
        "<output data-readout>&nbsp;</output></figcaption><div data-plot></div></figure>"
        for key, label in shown
    )
    return (
        f'<div class="history" data-history="{url}" data-down="{down}">'
        f'<div class="history-head"><h3 class="facts-head">History</h3>'
        f'<span class="picks">{spans}</span></div>'
        '<p class="note" data-f="history-says" role="status" hidden></p>'
        f'<div class="charts">{plots}</div>'
        f'<p class="hint" data-shaded hidden>Shaded: {down}.</p></div>'
    )


def role_charts(name: str) -> str:
    return charts(f"/history/roles/{name}", ROLE_CHARTS, "off")


def host_tiles() -> str:
    tiles = "".join(
        f'<div class="tile" data-host="{key}"><span class="tile-label">{label}</span>'
        f'<span class="tile-value" data-f="host-{key}">-</span>'
        f'<span class="tile-caption" data-f="host-{key}-more">&nbsp;</span></div>'
        for key, label in HOST_TILES
    )
    return f'<div class="savings host">{tiles}</div>'


def host_charts() -> str:
    return charts("/history/host", HOST_CHARTS, "weak power or slowed")


def alert_list() -> str:
    return (
        '<ul class="alerts" data-list="alerts"></ul>'
        '<p class="hint">Times are UTC. An alert clears once the trouble has been gone for '
        "5 minutes. Kept for 30 days.</p>"
    )


def rules_form(rules: AlertRules, csrf: str, version: str | None) -> str:
    """AC9: 0 turns a number's rule off, so its least is 0; the server checks the rest."""
    if version is None:
        return ""
    numbers = "".join(
        field(
            key,
            label,
            getattr(rules, key),
            "number",
            scope="alerts",
            min="0",
            max=ALERT_NUMBERS[key][1],
            step="1",
            required="",
            hint=hint,
        )
        for key, label, hint in NUMBERS
    )
    on_off = [("on", "Alert"), ("off", "Off")]
    switches = "".join(
        choice(key, label, on_off, "on" if getattr(rules, key) else "off", "alerts")
        for key, label in SWITCHES
    )
    inner: Any = hidden(csrf, version) + numbers + switches
    return (
        '<h3 class="facts-head">When to alert</h3><p class="hint">0 turns a number off.</p>'
        f'<div class="edit alert-rules">{form("/alerts/rules", inner, "Save rules")}</div>'
    )
