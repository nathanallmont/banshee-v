"""Adverts sent on request from the admin screen (AC13): zero-hop or flood, through the budget."""

from __future__ import annotations

import math
from typing import Protocol

from banshee_v.marker import MARK
from banshee_v.switch import TxResult, VirtualRadio

# MeshCore's node name field is 32 bytes with a terminating zero.
NAME_MAX_BYTES = 31


class Adverts(Protocol):
    """A role that can advert its own identity now."""

    @property
    def adverts(self) -> bool: ...

    async def advert(self, flood: bool) -> TxResult | None: ...


def check_node_name(name: str) -> str:
    """A node name MeshCore accepts: 1 to 31 UTF-8 bytes, no control characters."""
    if not name or name != name.strip():
        raise ValueError("node name must not be empty or start or end with a space")
    if len(name.encode("utf-8")) > NAME_MAX_BYTES:
        raise ValueError(f"node name must be at most {NAME_MAX_BYTES} bytes")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ValueError("node name must not hold control characters")
    return name


def wait_text(seconds: float) -> str:
    """How long until it may be asked again, in words for the screen."""
    whole = math.ceil(seconds)
    return f"{whole} s" if whole < 60 else f"{math.ceil(whole / 60)} min"


def refusal(result: TxResult | None) -> str:
    """Why a send did not go, in words for the screen."""
    if result is None:
        return "the role is not on the air"
    if result.reason == "over_budget":
        wait = f"; try again in {math.ceil(result.wait_s)} s" if result.wait_s else ""
        return f"its airtime share is used up{wait}"
    if result.reason == "never_fits":
        return "its airtime share is too small for this packet"
    return {
        "queue_full": "the radio is busy; try again",
        "failed": "the modem did not send it",
        "stopped": "the radio is stopped",
        "not_attached": "the role is not on the air",
        "invalid": "the packet was refused",
        "channel_busy": "the channel stayed busy; try again",
    }.get(result.reason, result.reason)


async def send_built_advert(
    radio: VirtualRadio | None,
    seed: bytes,
    name: str,
    flags: int,
    flood: bool,
    location: tuple[float, float] | None = None,
) -> TxResult | None:
    """Sign and send an advert for an identity banshee-v holds, as its role."""
    from openhop_core.protocol.constants import ADVERT_FLAG_HAS_NAME
    from openhop_core.protocol.identity import LocalIdentity
    from openhop_core.protocol.packet_builder import PacketBuilder

    if radio is None:
        return None
    packet = PacketBuilder.create_advert(
        local_identity=LocalIdentity(seed),
        name=name,
        lat=location[0] if location else 0.0,
        lon=location[1] if location else 0.0,
        feature2=MARK,  # Item 12: the banshee-v marker, signed with the rest.
        flags=flags | ADVERT_FLAG_HAS_NAME,
        route_type="flood" if flood else "direct",
    )
    await radio.send(packet.write_to())
    return radio.last_result
