"""Unmodified openHop nodes run on virtual radios: one hears what the other sends, once."""

from __future__ import annotations

import asyncio
from typing import Any

from openhop_core.node.node import MeshNode
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet_builder import PacketBuilder

from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio

LORA = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)


def test_two_openhop_nodes_share_one_radio() -> None:
    async def body() -> None:
        radio = FakeRadio()
        budget = AirtimeBudget(
            total_fraction=0.10, window_s=3600.0, shares={"companion": 0.04, "room": 0.04}
        )
        switch = RadioSwitch(radio, budget, LORA)
        identity_a, identity_b = LocalIdentity(), LocalIdentity()
        node_a = MeshNode(switch.attach("companion"), identity_a)
        node_b = MeshNode(switch.attach("room"), identity_b)
        heard_a: list[tuple[bytes, Any, Any]] = []
        heard_b: list[tuple[bytes, Any, Any]] = []
        node_a.dispatcher.add_raw_rx_subscriber(lambda d, r, s: heard_a.append((d, r, s)))
        node_b.dispatcher.add_raw_rx_subscriber(lambda d, r, s: heard_b.append((d, r, s)))
        await switch.start()
        tasks = [asyncio.create_task(node_a.start()), asyncio.create_task(node_b.start())]
        await asyncio.sleep(0.05)

        advert = PacketBuilder.create_self_advert(identity_a, "a")
        assert await node_a.send_packet(advert, wait_for_ack=False)
        await asyncio.sleep(0.05)
        assert len(radio.sent) == 1
        assert [d for d, _, _ in heard_b] == radio.sent
        assert heard_a == []

        radio.hear(b"\x11" + bytes(20), rssi=-99, snr=-2.5)
        await asyncio.sleep(0.05)
        assert heard_a[-1] == (b"\x11" + bytes(20), -99, -2.5)
        assert heard_b[-1] == (b"\x11" + bytes(20), -99, -2.5)

        await node_a.stop()
        await node_b.stop()
        await asyncio.gather(*tasks)
        await switch.stop()

    asyncio.run(body())
