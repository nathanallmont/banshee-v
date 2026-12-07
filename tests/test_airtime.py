"""AC6: time on air by the Semtech formula."""

import math

import pytest

from banshee_v.airtime import LoraSettings, time_on_air_s


def test_sf7_125k_10_bytes_matches_the_semtech_formula() -> None:
    lora = LoraSettings(spreading_factor=7, bandwidth_hz=125_000, coding_rate=5, preamble_symbols=8)
    assert time_on_air_s(lora, 10) == pytest.approx(0.041216, abs=1e-9)


def test_uk_narrow_preset_sf8_62k5_cr8_50_bytes() -> None:
    lora = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)
    assert time_on_air_s(lora, 50) == pytest.approx(0.541696, abs=1e-9)


def test_low_data_rate_optimisation_turns_on_above_16_ms_symbols() -> None:
    lora = LoraSettings(
        spreading_factor=12, bandwidth_hz=125_000, coding_rate=5, preamble_symbols=8
    )
    assert time_on_air_s(lora, 10) == pytest.approx(0.991232, abs=1e-9)


def test_longer_payload_never_takes_less_time() -> None:
    lora = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)
    times = [time_on_air_s(lora, n) for n in range(1, 256)]
    assert times == sorted(times)


@pytest.mark.parametrize("length", [0, -1, 256])
def test_payload_out_of_range_is_refused(length: int) -> None:
    lora = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)
    with pytest.raises(ValueError):
        time_on_air_s(lora, length)


@pytest.mark.parametrize(
    ("sf", "bw", "cr", "pre"),
    [
        (6, 125_000, 5, 8),
        (13, 125_000, 5, 8),
        (8, 100_000, 5, 8),
        (8, 125_000, 4, 8),
        (8, 125_000, 9, 8),
        (8, 125_000, 5, 5),
        (8, math.nan, 5, 8),
    ],
)
def test_lora_settings_out_of_range_are_refused(sf: int, bw: float, cr: int, pre: int) -> None:
    with pytest.raises(ValueError):
        LoraSettings(spreading_factor=sf, bandwidth_hz=bw, coding_rate=cr, preamble_symbols=pre)
