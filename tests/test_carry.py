"""Item 34 AC4: two sites' repeaters pass each other what ordinary radios say."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.packet import Packet
from openhop_core.protocol.packet_utils import PathUtils

from banshee_v import site_link
from banshee_v.guest import GuestRole
from banshee_v.roles import RoleManager
from banshee_v.site_link import frame
from banshee_v.virtual_modem import ModemConfig, VirtualModem
from test_app_role import until
from test_cells import HILL, PERSON, hear, key, there
from test_site_link import Two, quick, run

__all__ = ["quick"]
needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
FLOOD, DIRECT = 1, 2
TEXT, ACK, GROUP, PATH = 2, 3, 5, 8
A, B = b"\xa1\xa2\xa3" + bytes(29), b"\xb1\xb2\xb3" + bytes(29)
BOB = b"\x0b"
FOR_PERSON, FOR_HILL = key(PERSON)[:1] + BOB, key(HILL)[:1] + BOB


def raw(
    kind: int, payload: bytes, path: list[bytes], route: int = FLOOD, *, scoped: bool = False
) -> bytes:
    packet = Packet()
    packet.header = kind << 2 | ((0 if route == FLOOD else 3) if scoped else route)
    packet.payload, packet.payload_len = bytearray(payload), len(payload)
    size = len(path[0]) if path else 1
    packet.path = bytearray(b"".join(path))
    packet.path_len = PathUtils.encode_path_len(size, len(path))
    return bytes(packet.write_to())


def text(number: int, to: bytes = FOR_PERSON) -> bytes:
    return to + bytes([number]) * 20


class Router:
    """A site's repeater, as the link knows it."""

    def __init__(self, router_key: bytes) -> None:
        self.router_key = router_key
        self.heard: list[bytes] = []

    def hear_by_link(self, packet: bytes) -> None:
        self.heard.append(packet)


class Pair:
    """Both sites carry; a person and a hill repeater are heard at B, and one person at A."""

    def __init__(self, two: Two) -> None:
        self.a, self.b = two.a.link, two.b.link
        self.at_a, self.at_b = Router(A), Router(B)
        self.a._router, self.b._router = lambda: self.at_a, lambda: self.at_b

    async def ready(self, two: Two) -> None:
        self.a.share(True)
        self.b.share(True)
        hear(two.b, "person", 100)
        hear(two.b, "hill", 100)
        hear(two.a, "room", 100)
        await until(lambda: len(there(two.a)) == 2 and len(there(two.b)) == 1)
        await until(lambda: self.a.snapshot()["carries"] == self.b.snapshot()["carries"] == "on")


def carrying(tmp_path: Path, body: Callable[[Two, Pair], Awaitable[None]]) -> None:
    async def both(two: Two) -> None:
        pair = Pair(two)
        await pair.ready(two)
        await body(two, pair)

    run(tmp_path, both)


def handed_over(link: Any) -> list[bytes]:
    """What one site gives the link from now on, whether or not the other would take it."""
    given: list[bytes] = []
    write = link._peer.write

    def spy(data: bytes) -> bool:
        if data[2] == site_link.CARRY:
            given.append(data[3 + site_link.STAMP.size :])
        return bool(write(data))

    link._peer.write = spy
    return given


async def settle() -> None:
    await asyncio.sleep(0.15)


@needs_openssl
@pytest.mark.parametrize("size", [1, 2, 3])
@pytest.mark.parametrize("scoped", [False, True])
def test_ac4_a_flood_goes_to_the_other_repeater_and_on_the_air_here(
    tmp_path: Path, size: int, scoped: bool
) -> None:
    async def body(two: Two, pair: Pair) -> None:
        packet = raw(TEXT, text(1), [b"\x77" * size, A[:size]], scoped=scoped)
        assert pair.a.carry(A, packet) is False  # It is still for this cell too.
        await until(lambda: pair.at_b.heard == [packet])  # Byte for byte.

    carrying(tmp_path, body)


@needs_openssl
@pytest.mark.parametrize("size", [1, 2, 3])
def test_ac4_a_direct_packet_whose_next_hop_is_there_uses_no_airtime_here(
    tmp_path: Path, size: int
) -> None:
    async def body(two: Two, pair: Pair) -> None:
        packet = raw(TEXT, text(1), [B[:size], b"\x77" * size], DIRECT)
        assert pair.a.carry(A, packet) is True
        await until(lambda: pair.at_b.heard == [packet])
        for path in ([], [b"\x77"], [b"\x77", B[:1]]):  # Its next hop is not the other site.
            assert pair.a.carry(A, raw(TEXT, text(2), path, DIRECT)) is False
        await settle()
        assert pair.at_b.heard == [packet]

    carrying(tmp_path, body)


@needs_openssl
def test_ac4_a_repeater_here_that_shares_the_next_hops_byte_still_gets_it(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        near = key(HILL)[:1]
        pair.at_b.router_key = near + bytes(31)
        await until(lambda: pair.a._peer is not None and pair.a._peer.router[:1] == near)
        hear(two.a, "hill", 100)
        packet = raw(TEXT, text(1), [near], DIRECT)
        assert pair.a.carry(A, packet) is False
        await until(lambda: pair.at_b.heard == [packet])
        # Unless the one heard here is the other site's own.
        pair.at_b.router_key = key(HILL)
        await until(lambda: pair.a._peer is not None and pair.a._peer.router == key(HILL))
        assert pair.a.carry(A, raw(TEXT, text(2), [near], DIRECT)) is True

    carrying(tmp_path, body)


@needs_openssl
def test_ac4_only_what_could_be_for_a_node_there_crosses(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        stranger, given = b"\x99" + BOB, handed_over(pair.a)
        for packet in (
            raw(TEXT, text(1, stranger), [A[:1]]),
            raw(GROUP, text(2), [A[:1]]),
            raw(ACK, b"abcd", [A[:1]]),
            raw(TEXT, text(3), []),  # The repeater's own, or not yet passed on by it.
            raw(TEXT, text(4), [A[:1], b"\x77"]),
            raw(TEXT, text(5, stranger), [B[:1]], DIRECT),
            b"",
            b"\xff" * 300,
        ):
            assert pair.a.carry(A, packet) is False
        assert pair.a.carry(b"\x55" * 32, raw(TEXT, text(6), [b"\x55"])) is False
        await settle()
        assert given == pair.at_b.heard == []

    carrying(tmp_path, body)


@needs_openssl
def test_ac4_a_confirmation_goes_back_after_a_message_came(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        confirm = raw(ACK, b"abcd", [A[:1]], DIRECT)
        pair.a.carry(A, raw(TEXT, text(1), [B[:1]], DIRECT))
        await until(lambda: len(pair.at_b.heard) == 1)
        assert pair.b.carry(B, confirm) is True
        await until(lambda: pair.at_a.heard == [confirm])

    carrying(tmp_path, body)


@needs_openssl
def test_a_confirmation_crosses_on_a_route_that_names_the_other_site(tmp_path: Path) -> None:
    """Its message may have come another way, so it goes on the air here as well."""

    async def body(two: Two, pair: Pair) -> None:
        confirm, given = raw(ACK, b"abcd", [B[:1]], DIRECT), handed_over(pair.a)
        for packet in (
            raw(ACK, b"efgh", [B[:1]]),
            raw(ACK, b"ijkl", [b"\x77"], DIRECT),
            raw(ACK, b"mnop", [b"\x77", B[:1]], DIRECT),
            raw(GROUP, text(1), [B[:1]], DIRECT),
        ):
            assert pair.a.carry(A, packet) is False
        assert not given
        assert pair.a.carry(A, confirm) is False
        await until(lambda: pair.at_b.heard == [confirm])
        assert pair.a.carry(A, confirm) is False and given == [confirm]  # Once only.
        pair.a._heard_there.clear()
        pair.a._far = {}
        assert pair.a.carry(A, raw(ACK, b"qrst", [B[:1]], DIRECT)) is False  # Nobody is there.
        await settle()
        assert given == pair.at_b.heard == [confirm]

    carrying(tmp_path, body)


@needs_openssl
def test_ac4_a_packet_crosses_once_and_never_back(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        room = there(two.b).pop()
        both = room[:1] + BOB  # Somebody at A could be meant too.
        hear(two.b, "room", 200)
        await until(lambda: room in there(two.a))
        by_a, by_b = handed_over(pair.a), handed_over(pair.b)
        pair.a.carry(A, raw(TEXT, text(1, both), [A[:1]]))
        await until(lambda: len(pair.at_b.heard) == 1)
        assert pair.b.carry(B, raw(TEXT, text(1, both), [A[:1], B[:1]])) is False
        pair.a.carry(A, raw(TEXT, text(1, both), [b"\x77", A[:1]]))  # A later copy.
        await settle()
        assert pair.at_a.heard == [] and len(pair.at_b.heard) == 1
        assert len(by_a) == 1 and by_b == []

    carrying(tmp_path, body)


@needs_openssl
@pytest.mark.parametrize("who", ["a", "b"])
def test_ac4_either_owner_stops_it_both_ways(tmp_path: Path, who: str) -> None:
    async def body(two: Two, pair: Pair) -> None:
        getattr(pair, who).share(False)
        if who == "a":
            assert pair.a.carry(A, raw(TEXT, text(1), [A[:1]])) is False
            packet = raw(PATH, key(HILL)[:1] + BOB + bytes(18), [B[:1]])
            pair.a._carried_here(packet)
        else:
            pair.a.carry(A, raw(TEXT, text(1), [A[:1]]))  # Before it has been told.
        await settle()
        assert pair.at_a.heard == pair.at_b.heard == []
        off, waiting = (pair.a, pair.b) if who == "a" else (pair.b, pair.a)
        await until(lambda: waiting.snapshot()["carries"] == "waiting")
        assert off.snapshot()["carries"] == "off"

    carrying(tmp_path, body)


@needs_openssl
def test_ac4_with_no_repeater_or_no_link_all_is_as_before(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        direct = raw(TEXT, text(1), [B[:1]], DIRECT)
        pair.b._router = lambda: None
        pair.b._carried_here(raw(TEXT, text(9), [A[:1]]))
        await until(lambda: pair.a.snapshot()["carries"] == "waiting")
        assert pair.b.snapshot()["carries"] == "no_repeater"
        assert pair.a.carry(A, direct) is False
        pair.b._router = lambda: pair.at_b
        await until(lambda: pair.a.snapshot()["carries"] == "on")
        pair.b._radio_there = lambda: False  # Its radio is lost.
        await until(lambda: pair.a.snapshot()["carries"] == "waiting")
        assert pair.b.snapshot()["carries"] == "no_radio"
        pair.b._radio_there = lambda: True
        await until(lambda: pair.a.snapshot()["carries"] == "on")
        await two.b.cut()
        await until(lambda: two.a.link.snapshot()["state"] == "down")
        assert pair.a.snapshot()["carries"] == "waiting"
        assert pair.a.carry(A, direct) is False
        # Nothing was kept to burst out later, and it can still cross once the link is back.
        two.b.task = asyncio.create_task(two.b.link.run())
        await two.up()
        await until(lambda: pair.a.snapshot()["carries"] == "on")
        await settle()
        assert pair.at_b.heard == []
        assert pair.a.carry(A, direct) is True

    carrying(tmp_path, body)


@needs_openssl
def test_ac4_the_other_site_cannot_have_just_anything_sent_here(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        for bad in (
            b"",
            b"\xff" * 300,
            raw(GROUP, text(1), [A[:1]]),
            raw(4, bytes(120), [A[:1]]),
            raw(TEXT, text(2), []),
            raw(TEXT, text(3), [b"\x77"]),  # Not by its repeater.
            raw(TEXT, text(4), [], DIRECT),
            raw(TEXT, text(5), [b"\x77"], DIRECT),  # Not to ours.
            raw(TEXT, FOR_PERSON, [A[:1]]),
        ):
            pair.b._carried_here(bad)
        assert pair.at_b.heard == []
        for number in range(site_link.CARRY_BURST + 10):
            pair.b._carried_here(raw(TEXT, text(number + 10), [A[:1]]))
        assert len(pair.at_b.heard) == site_link.CARRY_BURST

    carrying(tmp_path, body)


@needs_openssl
def test_ac4_an_older_site_or_a_wrong_key_carries_nothing(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        peer = pair.b._peer
        assert peer is not None
        peer.write(frame(site_link.ROUTER, b"short"))
        await until(lambda: pair.a._peer is None)  # The connection ends, and starts again.
        await until(lambda: pair.a.snapshot()["carries"] == "on")

    carrying(tmp_path, body)


# The repeater's end.


class Radio:
    packets_in = packets_out = 0

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def set_rx_callback(self, callback: Any) -> None: ...

    async def send(self, data: bytes, *_: Any, **__: Any) -> dict[str, Any]:
        self.sent.append(data)
        return {}


def modem(radio: Radio, **more: Any) -> VirtualModem:
    from test_virtual_modem import LORA

    config = ModemConfig(lora=LORA, frequency_hz=869_618_000, tx_power_dbm=10, sync_word=0x12)
    return VirtualModem(radio, config, token="t", port=0, **more)  # type: ignore[arg-type]


def test_ac4_what_the_link_took_is_not_sent_and_the_rest_keeps_the_rules() -> None:
    async def body() -> None:
        seen: list[bytes] = []

        def carry(packet: bytes) -> bool:
            seen.append(packet)
            return packet == b"over"

        def rule(packet: bytes) -> bool:
            return packet != b"ours"

        radio = Radio()
        one = modem(radio, tx_filter=rule, carry=carry)
        done = [(await one._transmit(p))[1:2] for p in (b"over", b"ours", b"here")]
        assert done[0] == done[2] != done[1]
        assert radio.sent == [b"here"]
        # Our own nodes' packets are not relayed here, but may cross.
        assert seen == [b"over", b"ours", b"here"]

    asyncio.run(body())


def test_ac4_a_fault_in_the_link_does_not_stop_the_repeater() -> None:
    async def body() -> None:
        def carry(packet: bytes) -> bool:
            raise RuntimeError

        radio = Radio()
        await modem(radio, carry=carry)._transmit(b"here")
        assert radio.sent == [b"here"]

    asyncio.run(body())


def test_ac4_the_sites_repeater_is_the_first_one_ready() -> None:
    class Guest(GuestRole):
        def __init__(self, router_key: bytes | None, ready: bool) -> None:
            self.router_key, self.up = router_key, ready

        @property
        def routing(self) -> bool:
            return self.router_key is not None and self.up

    class Switch:
        def clock(self) -> float:
            return 0.0

    room, slow, first, second = Guest(None, True), Guest(A, False), Guest(B, True), Guest(A, True)
    roles: dict[str, Any] = {"c": object(), "r": room, "s": slow, "f": first, "g": second}
    manager = RoleManager(Switch(), roles, stale_after_s=1)  # type: ignore[arg-type]
    assert manager.site_router() is None  # None is running.
    manager._tasks = dict.fromkeys(["g", "f", "s", "r", "c"])  # type: ignore[assignment]
    assert manager.site_router() is first
