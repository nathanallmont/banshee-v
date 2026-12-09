"""Repeater send rule (docs/requirements/repeater.md): relay others, never banshee-v's own."""

from __future__ import annotations

from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet
from openhop_core.protocol.packet_builder import PacketBuilder

from banshee_v.send_rules import OwnPackets, repeater_rule

COMPANION = LocalIdentity(bytes(range(32)))
STRANGER = LocalIdentity(bytes(range(1, 33)))
REPEATER = LocalIdentity(bytes(range(2, 34)))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def advert(identity: LocalIdentity, name: str) -> bytes:
    return bytes(PacketBuilder.create_self_advert(identity, name).write_to())


def relayed(packet: bytes, hop: bytes = b"\x5a") -> bytes:
    """The same packet as another repeater passes it on: one more hop on its path."""
    parsed = Packet()
    parsed.read_from(packet)
    parsed.set_path(bytes(parsed.path) + hop)
    return bytes(parsed.write_to())


def setup() -> tuple[Clock, OwnPackets, object]:
    clock = Clock()
    own = OwnPackets(clock=clock)
    return clock, own, repeater_rule(own, clock=clock)


def test_a_relayed_copy_of_our_own_packet_is_refused() -> None:
    _, own, allowed = setup()
    ours = advert(COMPANION, "companion")
    own.note(ours)
    assert not allowed(ours)  # type: ignore[operator]
    assert not allowed(relayed(ours))  # type: ignore[operator]


def test_another_nodes_packet_is_relayed_once() -> None:
    clock, _, allowed = setup()
    theirs = relayed(advert(STRANGER, "stranger"))
    assert allowed(theirs)  # type: ignore[operator]
    assert not allowed(relayed(theirs, b"\x6b"))  # type: ignore[operator]  # Same packet again.
    clock.now += 601
    assert allowed(theirs)  # type: ignore[operator]  # After ten minutes it may go again.


def test_our_own_packets_are_forgotten_after_ten_minutes() -> None:
    clock, own, _ = setup()
    ours = advert(COMPANION, "companion")
    own.note(ours)
    assert own.is_ours(relayed(ours))
    clock.now += 601
    assert not own.is_ours(ours)


def test_the_repeaters_own_advert_goes_out() -> None:
    _, _, allowed = setup()
    assert allowed(advert(REPEATER, "repeater"))  # type: ignore[operator]


def test_an_unreadable_packet_is_refused() -> None:
    _, own, allowed = setup()
    assert not allowed(b"\xff")  # type: ignore[operator]
    own.note(b"\xff")  # Noting junk does nothing and does not raise.
    assert not own.is_ours(b"\xff")


def test_another_banshee_v_node_is_never_relayed() -> None:
    clock = Clock()
    own = OwnPackets(clock=clock)
    allowed = repeater_rule(own, clock=clock, is_banshee=lambda packet: True)
    assert not allowed(relayed(advert(STRANGER, "stranger")))


def test_the_record_stays_small() -> None:
    clock, own, _ = setup()
    for n in range(50):
        own.note(advert(LocalIdentity(bytes([n]) * 32), f"n{n}"))
        clock.now += 20
    assert len(own) <= 31  # Only the last ten minutes are kept.
