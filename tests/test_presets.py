"""AC5: MeshCore's preset list, bundled, and the limits on custom settings."""

from __future__ import annotations

import json
import math

import pytest

from banshee_v.presets import BAND_HZ, PRESETS, check_custom, load, matching


def test_the_bundled_list_has_meshcores_presets_for_this_radio() -> None:
    uk = PRESETS["eu-uk-narrow"]
    assert (uk.title, uk.frequency_hz, uk.bandwidth_hz) == ("EU/UK (Narrow)", 869_618_000, 62_500)
    assert (uk.spreading_factor, uk.coding_rate) == (8, 8)
    assert {"usa", "canada", "australia", "new-zealand-narrow", "brazil"} <= set(PRESETS)
    assert all(BAND_HZ[0] <= p.frequency_hz <= BAND_HZ[1] for p in PRESETS.values())
    assert len(PRESETS) >= 20


def test_settings_find_the_first_matching_preset_or_none() -> None:
    assert matching(869_618_000, 62_500, 8, 8) == PRESETS["eu-uk-narrow"]
    assert matching(869_618_000, 62_500, 8, 7) is None


@pytest.mark.parametrize(
    "entry",
    [
        {},
        {"title": "No frequency", "bandwidth": "62.5", "spreading_factor": "7", "coding_rate": "5"},
        {
            "title": "433",
            "frequency": "433.65",
            "bandwidth": "62.5",
            "spreading_factor": "8",
            "coding_rate": "8",
        },
        {
            "title": "NaN",
            "frequency": "nan",
            "bandwidth": "62.5",
            "spreading_factor": "8",
            "coding_rate": "8",
        },
        {
            "title": "Words",
            "frequency": "x",
            "bandwidth": "62.5",
            "spreading_factor": "8",
            "coding_rate": "8",
        },
        {
            "title": "Odd bandwidth",
            "frequency": "869.6",
            "bandwidth": "100",
            "spreading_factor": "8",
            "coding_rate": "8",
        },
        {
            "title": "",
            "frequency": "869.6",
            "bandwidth": "62.5",
            "spreading_factor": "8",
            "coding_rate": "8",
        },
        {
            "title": "Custom",
            "frequency": "869.6",
            "bandwidth": "62.5",
            "spreading_factor": "8",
            "coding_rate": "8",
        },
        None,
        "text",
    ],
)
def test_a_malformed_or_unusable_entry_is_left_out(entry: object) -> None:
    good = {
        "title": "Good",
        "frequency": "869.618",
        "bandwidth": "62.5",
        "spreading_factor": "8",
        "coding_rate": "8",
    }
    assert list(load(json.dumps({"entries": [entry, good, {**good, "frequency": "915"}]}))) == [
        "good"
    ]


def test_an_empty_or_missing_list_gives_no_presets() -> None:
    assert load("{}") == {}
    assert load('{"entries": []}') == {}


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ((862_990_000, 62_500, 8, 8), "863 to 928"),
        ((927_990_000, 62_500, 8, 8), "863 to 928"),
        ((869_618_000, 100_000, 8, 8), "bandwidth"),
        ((869_618_000, math.nan, 8, 8), "bandwidth"),
        ((869_618_000, 62_500, 4, 8), "spreading factor"),
        ((869_618_000, 62_500, 13, 8), "spreading factor"),
        ((869_618_000, 62_500, 8, 9), "coding rate"),
    ],
)
def test_custom_settings_outside_the_radio_are_refused(
    settings: tuple[int, float, int, int], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        check_custom(*settings)
    check_custom(915_125_000, 125_000, 9, 6)
