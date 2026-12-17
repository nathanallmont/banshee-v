"""Item 17 AC5 (docs/requirements/airtime-scheduler.md): the repeater gives each source node at
most a set part of its share (25% by default), so one busy node cannot use it all."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget
from banshee_v.send_rules import source_node
from banshee_v.settings import load_settings
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_repeater_role import add_repeater, setup

LORA = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)
REQ, RESPONSE, TXT_MSG, ACK, ADVERT, GRP_TXT, ANON_REQ, PATH, TRACE = 0, 1, 2, 3, 4, 5, 7, 8, 9


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def packet(kind: int, payload: bytes, path: bytes = b"") -> bytes:
    """A flood packet: header, path length, path, payload."""
    return bytes([(kind << 2) | 1, len(path)]) + path + payload


def from_node(src: int, tag: int = 0) -> bytes:
    """A text message from one node: destination hash, source hash, MAC, ciphertext."""
    return packet(TXT_MSG, bytes([0x99, src, 0xAA, 0xBB]) + bytes(16) + bytes([tag]))


@pytest.mark.parametrize("kind", [REQ, RESPONSE, TXT_MSG, PATH])
def test_the_source_of_a_message_request_or_path_is_its_source_hash(kind: int) -> None:
    assert source_node(packet(kind, bytes([0x99, 0x42]) + bytes(18))) == 0x42


def test_the_source_of_an_anonymous_request_is_its_sender_key() -> None:
    assert source_node(packet(ANON_REQ, bytes([0x99, 0x37]) + bytes(40))) == 0x37


def test_the_source_of_an_advert_is_its_public_key() -> None:
    assert source_node(packet(ADVERT, bytes([0x5A]) + bytes(100))) == 0x5A


def test_the_source_ignores_the_path() -> None:
    relayed = packet(TXT_MSG, bytes([0x99, 0x42]) + bytes(18), path=b"\x11\x22")
    assert source_node(relayed) == 0x42


@pytest.mark.parametrize("kind", [ACK, GRP_TXT, TRACE])
def test_packets_that_do_not_name_their_source_have_none(kind: int) -> None:
    assert source_node(packet(kind, bytes(20))) is None


@pytest.mark.parametrize("data", [b"", b"\x09", packet(TXT_MSG, b"\x99")])
def test_unreadable_or_short_packets_have_no_source(data: bytes) -> None:
    assert source_node(data) is None


def capped(clock: FakeClock, *, total: float = 0.10) -> AirtimeBudget:
    # 100 s window: the repeater's share is 8 s, so each node may use 2 s of it.
    return AirtimeBudget(
        total_fraction=total,
        window_s=100.0,
        shares={"repeater": 0.08},
        source_parts={"repeater": 0.25},
        clock=clock,
    )


def test_a_node_stops_at_its_part_of_the_share_and_others_still_go() -> None:
    clock = FakeClock()
    budget = capped(clock)
    assert budget.request("repeater", 1.5, source=0x11).allowed
    assert budget.request("repeater", 0.5, source=0x11).allowed
    refused = budget.request("repeater", 0.5, source=0x11)
    assert not refused.allowed
    assert refused.reason == "over_source_part"
    assert refused.wait_s == pytest.approx(100.0)
    assert budget.request("repeater", 2.0, source=0x22).allowed
    assert budget.source_used_s("repeater", 0x11) == pytest.approx(2.0)


def test_a_node_gets_its_part_back_as_the_window_passes() -> None:
    clock = FakeClock()
    budget = capped(clock)
    assert budget.request("repeater", 2.0, source=0x11).allowed
    clock.now += 100.0
    assert budget.request("repeater", 2.0, source=0x11).allowed


def test_borrowing_does_not_lift_a_nodes_part() -> None:
    clock = FakeClock()
    budget = capped(clock, total=0.20)  # 12 s unshared to borrow.
    for src in (0x11, 0x22, 0x33, 0x44):
        assert budget.request("repeater", 2.0, source=src).allowed
    assert budget.request("repeater", 2.0, source=0x55).borrowed
    assert budget.request("repeater", 0.5, source=0x11).reason == "over_source_part"


def test_a_packet_naming_no_source_is_held_only_to_the_share() -> None:
    clock = FakeClock()
    budget = capped(clock, total=0.08)
    assert budget.request("repeater", 8.0).allowed


def test_a_role_with_no_part_is_not_capped_by_source() -> None:
    clock = FakeClock()
    budget = AirtimeBudget(total_fraction=0.08, window_s=100.0, shares={"room": 0.08}, clock=clock)
    assert budget.request("room", 8.0, source=0x11).allowed


def test_a_packet_bigger_than_a_nodes_part_never_fits() -> None:
    budget = capped(FakeClock())
    assert budget.request("repeater", 2.5, source=0x11).reason == "never_fits"


def test_parts_change_with_the_shares() -> None:
    budget = capped(FakeClock())
    budget.set_shares({"repeater": 0.08}, source_parts={})
    assert budget.request("repeater", 4.0, source=0x11).allowed


@pytest.mark.parametrize("part", [0.0, 1.5])
def test_a_bad_part_is_refused(part: float) -> None:
    with pytest.raises(ValueError):
        AirtimeBudget(
            total_fraction=0.08,
            window_s=100.0,
            shares={"repeater": 0.08},
            source_parts={"repeater": part},
        )


def test_a_part_for_a_role_with_no_share_is_refused() -> None:
    with pytest.raises(ValueError):
        AirtimeBudget(
            total_fraction=0.08,
            window_s=100.0,
            shares={"repeater": 0.08},
            source_parts={"room": 0.25},
        )


def test_one_remote_node_flooding_the_repeater_stops_at_its_part_and_others_are_relayed() -> None:
    async def body() -> None:
        radio = FakeRadio()
        # 0.0004 of an hour is 1.44 s; a quarter is 0.36 s, one 26-byte packet (about 0.33 s).
        budget = AirtimeBudget(
            total_fraction=0.0004,
            window_s=3600.0,
            shares={"repeater": 0.0004},
            source_parts={"repeater": 0.25},
        )
        switch = RadioSwitch(radio, budget, LORA)
        switch.attach("repeater")
        await switch.start()
        assert (await switch.transmit("repeater", from_node(0x11, 1))).sent
        flood = await switch.transmit("repeater", from_node(0x11, 2))
        assert flood.reason == "over_budget" and flood.wait_s is not None
        assert (await switch.transmit("repeater", from_node(0x22, 3))).sent
        assert radio.sent == [from_node(0x11, 1), from_node(0x22, 3)]
        await switch.stop()

    asyncio.run(body())


def test_repeaters_get_the_default_part_and_other_roles_none(tmp_path: Path) -> None:
    path = setup(tmp_path)
    add_repeater(path)
    settings = load_settings(path)
    assert settings.source_parts == {"relay": 0.25}
