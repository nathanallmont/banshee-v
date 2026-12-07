"""One TOML settings file per deployment, checked strictly: anything unexpected stops the start."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping, Set
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget

ROLE_KINDS = frozenset({"companion"})
LOOPBACK = "127.0.0.1"


@dataclass(frozen=True)
class RoleSettings:
    name: str
    kind: str
    share: float
    key_file: Path
    node_name: str
    port: int
    bind: str = LOOPBACK


@dataclass(frozen=True)
class Settings:
    lora: LoraSettings
    total_fraction: float
    window_s: float
    stale_after_s: float
    roles: tuple[RoleSettings, ...]

    @property
    def shares(self) -> dict[str, float]:
        return {role.name: role.share for role in self.roles}


def _table(
    data: Mapping[str, Any], where: str, required: set[str], optional: Set[str] = frozenset()
) -> None:
    unknown = set(data) - required - optional
    if unknown:
        raise ValueError(f"{where}: unknown setting(s) {', '.join(sorted(unknown))}")
    missing = required - set(data)
    if missing:
        raise ValueError(f"{where}: missing setting(s) {', '.join(sorted(missing))}")


def _get(data: Mapping[str, Any], key: str, kind: type | tuple[type, ...], where: str) -> Any:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, kind):
        raise ValueError(f"{where}.{key} has the wrong type")
    return value


def load_settings(path: Path) -> Settings:
    """Load and check the settings file; relative key paths are taken from the file's folder."""
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    _table(data, "settings", {"radio", "airtime", "health", "roles"})
    radio, airtime, health = data["radio"], data["airtime"], data["health"]
    _table(radio, "radio", {"spreading_factor", "bandwidth_hz", "coding_rate", "preamble_symbols"})
    _table(airtime, "airtime", {"total_fraction", "window_s"})
    _table(health, "health", {"stale_after_s"})
    lora = LoraSettings(
        spreading_factor=_get(radio, "spreading_factor", int, "radio"),
        bandwidth_hz=_get(radio, "bandwidth_hz", (int, float), "radio"),
        coding_rate=_get(radio, "coding_rate", int, "radio"),
        preamble_symbols=_get(radio, "preamble_symbols", int, "radio"),
    )
    stale_after_s = float(_get(health, "stale_after_s", (int, float), "health"))
    if stale_after_s <= 0:
        raise ValueError("health.stale_after_s must be above 0")
    raw_roles = data["roles"]
    if not isinstance(raw_roles, list) or not raw_roles:
        raise ValueError("settings: at least one [[roles]] entry is needed")
    roles = tuple(_role(entry, i, path.parent) for i, entry in enumerate(raw_roles))
    _unique([r.name for r in roles], "role name")
    _unique([str(r.port) for r in roles], "port")
    settings = Settings(
        lora=lora,
        total_fraction=float(_get(airtime, "total_fraction", (int, float), "airtime")),
        window_s=float(_get(airtime, "window_s", (int, float), "airtime")),
        stale_after_s=stale_after_s,
        roles=roles,
    )
    # The budget's own checks cover fractions, the window and shares over the total.
    try:
        AirtimeBudget(
            total_fraction=settings.total_fraction,
            window_s=settings.window_s,
            shares=settings.shares,
        )
    except ValueError as err:
        raise ValueError(f"airtime share: {err}") from None
    return settings


def _role(entry: Any, index: int, base: Path) -> RoleSettings:
    where = f"roles[{index}]"
    if not isinstance(entry, dict):
        raise ValueError(f"{where} must be a table")
    _table(entry, where, {"name", "kind", "share", "key_file", "node_name", "port"}, {"bind"})
    kind = _get(entry, "kind", str, where)
    if kind not in ROLE_KINDS:
        raise ValueError(f"{where}.kind must be one of {', '.join(sorted(ROLE_KINDS))}")
    port = _get(entry, "port", int, where)
    if not 1024 <= port <= 65_535:
        raise ValueError(f"{where}.port must be 1024 to 65535")
    key_file = Path(_get(entry, "key_file", str, where))
    return RoleSettings(
        name=_get(entry, "name", str, where),
        kind=kind,
        share=float(_get(entry, "share", (int, float), where)),
        key_file=key_file if key_file.is_absolute() else base / key_file,
        node_name=_get(entry, "node_name", str, where),
        port=port,
        bind=_get(entry, "bind", str, where) if "bind" in entry else LOOPBACK,
    )


def _unique(values: list[str], what: str) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise ValueError(f"duplicate {what}: {value}")
        seen.add(value)
