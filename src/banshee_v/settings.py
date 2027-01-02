"""One TOML settings file per deployment, checked strictly: anything unexpected stops the start."""

from __future__ import annotations

import ipaddress
import tomllib
from collections.abc import Mapping, Set
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from banshee_v.advert import check_node_name
from banshee_v.airtime import LoraSettings, meshcore_preamble
from banshee_v.alerts import AlertRules
from banshee_v.budget import AirtimeBudget
from banshee_v.classes import BULK, CHAT, URGENT, Class
from banshee_v.listen import MAX_WAIT_S, RETRY_MS, ListenRules
from banshee_v.network import home_network
from banshee_v.presets import CUSTOM, LEGACY_REGIONS, MAX_TX_POWER_DBM, PRESETS, check_custom
from banshee_v.send_rules import DEFAULT_MAX_HOPS, MAX_HOPS

ROLE_KINDS = frozenset({"companion", "guest", "app", "bot"})
MAX_BOTS = 10  # Item 41.
SEND_RULES = frozenset({"room_server", "repeater"})
# Item 17 AC5: the part of a repeater's share one source node may use, by default (AC6).
SOURCE_PART = 0.25
# Item 17 AC6: the limits the admin screen sets, optional in [airtime], with their defaults.
LIMIT_DEFAULTS = {"bulk_ceiling": 0.70, "chat_ceiling": 0.90, "node_part": SOURCE_PART}
LIMIT_KEYS = frozenset(LIMIT_DEFAULTS)
MODEM_KINDS = frozenset({"usb", "tcp", "meshcore"})
# Item 24 AC9: each alert number's least and most; 0 turns its rule off.
ALERT_NUMBERS = {
    "share_percent": (50, 100),
    "total_percent": (50, 100),
    "quiet_minutes": (5, 1440),
    "hot_c": (40, 100),
    "disk_free_percent": (1, 50),
}
ALERT_DEFAULTS = AlertRules()
ALERT_SWITCHES = ("radio", "crash", "restart", "power")
LOOPBACK = "127.0.0.1"
# The SX1262's own range; the legal limit is the deployment's to set within it.
TX_POWER_DBM = (-9, 22)
FREQUENCY_HZ = (150_000_000, 960_000_000)


@dataclass(frozen=True)
class ModemSettings:
    kind: str
    device: str | None = None
    host: str | None = None
    port: int | None = None
    token_file: Path | None = None


@dataclass(frozen=True)
class RoleSettings:
    name: str
    kind: str
    share: float
    key_file: Path
    port: int
    node_name: str = ""
    bind: str = LOOPBACK
    # AC14: phone access. Off the host, a companion accepts only these addresses (and loopback).
    allow: tuple[str, ...] = ()
    # Companions only: contacts, channels, name and settings across restarts.
    state_file: Path | None = None
    # Guests only (ADR 0002).
    host_key_file: Path | None = None
    token_file: Path | None = None
    command: tuple[str, ...] = ()
    config_template: Path | None = None
    config_file: Path | None = None
    send_rule: str = ""
    # Apps only (item 27): the private data channels it may use.
    data_channels: tuple[str, ...] = ()
    # Bots only (item 41): the blocks it is made of, with its lists and counters.
    bot_file: Path | None = None
    # Guests, apps and bots: the flood advert interval, 0 (off) or 3 to 168 hours.
    advert_interval_hours: int | None = None
    # Repeaters only (item 18 AC6): a flood is relayed only while it has come fewer hops than this.
    max_hops: int | None = None
    # Guests only: the advertised location set on the admin screen; 0, 0 is none.
    location: tuple[float, float] | None = None


@dataclass(frozen=True)
class AdminSettings:
    """The admin screen (ADR 0004): off unless [admin] is in the file."""

    listen: str
    port: int  # Plain HTTP: only sends browsers to https_port (console security AC8).
    admin_file: Path
    https_port: int = 8443

    @property
    def cert_file(self) -> Path:
        return self.admin_file.with_name("console-cert.pem")

    @property
    def key_file(self) -> Path:
        return self.admin_file.with_name("console-key.pem")


@dataclass(frozen=True)
class Settings:
    lora: LoraSettings
    total_fraction: float
    window_s: float
    stale_after_s: float
    roles: tuple[RoleSettings, ...]
    frequency_hz: int
    tx_power_dbm: int
    modem: ModemSettings
    health_file: Path
    health_interval_s: float
    # The Heltec V4.3's front-end receive amplifier; None leaves the modem as it is (item 74).
    receive_amplifier: bool | None = None
    admin: AdminSettings | None = None
    # Item 6: the echo history, appended once a minute; None keeps counts in memory only.
    echo_log: Path | None = None
    marked_nodes_file: Path | None = None
    # Item 18: the map of the mesh for other programs to read; None keeps no map.
    route_map: Path | None = None
    # The safety net's listening test: where its counts go; None leaves it off.
    relay_watch: Path | None = None
    # Item 39's listening test: where its counts go; None leaves it off.
    damage_watch: Path | None = None
    # AC5: the preset chosen on the admin screen (or "custom"); None leaves the file's own values.
    preset: str | None = None
    # Item 17 AC6: Bulk's and Chat's ceilings as parts of the total, and a repeater's part per
    # source node; set on the admin screen, applied without a radio restart.
    bulk_ceiling: float = LIMIT_DEFAULTS["bulk_ceiling"]
    chat_ceiling: float = LIMIT_DEFAULTS["chat_ceiling"]
    node_part: float = LIMIT_DEFAULTS["node_part"]
    # Item 25 AC6: how long a send waits for a quiet channel and how often it checks again;
    # MeshCore's own values by default. Settings file only, not on the admin screen.
    lbt_max_wait_s: float = MAX_WAIT_S
    lbt_retry_ms: int = RETRY_MS
    alerts: AlertRules = ALERT_DEFAULTS

    @property
    def listen_rules(self) -> ListenRules:
        return ListenRules(max_wait_s=self.lbt_max_wait_s, retry_s=self.lbt_retry_ms / 1000)

    @property
    def history_file(self) -> Path | None:
        """Item 24: beside the admin screen's own file; with no screen there is none."""
        return None if self.admin is None else self.admin.admin_file.with_name("history.db")

    @property
    def roles_off_file(self) -> Path | None:
        """Which roles were switched off on the admin screen (roles_off.py)."""
        return None if self.admin is None else self.admin.admin_file.with_name("roles-off.json")

    @property
    def radio_ok_file(self) -> Path | None:
        """The link told that the radio works, if its owner put one there (radio_ok.py)."""
        return None if self.admin is None else self.admin.admin_file.with_name("radio-ok-link.txt")

    @property
    def shares(self) -> dict[str, float]:
        return {role.name: role.share for role in self.roles}

    @property
    def source_parts(self) -> dict[str, float]:
        """Item 17 AC5: each repeater gives one source node at most this part of its share."""
        return {r.name: self.node_part for r in self.roles if r.send_rule == "repeater"}

    @property
    def ceilings(self) -> dict[Class, float]:
        """Item 17 AC3: how far into the total each class may go; Urgent always to all of it."""
        return {URGENT: 1.0, CHAT: self.chat_ceiling, BULK: self.bulk_ceiling}


def _table(
    data: Mapping[str, Any], where: str, required: set[str], optional: Set[str] = frozenset()
) -> None:
    unknown = sorted(set(data) - required - optional)
    missing = sorted(required - set(data))
    problems = [f"unknown {', '.join(unknown)}"] * bool(unknown)
    problems += [f"missing {', '.join(missing)}"] * bool(missing)
    if problems:
        raise ValueError(f"{where}: {'; '.join(problems)}")


def _get(data: Mapping[str, Any], key: str, kind: type | tuple[type, ...], where: str) -> Any:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, kind):
        raise ValueError(f"{where}.{key} has the wrong type")
    return value


def load_settings(path: Path) -> Settings:
    """Load and check the settings file; relative key paths are taken from the file's folder."""
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    return check_settings(data, path.parent)


def check_settings(data: Mapping[str, Any], base: Path) -> Settings:
    """The one set of rules for the file and the admin screen alike (AC4)."""
    _table(
        data,
        "settings",
        {"radio", "modem", "service", "airtime", "health", "roles"},
        {"admin", "alerts"},
    )
    radio, airtime, health = data["radio"], data["airtime"], data["health"]
    _table(
        radio,
        "radio",
        {
            "spreading_factor",
            "bandwidth_hz",
            "coding_rate",
            "preamble_symbols",
            "frequency_hz",
            "tx_power_dbm",
        },
        {"receive_amplifier", "preset", "region", "lbt_max_wait_s", "lbt_retry_ms"},
    )
    receive_amplifier = radio.get("receive_amplifier")
    if receive_amplifier is not None and not isinstance(receive_amplifier, bool):
        raise ValueError("radio.receive_amplifier must be true or false")
    _table(airtime, "airtime", {"total_fraction", "window_s"}, LIMIT_KEYS)
    limits = {key: _limit(airtime, key) for key in LIMIT_KEYS}
    if limits["bulk_ceiling"] > limits["chat_ceiling"]:
        raise ValueError("airtime.bulk_ceiling must not be above airtime.chat_ceiling")
    _table(health, "health", {"stale_after_s"})
    lora = LoraSettings(
        spreading_factor=_get(radio, "spreading_factor", int, "radio"),
        bandwidth_hz=_get(radio, "bandwidth_hz", (int, float), "radio"),
        coding_rate=_get(radio, "coding_rate", int, "radio"),
        preamble_symbols=_get(radio, "preamble_symbols", int, "radio"),
    )
    frequency_hz = _in_range(radio, "frequency_hz", FREQUENCY_HZ, "radio")
    tx_power_dbm = _in_range(radio, "tx_power_dbm", TX_POWER_DBM, "radio")
    preset = _preset(radio, lora, frequency_hz, tx_power_dbm)
    modem = _modem(data["modem"], base)
    if modem.kind == "meshcore":
        if tx_power_dbm < 0:
            raise ValueError("radio.tx_power_dbm must be 0 or more with MeshCore's modem software")
        lora = replace(lora, sent_preamble=meshcore_preamble(lora.spreading_factor))
    service = data["service"]
    _table(
        service,
        "service",
        {"health_file", "health_interval_s"},
        {"echo_log", "marked_nodes_file", "route_map", "relay_watch", "damage_watch"},
    )
    health_interval_s = float(_get(service, "health_interval_s", (int, float), "service"))
    if health_interval_s <= 0:
        raise ValueError("service.health_interval_s must be above 0")
    stale_after_s = float(_get(health, "stale_after_s", (int, float), "health"))
    if stale_after_s <= 0:
        raise ValueError("health.stale_after_s must be above 0")
    raw_roles = data["roles"]
    if not isinstance(raw_roles, list) or not raw_roles:
        raise ValueError("settings: at least one [[roles]] entry is needed")
    roles = tuple(_role(entry, i, base) for i, entry in enumerate(raw_roles))
    _unique([r.name for r in roles], "role name")
    _unique([str(r.port) for r in roles if r.kind != "bot"], "port")
    if sum(r.kind == "bot" for r in roles) > MAX_BOTS:
        raise ValueError(f"at most {MAX_BOTS} bots")
    settings = Settings(
        lora=lora,
        total_fraction=float(_get(airtime, "total_fraction", (int, float), "airtime")),
        window_s=float(_get(airtime, "window_s", (int, float), "airtime")),
        stale_after_s=stale_after_s,
        roles=roles,
        frequency_hz=frequency_hz,
        tx_power_dbm=tx_power_dbm,
        modem=modem,
        health_file=_path(_get(service, "health_file", str, "service"), base),
        health_interval_s=health_interval_s,
        echo_log=(
            _path(_get(service, "echo_log", str, "service"), base)
            if "echo_log" in service
            else None
        ),
        marked_nodes_file=(
            _path(_get(service, "marked_nodes_file", str, "service"), base)
            if "marked_nodes_file" in service
            else None
        ),
        route_map=(
            _path(_get(service, "route_map", str, "service"), base)
            if "route_map" in service
            else None
        ),
        relay_watch=(
            _path(_get(service, "relay_watch", str, "service"), base)
            if "relay_watch" in service
            else None
        ),
        damage_watch=(
            _path(_get(service, "damage_watch", str, "service"), base)
            if "damage_watch" in service
            else None
        ),
        receive_amplifier=receive_amplifier,
        preset=preset,
        admin=_admin(data["admin"], base, roles) if "admin" in data else None,
        alerts=_alerts(data.get("alerts", {}), default_alerts(stale_after_s)),
        lbt_max_wait_s=_above_zero(radio, "lbt_max_wait_s", MAX_WAIT_S, whole=False),
        lbt_retry_ms=int(_above_zero(radio, "lbt_retry_ms", RETRY_MS, whole=True)),
        **limits,
    )
    # The budget's own checks cover fractions, the window and shares over the total.
    try:
        AirtimeBudget(
            total_fraction=settings.total_fraction,
            window_s=settings.window_s,
            shares=settings.shares,
            source_parts=settings.source_parts,
            ceilings=settings.ceilings,
        )
    except ValueError as err:
        raise ValueError(f"airtime share: {err}") from None
    return settings


def check_role_name(name: str) -> str:
    """A role's name: letters, digits, - or _ (it goes into file names, addresses and pages)."""
    if not name or not all(ch.isalnum() or ch in "-_" for ch in name):
        raise ValueError("role name must be letters, digits, - or _, with no spaces")
    return name


def _above_zero(radio: Mapping[str, Any], key: str, default: float, *, whole: bool) -> float:
    """Item 25 AC6: an optional [radio] number above 0, or its default when left out."""
    if key not in radio:
        return default
    value = radio[key]
    what = "a whole number" if whole else "a number"
    if isinstance(value, bool) or not isinstance(value, int | float) or not value > 0:
        raise ValueError(f"radio.{key} must be {what} above 0")
    if whole and not isinstance(value, int):
        raise ValueError(f"radio.{key} must be {what} above 0")
    return float(value)


def _limit(airtime: Mapping[str, Any], key: str) -> float:
    """An optional airtime limit: a fraction above 0 and at most 1, or its default."""
    if key not in airtime:
        return LIMIT_DEFAULTS[key]
    value = airtime[key]
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value <= 1:
        raise ValueError(f"airtime.{key} must be a fraction above 0 and at most 1")
    return float(value)


def default_alerts(stale_after_s: float) -> AlertRules:
    """A role is quiet, until set otherwise, when its card says stale."""
    least, most = ALERT_NUMBERS["quiet_minutes"]
    return AlertRules(quiet_minutes=min(most, max(least, round(stale_after_s / 60))))


def _alerts(data: Any, default: AlertRules) -> AlertRules:
    """Item 24 AC9: any of the rules; those left out keep their defaults."""
    if not isinstance(data, dict):
        raise ValueError("alerts must be a table")
    _table(data, "alerts", set(), ALERT_NUMBERS.keys() | set(ALERT_SWITCHES))
    for key, value in data.items():
        if key in ALERT_SWITCHES:
            if not isinstance(value, bool):
                raise ValueError(f"alerts.{key} must be true or false")
        elif _get(data, key, int, "alerts") != 0:
            _in_range(data, key, ALERT_NUMBERS[key], "alerts")
    return replace(default, **data)


def _role(entry: Any, index: int, base: Path) -> RoleSettings:
    where = f"roles[{index}]"
    if not isinstance(entry, dict):
        raise ValueError(f"{where} must be a table")
    kind = entry.get("kind")
    if kind not in ROLE_KINDS:
        raise ValueError(f"{where}.kind must be one of {', '.join(sorted(ROLE_KINDS))}")
    common = {"name", "kind", "share", "key_file", "port"}
    if kind == "companion":
        _table(entry, where, common | {"node_name", "state_file"}, {"bind", "allow"})
    elif kind == "app":
        _table(
            entry,
            where,
            common | {"node_name", "state_file", "token_file", "advert_interval_hours"},
            {"data_channels"},
        )
    elif kind == "bot":  # Nothing connects to it, so it has no port.
        kept = {"node_name", "state_file", "bot_file", "advert_interval_hours"}
        _table(entry, where, (common - {"port"}) | kept)
    else:
        _table(
            entry,
            where,
            common
            | {"host_key_file", "token_file", "command", "config_template", "config_file"}
            | {"send_rule"},
            {"node_name", "advert_interval_hours", "latitude", "longitude", "max_hops"},
        )
    try:
        name = check_role_name(_get(entry, "name", str, where))
    except ValueError as err:
        raise ValueError(f"{where}.name: {err}") from None
    port = 0 if kind == "bot" else _in_range(entry, "port", (1024, 65_535), where)
    node_name = ""
    if "node_name" in entry:
        try:
            node_name = check_node_name(_get(entry, "node_name", str, where))
        except ValueError as err:
            raise ValueError(f"{where}.node_name: {err}") from None
    role = RoleSettings(
        name=name,
        kind=kind,
        share=float(_get(entry, "share", (int, float), where)),
        key_file=_path(_get(entry, "key_file", str, where), base),
        port=port,
        node_name=node_name,
    )
    if kind == "companion":
        bind = _get(entry, "bind", str, where) if "bind" in entry else LOOPBACK
        return replace(
            role,
            bind=bind,
            allow=_allow(entry, bind, where),
            state_file=_path(_get(entry, "state_file", str, where), base),
        )
    if kind == "bot":
        return replace(
            role,
            state_file=_path(_get(entry, "state_file", str, where), base),
            bot_file=_path(_get(entry, "bot_file", str, where), base),
            advert_interval_hours=_advert_interval(entry, where),
        )
    if kind == "app":
        names = _get(entry, "data_channels", list, where) if "data_channels" in entry else []
        if not all(isinstance(channel, str) and channel for channel in names):
            raise ValueError(f"{where}.data_channels must be a list of names")
        return replace(
            role,
            state_file=_path(_get(entry, "state_file", str, where), base),
            token_file=_path(_get(entry, "token_file", str, where), base),
            advert_interval_hours=_advert_interval(entry, where),
            data_channels=tuple(names),
        )
    command = _get(entry, "command", list, where)
    if not command or not all(isinstance(part, str) for part in command):
        raise ValueError(f"{where}.command must be a list of strings")
    rule = _get(entry, "send_rule", str, where)
    if rule not in SEND_RULES:
        raise ValueError(f"{where}.send_rule must be one of {', '.join(sorted(SEND_RULES))}")
    max_hops = DEFAULT_MAX_HOPS if rule == "repeater" else None
    if "max_hops" in entry:
        if rule != "repeater":
            raise ValueError(f"{where}.max_hops is for a repeater")
        max_hops = _in_range(entry, "max_hops", MAX_HOPS, where)
    return replace(
        role,
        max_hops=max_hops,
        location=_location(entry, where),
        advert_interval_hours=_advert_interval(entry, where),
        host_key_file=_path(_get(entry, "host_key_file", str, where), base),
        token_file=_path(_get(entry, "token_file", str, where), base),
        command=tuple(command),
        config_template=_path(_get(entry, "config_template", str, where), base),
        config_file=_path(_get(entry, "config_file", str, where), base),
        send_rule=rule,
    )


def _advert_interval(entry: Mapping[str, Any], where: str) -> int | None:
    if "advert_interval_hours" not in entry:
        return None
    hours: int = _get(entry, "advert_interval_hours", int, where)
    if hours != 0 and not 3 <= hours <= 168:
        raise ValueError(f"{where}.advert_interval_hours must be 0 (off) or 3 to 168")
    return hours


def _location(entry: Mapping[str, Any], where: str) -> tuple[float, float] | None:
    """A guest's latitude and longitude, both or neither, in range."""
    given = [key for key in ("latitude", "longitude") if key in entry]
    if not given:
        return None
    if len(given) == 1:
        raise ValueError(f"{where}: set both latitude and longitude, or neither")
    lat = float(_get(entry, "latitude", (int, float), where))
    lon = float(_get(entry, "longitude", (int, float), where))
    if not -90 <= lat <= 90:
        raise ValueError(f"{where}.latitude must be -90 to 90")
    if not -180 <= lon <= 180:
        raise ValueError(f"{where}.longitude must be -180 to 180")
    return (lat, lon)


def _allow(entry: Mapping[str, Any], bind: str, where: str) -> tuple[str, ...]:
    """AC14: listening beyond the host needs a list of home-network client addresses."""
    raw = _get(entry, "allow", list, where) if "allow" in entry else []
    allow = []
    for value in raw:
        try:
            address = str(ipaddress.ip_address(value))
        except (TypeError, ValueError):
            raise ValueError(f"{where}.allow must list IP addresses") from None
        if not home_network(address):
            raise ValueError(f"{where}.allow: {address} is not on the home network")
        allow.append(address)
    if bind != LOOPBACK and not allow:
        raise ValueError(f"{where}.allow must list the phones' addresses to listen beyond the host")
    return tuple(allow)


def _unique(values: list[str], what: str) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise ValueError(f"duplicate {what}: {value}")
        seen.add(value)


def _modem(data: Any, base: Path) -> ModemSettings:
    if not isinstance(data, dict) or data.get("kind") not in MODEM_KINDS:
        raise ValueError(f"modem.kind must be one of {', '.join(sorted(MODEM_KINDS))}")
    if data["kind"] in ("usb", "meshcore"):
        _table(data, "modem", {"kind", "device"})
        return ModemSettings(kind=data["kind"], device=_get(data, "device", str, "modem"))
    _table(data, "modem", {"kind", "host", "port", "token_file"})
    return ModemSettings(
        kind="tcp",
        host=_get(data, "host", str, "modem"),
        port=_in_range(data, "port", (1, 65_535), "modem"),
        token_file=_path(_get(data, "token_file", str, "modem"), base),
    )


def _admin(data: Any, base: Path, roles: tuple[RoleSettings, ...]) -> AdminSettings:
    if not isinstance(data, dict):
        raise ValueError("admin must be a table")
    _table(data, "admin", {"listen", "port", "admin_file"}, {"https_port"})
    listen = _get(data, "listen", str, "admin")
    try:
        ipaddress.ip_address(listen)
    except ValueError:
        raise ValueError("admin.listen must be an IP address") from None
    port = _in_range(data, "port", (1024, 65535), "admin")
    if port in {role.port for role in roles}:
        raise ValueError("admin.port is already a role's port")
    https_port = (
        _in_range(data, "https_port", (1024, 65535), "admin") if "https_port" in data else 8443
    )
    if https_port == port or https_port in {role.port for role in roles}:
        raise ValueError("admin.https_port must differ from admin.port and every role's port")
    admin_file = _path(_get(data, "admin_file", str, "admin"), base)
    return AdminSettings(listen, port, admin_file, https_port)


def _preset(
    radio: Mapping[str, Any], lora: LoraSettings, frequency_hz: int, power: int
) -> str | None:
    """AC5: a named preset must match the file's settings; any preset caps the power."""
    if "preset" in radio and "region" in radio:
        raise ValueError("radio: set preset or the older region, not both")
    if "region" in radio:
        name = LEGACY_REGIONS.get(_get(radio, "region", str, "radio"))
        if name is None:
            raise ValueError(f"radio.region must be one of {', '.join(sorted(LEGACY_REGIONS))}")
    elif "preset" in radio:
        name = _get(radio, "preset", str, "radio")
        if name != CUSTOM and name not in PRESETS:
            raise ValueError("radio.preset must be custom or one of MeshCore's presets")
    else:
        return None
    if power > MAX_TX_POWER_DBM:
        raise ValueError(f"radio.tx_power_dbm must be at most {MAX_TX_POWER_DBM}")
    settings = (frequency_hz, lora.bandwidth_hz, lora.spreading_factor, lora.coding_rate)
    if name == CUSTOM:
        try:
            check_custom(*settings)
        except ValueError as err:
            raise ValueError(f"radio: {err}") from None
    elif not PRESETS[name].matches(*settings):
        raise ValueError(
            f"radio.frequency_hz: radio settings are not the {PRESETS[name].title} preset"
        )
    return name


def _in_range(data: Mapping[str, Any], key: str, bounds: tuple[int, int], where: str) -> int:
    value: int = _get(data, key, int, where)
    if not bounds[0] <= value <= bounds[1]:
        raise ValueError(f"{where}.{key} must be {bounds[0]} to {bounds[1]}")
    return value


def _path(value: str, base: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base / path
