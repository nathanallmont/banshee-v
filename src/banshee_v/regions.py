"""Radio regions (AC5): the presets a region allows and its power limit.

Only presets verified against a primary source are listed. EU/UK 868: MeshCore's build default
(LORA_FREQ 869.618 in MeshCore's FAQ), the setting banshee-v runs on; the power limit is the
chip setting 10 on a Heltec V4, the owner's UK limit.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    label: str
    frequency_hz: int
    bandwidth_hz: int
    spreading_factor: int
    coding_rate: int


@dataclass(frozen=True)
class Region:
    label: str
    max_tx_power_dbm: int
    presets: dict[str, Preset]


REGIONS: dict[str, Region] = {
    "eu-uk-868": Region(
        label="EU/UK 868 MHz",
        max_tx_power_dbm=10,
        presets={"narrow": Preset("Narrow, 869.618 MHz", 869_618_000, 62_500, 8, 8)},
    ),
}


def preset_of(region: Region, frequency_hz: int, bandwidth_hz: float, sf: int, cr: int) -> str:
    """The name of the region's preset these radio settings match; ValueError if none."""
    for name, preset in region.presets.items():
        if (
            preset.frequency_hz,
            preset.bandwidth_hz,
            preset.spreading_factor,
            preset.coding_rate,
        ) == (
            frequency_hz,
            bandwidth_hz,
            sf,
            cr,
        ):
            return name
    raise ValueError(f"radio settings are not one of the {region.label} presets")
