"""Radio presets (AC5): MeshCore's community list, bundled, and the limits on custom settings.

`presets.json` is a copy of the list the MeshCore app reads (its source and date are in the
file), so the admin screen loads nothing from the internet; refresh it with
`scripts/refresh_presets.py`. Entries the Heltec V4 cannot use (outside 863 to 928 MHz) or that
are malformed are left out. MeshCore says the presets are suggestions and any setting is allowed
where local law permits. banshee-v allows the SX1262 chip's full range, up to 22, as the MeshCore
app does (owner, 10 Dec 2026); keeping within the local limit is the operator's to set.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from importlib import resources
from typing import Any

from banshee_v.airtime import BANDWIDTHS_HZ

MAX_TX_POWER_DBM = 22
BAND_HZ = (863_000_000, 928_000_000)  # The Heltec V4's band.
SPREADING_FACTORS = range(7, 13)  # Airtime is counted by a formula for these.
CODING_RATES = range(5, 9)
# AC17: bytes per hop in a path; MeshCore's path hash mode is this less one.
PATH_HASH_SIZES = range(1, 4)
CUSTOM = "custom"
# The old single region (before the preset list) is read as the preset it allowed.
LEGACY_REGIONS = {"eu-uk-868": "eu-uk-narrow"}


@dataclass(frozen=True)
class Preset:
    key: str
    title: str
    frequency_hz: int
    bandwidth_hz: float
    spreading_factor: int
    coding_rate: int
    path_hash_size: int | None = None  # None: the preset leaves each companion's size alone.

    @property
    def label(self) -> str:
        return f"{self.title} · {self.frequency_hz / 1e6:.3f} MHz"

    def matches(self, frequency_hz: int, bandwidth_hz: float, sf: int, cr: int) -> bool:
        return (self.frequency_hz, self.bandwidth_hz, self.spreading_factor, self.coding_rate) == (
            frequency_hz,
            bandwidth_hz,
            sf,
            cr,
        )


def check_custom(frequency_hz: int, bandwidth_hz: float, sf: int, cr: int) -> None:
    """ValueError unless the settings are LoRa settings a Heltec V4 can send on."""
    if not math.isfinite(bandwidth_hz) or bandwidth_hz not in BANDWIDTHS_HZ:
        raise ValueError("bandwidth must be one of the LoRa bandwidths")
    low, high = frequency_hz - bandwidth_hz / 2, frequency_hz + bandwidth_hz / 2
    if low < BAND_HZ[0] or high > BAND_HZ[1]:
        raise ValueError("frequency must keep the channel within 863 to 928 MHz")
    if sf not in SPREADING_FACTORS:
        raise ValueError("spreading factor must be 7 to 12")
    if cr not in CODING_RATES:
        raise ValueError("coding rate must be 5 to 8")


def _key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def _preset(entry: Any) -> Preset | None:
    """One entry of MeshCore's list, or None if it is malformed or not for this radio."""
    try:
        title = str(entry["title"]).strip()
        preset = Preset(
            key=_key(title),
            title=title,
            frequency_hz=round(float(entry["frequency"]) * 1_000_000),
            bandwidth_hz=float(entry["bandwidth"]) * 1000,
            spreading_factor=int(entry["spreading_factor"]),
            coding_rate=int(entry["coding_rate"]),
            path_hash_size=_path_hash_size(entry.get("network_settings")),
        )
        check_custom(
            preset.frequency_hz, preset.bandwidth_hz, preset.spreading_factor, preset.coding_rate
        )
    except (KeyError, TypeError, ValueError):
        return None
    return preset if preset.key and preset.key != CUSTOM else None


def _path_hash_size(network: Any) -> int | None:
    """AC17: 1 to 3 bytes per hop, or None if the preset sets none; ValueError otherwise."""
    if network is None:
        return None
    if not isinstance(network, dict):
        raise ValueError("network settings must be a table")
    value = network.get("path_hash_size")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value not in PATH_HASH_SIZES:
        raise ValueError("path hash size must be 1 to 3")
    return value


def load(text: str) -> dict[str, Preset]:
    """The usable presets in MeshCore's order; a repeated name keeps the first."""
    presets: dict[str, Preset] = {}
    for entry in json.loads(text).get("entries", []):
        preset = _preset(entry)
        if preset is not None:
            presets.setdefault(preset.key, preset)
    return presets


PRESETS = load(resources.files("banshee_v").joinpath("presets.json").read_text("utf-8"))


def matching(frequency_hz: int, bandwidth_hz: float, sf: int, cr: int) -> Preset | None:
    """The first preset with exactly these settings, if any."""
    return next(
        (p for p in PRESETS.values() if p.matches(frequency_hz, bandwidth_hz, sf, cr)), None
    )
