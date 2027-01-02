"""The admin screen's changes as edits to the settings file's data (AC15).

Each returns a function the settings file applies before its full check (AC4); nothing here
decides whether a value is allowed, so the file and the screen share one set of rules.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from banshee_v.alerts import AlertRules
from banshee_v.presets import CUSTOM, PRESETS
from banshee_v.settings import Settings, check_role_name, default_alerts

Raw = dict[str, Any]
Edit = Callable[[Raw], None]
KINDS = ("companion", "room_server", "repeater", "app")
ADVERT_HOURS = 12  # A new repeater's or app's flood advert, twice a day until changed.
REPEATER_TEMPLATE = "repeater.yaml.template"
ROOM_TEMPLATE = "room-server.yaml.template"
# Where the installer puts the program that runs room servers and repeaters.
GUEST_PYTHON = "/opt/banshee-v/guest-venv/bin/python"


def role_entry(raw: Raw, name: str) -> dict[str, Any]:
    for entry in raw.get("roles", []):
        if isinstance(entry, dict) and entry.get("name") == name:
            return entry
    raise KeyError(name)


def number(text: str, what: str) -> float:
    """A number typed on the screen; ValueError naming the field otherwise."""
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{what} must be a number") from None
    if not math.isfinite(value):
        raise ValueError(f"{what} must be a number")
    return value


def whole(text: str, what: str) -> int:
    value = number(text, what)
    if value != int(value):
        raise ValueError(f"{what} must be a whole number")
    return int(value)


def edit_role(
    name: str,
    *,
    node_name: str | None = None,
    share: float | None = None,
    advert_interval_hours: int | None = None,
    max_hops: int | None = None,
    data_channels: str | None = None,
) -> Edit:
    def edit(raw: Raw) -> None:
        entry = role_entry(raw, name)
        if node_name is not None:
            entry["node_name"] = node_name
        if share is not None:
            entry["share"] = share
        if advert_interval_hours is not None:
            entry["advert_interval_hours"] = advert_interval_hours
        if max_hops is not None:
            entry["max_hops"] = max_hops
        if data_channels is not None:
            if entry.get("kind") != "app":
                raise ValueError("data channels are set here for apps only")
            names = [name.strip() for name in data_channels.split(",")]
            entry["data_channels"] = [name for name in names if name]

    return edit


def airtime_limits(bulk_ceiling: float, chat_ceiling: float, node_part: float) -> Edit:
    """Item 17 AC6: Bulk's and Chat's ceilings and a repeater's part per source node."""

    def edit(raw: Raw) -> None:
        raw["airtime"].update(
            bulk_ceiling=bulk_ceiling, chat_ceiling=chat_ceiling, node_part=node_part
        )

    return edit


def alert_rules(rules: AlertRules) -> Edit:
    """Item 24 AC9. All at their defaults leaves no table, so an older version still starts."""

    def edit(raw: Raw) -> None:
        raw.pop("alerts", None)
        if rules != default_alerts(raw["health"]["stale_after_s"]):
            raw["alerts"] = asdict(rules)

    return edit


def guest_location(name: str, at: tuple[float, float] | None) -> Edit:
    """A room server's or repeater's advertised location; none is 0, 0, as MeshCore has it."""
    lat, lon = at if at is not None else (0.0, 0.0)

    def edit(raw: Raw) -> None:
        entry = role_entry(raw, name)
        if entry.get("kind") != "guest":
            raise ValueError("this location is for room servers and repeaters")
        entry.update(latitude=lat, longitude=lon)

    return edit


def phone_access(name: str, on: bool, addresses: str) -> Edit:
    """AC14: listen on the home network for the listed addresses only, or on the host only."""
    allow = [a for a in addresses.replace(",", " ").split() if a]

    def edit(raw: Raw) -> None:
        entry = role_entry(raw, name)
        if entry.get("kind") != "companion":
            raise ValueError("phone access is for companions")
        if on:
            entry.update(bind="0.0.0.0", allow=allow)  # noqa: S104 - Checked by the allow list.
        else:
            entry.pop("bind", None)
            entry.pop("allow", None)

    return edit


def allow_address(name: str, address: str) -> Edit:
    """Item 14: one more address for a companion whose phone access is on."""

    def edit(raw: Raw) -> None:
        entry = role_entry(raw, name)
        if entry.get("kind") != "companion":
            raise ValueError("phone access is for companions")
        if not entry.get("allow"):
            raise ValueError("phone access is off")
        if address not in entry["allow"]:
            entry["allow"] = [*entry["allow"], address]

    return edit


def remove_role(name: str) -> Edit:
    """The role leaves the settings; its key and state files stay where they are."""

    def edit(raw: Raw) -> None:
        role_entry(raw, name)
        raw["roles"] = [r for r in raw["roles"] if r.get("name") != name]

    return edit


def _folders(settings: Settings) -> tuple[Path, Path]:
    """Where new roles keep their keys and their state."""
    keys = settings.roles[0].key_file.parent
    states = [r.state_file.parent for r in settings.roles if r.state_file is not None]
    return keys, states[0] if states else keys.parent / "state"


def guests_ready(settings: Settings) -> bool:
    """Whether a room server or repeater can be added: there is one to copy, or the installer's."""
    if any(r.kind == "guest" for r in settings.roles):
        return True
    folder = _folders(settings)[0].parent
    needed = (Path(GUEST_PYTHON), folder / ROOM_TEMPLATE, folder / REPEATER_TEMPLATE)
    return all(path.exists() for path in needed)


def _guest_files(settings: Settings, kind: str, name: str) -> tuple[list[str], Path, Path]:
    """A new guest's command, template and config: like the first guest's, or the installer's."""
    model = next((r for r in settings.roles if r.kind == "guest"), None)
    if model is None:
        if not guests_ready(settings):
            raise ValueError(
                "the program for room servers and repeaters is not installed;"
                " run deploy/install.sh again and look for an error"
            )
        folder = _folders(settings)[0].parent
        command = [GUEST_PYTHON, "-m", "repeater.main", "--config", "{{config_file}}"]
        template = folder / (REPEATER_TEMPLATE if kind == "repeater" else ROOM_TEMPLATE)
        return command, template, folder / f"{name}.yaml"
    if model.config_template is None:
        raise ValueError("the room server or repeater to copy has no template")
    template = model.config_template
    if kind == "repeater":
        template = template.with_name(REPEATER_TEMPLATE)
    elif model.send_rule == "repeater":
        template = template.with_name(ROOM_TEMPLATE)
    if template != model.config_template and not template.exists():
        raise ValueError(f"the {kind.replace('_', ' ')} needs {template} on this host")
    return list(model.command), template, _config_file(model.config_file, name)


def files_kept(settings: Settings, name: str) -> bool:
    """Whether a role removed earlier left its key or state under this name."""
    keys, state = _folders(settings)
    files = (keys / f"{name}.key", state / f"{name}.json", state / f"{name}.bot.json")
    return any(file.exists() for file in files)


def role_name_for(settings: Settings, node_name: str, kind: str, *, unused: bool = False) -> str:
    """A role's internal name, made from its node name: plain letters and digits, never taken.

    With unused, nor is it one whose files a removed role left behind.
    """
    words = "".join(ch.lower() if ch.isascii() and ch.isalnum() else "-" for ch in node_name)
    base = "-".join(part for part in words.split("-") if part)[:32] or kind.replace("_", "-")
    taken = {r.name for r in settings.roles}
    name, n = base, 2
    while name in taken or (unused and files_kept(settings, name)):
        name, n = f"{base}-{n}", n + 1
    return name


def add_role(
    settings: Settings, kind: str, name: str, node_name: str, port: int, share: float
) -> Edit:
    """A new companion, room server, repeater or app; its key is made when it is built."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    check_role_name(name)
    keys, state = _folders(settings)
    entry: dict[str, Any] = {"name": name, "share": share, "port": port, "node_name": node_name}
    entry["key_file"] = str(keys / f"{name}.key")
    if kind == "companion":
        entry.update(kind="companion", state_file=str(state / f"{name}.json"))
    elif kind == "app":
        entry.update(
            kind="app",
            state_file=str(state / f"{name}.json"),
            token_file=str(keys / f"{name}.token"),
            advert_interval_hours=ADVERT_HOURS,
        )
    else:
        command, template, config = _guest_files(settings, kind, name)
        entry.update(
            kind="guest",
            host_key_file=str(keys / f"{name}-host.key"),
            token_file=str(keys / f"{name}.token"),
            command=command,
            config_template=str(template),
            config_file=str(config),
            send_rule="repeater" if kind == "repeater" else "room_server",
        )
        if kind == "repeater":
            entry["advert_interval_hours"] = ADVERT_HOURS

    def edit(raw: Raw) -> None:
        raw["roles"].append(dict(entry))

    return edit


MIN_SHARE = 0.001  # The least a node is left with when a bot takes some of its share.


def share_short(shares: Iterable[float], share: float, total: float) -> float:
    """How much of a new share is not free."""
    return max(0.0, round(sum(shares) + share - total, 6))


def add_bot(
    settings: Settings, name: str, node_name: str, share: float, take_from: str = ""
) -> Edit:
    """Item 41: a new bot; its file of blocks is written before this, its key when it is built.

    AC6: with too little airtime free, the rest comes from the node named, and no other.
    """
    check_role_name(name)
    keys, state = _folders(settings)
    entry: dict[str, Any] = {
        "name": name,
        "kind": "bot",
        "share": share,
        "node_name": node_name,
        "key_file": str(keys / f"{name}.key"),
        "state_file": str(state / f"{name}.json"),
        "bot_file": str(bot_file(settings, name)),
        "advert_interval_hours": ADVERT_HOURS,
    }

    def edit(raw: Raw) -> None:
        total = raw["airtime"]["total_fraction"]
        short = share_short((role["share"] for role in raw["roles"]), share, total)
        if short:
            if not take_from:
                raise ValueError("there is not enough free airtime; choose a node to take it from")
            giver = role_entry(raw, take_from)
            if giver["share"] - short < MIN_SHARE:
                raise ValueError(f"{take_from} has too little airtime to give")
            giver["share"] = round(giver["share"] - short, 6)
        raw["roles"].append(dict(entry))

    return edit


def bot_file(settings: Settings, name: str) -> Path:
    return _folders(settings)[1] / f"{name}.bot.json"


def _config_file(model: Path | None, name: str) -> Path:
    if model is None:
        raise ValueError("the room server to copy has no config file")
    return model.parent / f"{name}{model.suffix}"


@dataclass(frozen=True)
class Custom:
    """Hand-set LoRa settings, as the MeshCore app allows."""

    frequency_hz: int
    bandwidth_hz: float
    spreading_factor: int
    coding_rate: int


def edit_radio(
    *,
    preset: str,
    custom: Custom | None,
    tx_power_dbm: int,
    receive_amplifier: bool | None,
) -> Edit:
    """AC5: a preset (or custom settings) sets the frequency and LoRa settings together."""
    if preset == CUSTOM:
        if custom is None:
            raise ValueError(
                "radio: custom needs frequency, bandwidth, spreading factor and coding rate"
            )
        chosen = custom
    elif preset in PRESETS:
        known = PRESETS[preset]
        chosen = Custom(
            known.frequency_hz, known.bandwidth_hz, known.spreading_factor, known.coding_rate
        )
    else:
        raise ValueError("radio.preset: pick one of the presets or custom")

    def edit(raw: Raw) -> None:
        radio = raw["radio"]
        radio.pop("region", None)
        bandwidth = chosen.bandwidth_hz
        radio.update(
            preset=preset,
            frequency_hz=chosen.frequency_hz,
            bandwidth_hz=int(bandwidth) if bandwidth.is_integer() else bandwidth,
            spreading_factor=chosen.spreading_factor,
            coding_rate=chosen.coding_rate,
            tx_power_dbm=tx_power_dbm,
        )
        if receive_amplifier is None:
            radio.pop("receive_amplifier", None)
        else:
            radio["receive_amplifier"] = receive_amplifier

    return edit
