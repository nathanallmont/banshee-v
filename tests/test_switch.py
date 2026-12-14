"""AC1 to AC4: one owner of the radio, fan-out, loopback and one transmit queue."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio

LORA = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)


def run(test: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(test())


def make(radio: FakeRadio, *, share: float = 0.04, max_queue: int = 32) -> RadioSwitch:
    # Shares fill the total: nothing is left to borrow, so a role's share is its limit.
    budget = AirtimeBudget(
        total_fraction=2 * share, window_s=3600.0, shares={"companion": share, "room": share}
    )
    return RadioSwitch(radio, budget, LORA, max_queue=max_queue)


class Inbox:
    def __init__(self) -> None:
        self.got: list[tuple[bytes, Any, Any]] = []

    def __call__(self, data: bytes, rssi: Any = None, snr: Any = None) -> None:
        self.got.append((data, rssi, snr))


def test_the_switch_owns_the_radio_and_every_role_gets_each_packet_once() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        a, b = Inbox(), Inbox()
        switch.attach("companion").set_rx_callback(a)
        switch.attach("room").set_rx_callback(b)
        await switch.start()
        assert radio.rx_callback is not None
        radio.hear(b"\x11packet", rssi=-101, snr=-3.25)
        assert a.got == [(b"\x11packet", -101, -3.25)]
        assert b.got == [(b"\x11packet", -101, -3.25)]
        await switch.stop()
        assert radio.rx_callback is None

    run(body)


def test_virtual_radio_reports_the_last_packet_it_was_given() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        vr = switch.attach("room")
        vr.set_rx_callback(Inbox())
        await switch.start()
        radio.hear(b"\x01", rssi=-80, snr=4.0)
        assert vr.get_last_rssi() == -80
        assert vr.get_last_snr() == 4.0
        await switch.stop()

    run(body)


@pytest.mark.parametrize("frame", [b"", bytes(256)])
def test_bad_frames_from_the_radio_are_dropped(frame: bytes) -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        inbox = Inbox()
        switch.attach("room").set_rx_callback(inbox)
        await switch.start()
        radio.hear(frame)
        assert inbox.got == []
        await switch.stop()

    run(body)


def test_missing_or_nan_signal_is_passed_as_none() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        inbox = Inbox()
        vr = switch.attach("room")
        vr.set_rx_callback(inbox)
        await switch.start()
        radio.hear(b"\x01", rssi=None, snr=math.nan)
        assert inbox.got == [(b"\x01", None, None)]
        assert vr.get_last_rssi() == 0
        assert vr.get_last_snr() == 0.0
        await switch.stop()

    run(body)


def test_one_role_failing_does_not_stop_the_others(caplog: pytest.LogCaptureFixture) -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)

        def broken(data: bytes, rssi: Any = None, snr: Any = None) -> None:
            raise RuntimeError("role bug")

        inbox = Inbox()
        switch.attach("companion").set_rx_callback(broken)
        switch.attach("room").set_rx_callback(inbox)
        await switch.start()
        with caplog.at_level(logging.ERROR):
            radio.hear(b"\x01")
        assert len(inbox.got) == 1
        assert "companion" in caplog.text
        await switch.stop()

    run(body)


def test_a_sent_packet_goes_out_once_and_loops_back_to_the_other_roles_only() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        companion, room = Inbox(), Inbox()
        vc = switch.attach("companion")
        vc.set_rx_callback(companion)
        switch.attach("room").set_rx_callback(room)
        await switch.start()
        meta = await vc.send(b"\x22hello")
        assert meta is not None
        assert radio.sent == [b"\x22hello"]
        assert room.got == [(b"\x22hello", 0, 0.0)]
        assert companion.got == []
        await switch.stop()

    run(body)


def test_transmit_reports_sent_and_charges_the_budget() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        switch.attach("room")
        await switch.start()
        result = await switch.transmit("room", b"\x01" * 50)
        assert result.reason == "sent"
        assert switch.budget.used_s("room") == pytest.approx(0.541696)
        await switch.stop()

    run(body)


@pytest.mark.parametrize("packet", [b"", bytes(256)])
def test_bad_packets_from_a_role_are_refused_without_using_budget(packet: bytes) -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        vr = switch.attach("room")
        await switch.start()
        assert await vr.send(packet) is None
        result = await switch.transmit("room", packet)
        assert result.reason == "invalid"
        assert radio.sent == []
        assert switch.budget.used_s() == 0
        await switch.stop()

    run(body)


def test_over_budget_is_refused_with_the_wait_and_never_sent() -> None:
    async def body() -> None:
        radio = FakeRadio()
        # 0.0002 of an hour is 0.72 s: one 50-byte packet (0.54 s) fits, two do not.
        switch = make(radio, share=0.0002)
        switch.attach("room")
        await switch.start()
        assert (await switch.transmit("room", b"\x01" * 50)).reason == "sent"
        result = await switch.transmit("room", b"\x01" * 50)
        assert result.reason == "over_budget"
        assert result.wait_s is not None and result.wait_s > 0
        assert len(radio.sent) == 1
        await switch.stop()

    run(body)


def test_a_failed_or_crashed_send_does_not_loop_back_or_block_the_next() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        room = Inbox()
        switch.attach("companion")
        switch.attach("room").set_rx_callback(room)
        await switch.start()
        radio.fail_next = True
        assert (await switch.transmit("companion", b"\x01")).reason == "failed"
        radio.raise_next = True
        assert (await switch.transmit("companion", b"\x02")).reason == "failed"
        assert (await switch.transmit("companion", b"\x03")).reason == "sent"
        assert room.got == [(b"\x03", 0, 0.0)]
        await switch.stop()

    run(body)


def test_sends_from_two_roles_go_one_at_a_time_in_order() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.01)
        switch = make(radio)
        switch.attach("companion")
        switch.attach("room")
        await switch.start()
        results = await asyncio.gather(
            switch.transmit("companion", b"\x01"),
            switch.transmit("room", b"\x02"),
            switch.transmit("companion", b"\x03"),
        )
        assert [r.reason for r in results] == ["sent", "sent", "sent"]
        assert radio.sent == [b"\x01", b"\x02", b"\x03"]
        assert radio.max_in_flight == 1
        await switch.stop()

    run(body)


def test_a_full_queue_refuses() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.05)
        switch = make(radio, max_queue=1)
        switch.attach("room")
        await switch.start()
        first = asyncio.create_task(switch.transmit("room", b"\x01"))
        await asyncio.sleep(0.01)  # The worker takes the first; the queue is empty again.
        second = asyncio.create_task(switch.transmit("room", b"\x02"))
        await asyncio.sleep(0)
        third = await switch.transmit("room", b"\x03")
        assert third.reason == "queue_full"
        assert (await first).reason == "sent"
        assert (await second).reason == "sent"
        await switch.stop()

    run(body)


def test_stopping_ends_queued_packets_as_stopped() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.05)
        switch = make(radio)
        switch.attach("room")
        await switch.start()
        first = asyncio.create_task(switch.transmit("room", b"\x01"))
        await asyncio.sleep(0.01)
        queued = asyncio.create_task(switch.transmit("room", b"\x02"))
        await asyncio.sleep(0)
        await switch.stop()
        assert (await queued).reason == "stopped"
        await first
        assert b"\x02" not in radio.sent
        assert (await switch.transmit("room", b"\x03")).reason == "stopped"

    run(body)


def test_attach_rules() -> None:
    radio = FakeRadio()
    switch = make(radio)
    switch.attach("room")
    with pytest.raises(ValueError):
        switch.attach("room")
    with pytest.raises(ValueError):
        switch.attach("repeater")


def test_a_detached_role_gets_nothing_and_cannot_send() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        inbox = Inbox()
        vr = switch.attach("room")
        vr.set_rx_callback(inbox)
        await switch.start()
        switch.detach("room")
        radio.hear(b"\x01")
        assert inbox.got == []
        assert await vr.send(b"\x01") is None
        assert (await switch.transmit("room", b"\x01")).reason == "not_attached"
        await switch.stop()

    run(body)
