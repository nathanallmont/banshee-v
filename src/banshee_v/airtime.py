"""Time on air for one LoRa packet, by the Semtech SX127x/SX126x formula (SF7 to SF12)."""

from __future__ import annotations

import math
from dataclasses import dataclass

# SX126x bandwidths with an exact value in Hz (the 10.4, 20.8 and 41.7 kHz ones are left out).
BANDWIDTHS_HZ = frozenset({7_812.5, 15_625, 31_250, 62_500, 125_000, 250_000, 500_000})
MAX_PAYLOAD_BYTES = 255
# Low data rate optimisation is required when one symbol lasts longer than this.
LDRO_SYMBOL_S = 0.016


@dataclass(frozen=True)
class LoraSettings:
    """Radio settings that decide how long a packet is on the air."""

    spreading_factor: int
    bandwidth_hz: float
    coding_rate: int  # Denominator of 4/x: 5 to 8.
    preamble_symbols: int
    explicit_header: bool = True
    crc: bool = True
    # What the radio really sends, where its software decides that itself (meshcore-modem.md).
    sent_preamble: int | None = None

    def __post_init__(self) -> None:
        if not 7 <= self.spreading_factor <= 12:
            raise ValueError("spreading factor must be 7 to 12")
        if not math.isfinite(self.bandwidth_hz) or self.bandwidth_hz not in BANDWIDTHS_HZ:
            raise ValueError("bandwidth must be one the SX126x supports")
        if not 5 <= self.coding_rate <= 8:
            raise ValueError("coding rate must be 5 to 8 (4/5 to 4/8)")
        if not 6 <= self.preamble_symbols <= 65_535:
            raise ValueError("preamble must be 6 to 65535 symbols")

    @property
    def symbol_s(self) -> float:
        """Length of one symbol in seconds."""
        return float(2**self.spreading_factor) / self.bandwidth_hz


def meshcore_preamble(spreading_factor: int) -> int:
    """The preamble MeshCore's own modem software sends, whatever it is asked (1.19.0)."""
    return 32 if spreading_factor <= 8 else 16


def time_on_air_s(lora: LoraSettings, payload_bytes: int) -> float:
    """Seconds one packet of this many payload bytes spends on the air."""
    if not 1 <= payload_bytes <= MAX_PAYLOAD_BYTES:
        raise ValueError(f"payload must be 1 to {MAX_PAYLOAD_BYTES} bytes")
    sf = lora.spreading_factor
    low_rate = 1 if lora.symbol_s > LDRO_SYMBOL_S else 0
    implicit = 0 if lora.explicit_header else 1
    crc = 1 if lora.crc else 0
    numerator = 8 * payload_bytes - 4 * sf + 28 + 16 * crc - 20 * implicit
    denominator = 4 * (sf - 2 * low_rate)
    payload_symbols = 8 + max(math.ceil(numerator / denominator) * lora.coding_rate, 0)
    preamble = lora.preamble_symbols if lora.sent_preamble is None else lora.sent_preamble
    preamble_s = (preamble + 4.25) * lora.symbol_s
    return preamble_s + payload_symbols * lora.symbol_s
