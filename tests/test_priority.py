"""Item 17 AC2, AC3 and AC8 (docs/requirements/airtime-scheduler.md): the priority queue."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio

LORA = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)
REQ, TXT_MSG, ACK, ADVERT, PATH = 0, 2, 3, 4, 8
# The legal total: 10% of an hour.
TOTAL_S = 360.0


def run(test: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(test())


def packet(kind: int, tag: int = 0) -> bytes:
    """A small flood packet of one MeshCore payload type, told apart by its last byte."""
    return bytes([(kind << 2) | 1, 0]) + bytes(range(1, 20)) + bytes([tag])


def make(radio: FakeRadio, *, max_queue: int = 32) -> RadioSwitch:
    budget = AirtimeBudget(total_fraction=0.10, window_s=3600.0, shares={"room": 0.10})
    switch = RadioSwitch(radio, budget, LORA, max_queue=max_queue)
    switch.attach("room")
    return switch


def fill(switch: RadioSwitch, fraction: float) -> None:
    """Use this part of the hour's total, as if already sent."""
    assert switch.budget.request("room", fraction * TOTAL_S).allowed


async def queue_behind_one(switch: RadioSwitch, packets: list[bytes]) -> list[asyncio.Task[Any]]:
    """Put one packet on the air, then queue the rest while it sends."""
    first = asyncio.create_task(switch.transmit("room", packet(ADVERT, 99)))
    await asyncio.sleep(0.01)
    tasks = [first]
    for data in packets:
        tasks.append(asyncio.create_task(switch.transmit("room", data)))
        await asyncio.sleep(0)
    return tasks


def test_ac2_bulk_then_chat_queued_together_chat_goes_first() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.02)
        switch = make(radio)
        await switch.start()
        bulk, chat = packet(ADVERT, 1), packet(TXT_MSG, 2)
        tasks = await queue_behind_one(switch, [bulk, chat])
        assert all(r.sent for r in await asyncio.gather(*tasks))
        assert radio.sent[1:] == [chat, bulk]
        await switch.stop()

    run(body)


def test_ac2_highest_class_first_and_oldest_first_within_a_class() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.02)
        switch = make(radio)
        await switch.start()
        b1, c1, u1, b2, c2, u2 = (
            packet(ADVERT, 1),
            packet(TXT_MSG, 2),
            packet(ACK, 3),
            packet(ADVERT, 4),
            packet(REQ, 5),
            packet(PATH, 6),
        )
        tasks = await queue_behind_one(switch, [b1, c1, u1, b2, c2, u2])
        assert all(r.sent for r in await asyncio.gather(*tasks))
        assert radio.sent[1:] == [u1, u2, c1, c2, b1, b2]
        assert radio.max_in_flight == 1
        await switch.stop()

    run(body)


def test_ac3_hour_at_75_percent_bulk_is_refused_with_a_wait_and_chat_still_sends() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        await switch.start()
        fill(switch, 0.75)
        bulk = await switch.transmit("room", packet(ADVERT))
        assert bulk.reason == "over_budget"
        assert bulk.wait_s is not None and bulk.wait_s > 0
        assert (await switch.transmit("room", packet(TXT_MSG))).sent
        assert radio.sent == [packet(TXT_MSG)]
        await switch.stop()

    run(body)


def test_ac3_bulk_sends_while_the_hour_is_under_70_percent() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        await switch.start()
        fill(switch, 0.69)
        assert (await switch.transmit("room", packet(ADVERT))).sent
        await switch.stop()

    run(body)


def test_ac3_hour_at_95_percent_an_ack_is_sent_and_chat_waits() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        await switch.start()
        fill(switch, 0.95)
        chat = await switch.transmit("room", packet(TXT_MSG))
        assert chat.reason == "over_budget" and chat.wait_s is not None
        assert (await switch.transmit("room", packet(ACK))).sent
        assert radio.sent == [packet(ACK)]
        await switch.stop()

    run(body)


@pytest.mark.parametrize("kind", [ACK, TXT_MSG, ADVERT])
def test_ac3_ac4_hour_at_100_percent_everything_waits(kind: int) -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        await switch.start()
        fill(switch, 1.0)
        result = await switch.transmit("room", packet(kind))
        assert result.reason == "over_budget"
        assert result.wait_s is not None and result.wait_s > 0
        assert radio.sent == []
        assert switch.budget.used_s() == pytest.approx(TOTAL_S)
        await switch.stop()

    run(body)


def test_ac4_a_role_share_still_applies_under_the_class_ceiling() -> None:
    async def body() -> None:
        radio = FakeRadio()
        budget = AirtimeBudget(
            total_fraction=0.10, window_s=3600.0, shares={"room": 0.05, "companion": 0.05}
        )
        switch = RadioSwitch(radio, budget, LORA)
        switch.attach("room")
        await switch.start()
        assert budget.request("room", 0.05 * 3600.0).allowed  # Room's share is used up.
        assert (await switch.transmit("room", packet(ACK))).reason == "over_budget"
        await switch.stop()

    run(body)


def test_ac8_a_refused_bulk_packet_never_delays_chat_queued_after_it() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.02)
        switch = make(radio)
        await switch.start()
        fill(switch, 0.75)
        bulk, chat, ack = packet(ADVERT, 1), packet(TXT_MSG, 2), packet(ACK, 3)
        results = await asyncio.gather(
            switch.transmit("room", bulk),
            switch.transmit("room", chat),
            switch.transmit("room", ack),
        )
        assert [r.reason for r in results] == ["over_budget", "sent", "sent"]
        assert radio.sent == [ack, chat]
        await switch.stop()

    run(body)


def test_ac8_a_queue_full_of_bulk_makes_room_for_chat() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.02)
        switch = make(radio, max_queue=2)
        await switch.start()
        b1, b2, chat = packet(ADVERT, 1), packet(ADVERT, 2), packet(TXT_MSG, 3)
        tasks = await queue_behind_one(switch, [b1, b2, chat])
        results = await asyncio.gather(*tasks)
        assert [r.reason for r in results] == ["sent", "sent", "queue_full", "sent"]
        assert radio.sent[1:] == [chat, b1]
        await switch.stop()

    run(body)


def test_a_full_queue_still_refuses_a_packet_that_outranks_nothing() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.02)
        switch = make(radio, max_queue=1)
        await switch.start()
        tasks = await queue_behind_one(switch, [packet(TXT_MSG, 1)])
        used = switch.budget.used_s()
        refused = await switch.transmit("room", packet(ADVERT, 2))
        assert refused.reason == "queue_full"
        assert switch.budget.used_s() == used  # Refused before any charge.
        assert all(r.sent for r in await asyncio.gather(*tasks))
        await switch.stop()

    run(body)


def test_stopping_ends_every_queued_class_as_stopped() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.05)
        switch = make(radio)
        await switch.start()
        tasks = await queue_behind_one(switch, [packet(ADVERT, 1), packet(ACK, 2)])
        await switch.stop()
        results = await asyncio.gather(*tasks)
        assert [r.reason for r in results] == ["sent", "stopped", "stopped"]
        assert len(radio.sent) == 1

    run(body)
