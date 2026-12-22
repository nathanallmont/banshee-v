"""Item 26: the three carriers inside stock MeshCore packets (AC1, AC6, AC7, AC9)."""

from __future__ import annotations

import asyncio
import hashlib
import struct
from typing import Any

import pytest
from openhop_core.companion.companion_bridge import CompanionBridge
from openhop_core.companion.models import Contact
from openhop_core.protocol.crypto import CryptoUtils
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet

from banshee_v import carriers
from banshee_v.carriers import Path, Received
from banshee_v.classes import BULK
from banshee_v.envelope import TEST, EnvelopeError, Kind, pack

ALICE, BOB = LocalIdentity(b"\x01" * 32), LocalIdentity(b"\x02" * 32)
A, B = ALICE.get_public_key(), BOB.get_public_key()
PRIVATE_KEY = bytes(range(16))
SECRET_KIND = Kind(12, "secret", BULK, public=False)
PATH = Path(bytes([0xAA, 0xBB, 0xCC, 0xDD]), hash_size=2)


def parsed(raw: bytes) -> Packet:
    packet = Packet()
    packet.read_from(raw)
    return packet


def arrived(raw: bytes) -> bytes:
    """The packet as its last hop hears it: repeaters take themselves off a direct path."""
    packet = parsed(raw)
    packet.set_path(b"", 0)
    return bytes(packet.write_to())


def read(raw: bytes, **more: Any) -> Received | None:
    known: dict[str, Any] = {
        "channels": [carriers.PUBLIC_KEY],
        "nodes": [BOB],
        "peers": [A],
    }
    return carriers.read(raw, **(known | more))


def test_the_public_key_is_the_published_one() -> None:
    assert hashlib.sha256(b"banshee-v public data").digest()[:16] == carriers.PUBLIC_KEY


def test_channel_data_is_a_stock_flood_group_datagram() -> None:
    [raw] = carriers.to_channel(TEST, b"hi", 7, carriers.PUBLIC_KEY)
    packet = parsed(raw)
    assert (packet.get_payload_type(), packet.is_route_flood()) == (0x06, True)
    # Read it as stock firmware does, with nothing of ours.
    payload = packet.get_payload()
    key = carriers.PUBLIC_KEY
    assert payload[0] == hashlib.sha256(key).digest()[0]
    plain = CryptoUtils.mac_then_decrypt(key, key + bytes(16), payload[1:])
    data_type, length = struct.unpack_from("<HB", plain)
    assert 0xFF00 <= data_type <= 0xFFFF  # MeshCore's range for development.
    assert plain[3 : 3 + length] == pack(TEST, b"hi", 7, carriers.CHANNEL_ROOM)[0]


def test_channel_data_comes_back_and_says_which_channel() -> None:
    [raw] = carriers.to_channel(TEST, b"hi\x00\x00", 7, carriers.PUBLIC_KEY)
    got = read(raw)
    assert got is not None and got.source == ("public", carriers.PUBLIC_KEY)
    assert got.envelope[4:] == b"hi\x00\x00"  # Zeros at the end survive the cipher's padding.
    [raw] = carriers.to_channel(SECRET_KIND, b"hi", 7, PRIVATE_KEY)
    got = read(raw, channels=[carriers.PUBLIC_KEY, PRIVATE_KEY])
    assert got is not None and got.source == ("private", PRIVATE_KEY)


def test_private_data_without_the_key_is_not_read() -> None:
    [raw] = carriers.to_channel(TEST, b"hi", 7, PRIVATE_KEY)
    assert read(raw) is None


def test_a_private_kind_is_refused_on_the_public_channel() -> None:
    with pytest.raises(EnvelopeError, match="public"):
        carriers.to_channel(SECRET_KIND, b"x", 7, carriers.PUBLIC_KEY)


def test_data_to_one_node_is_a_stock_request_only_it_can_read() -> None:
    [raw] = carriers.to_node(TEST, b"hi", 7, ALICE, B)
    packet = parsed(raw)
    assert (packet.get_payload_type(), packet.is_route_flood()) == (0x00, True)
    got = read(raw)
    assert got is not None and got.source == ("node", A)
    assert got.to == B and got.envelope[4:] == b"hi"
    assert read(raw, nodes=[LocalIdentity(b"\x03" * 32)]) is None
    assert read(raw, peers=[]) is None


def test_a_known_path_goes_direct() -> None:
    for [raw] in (
        carriers.to_channel(TEST, b"x", 7, carriers.PUBLIC_KEY, path=PATH),
        carriers.to_node(TEST, b"x", 7, ALICE, B, path=PATH),
        carriers.in_clear(TEST, b"x", 7, B, path=PATH, marked=[B]),
    ):
        packet = parsed(raw)
        assert packet.is_route_direct()
        assert [bytes(h) for h in packet.get_path_hashes()] == [b"\xaa\xbb", b"\xcc\xdd"]
        assert read(raw) is None  # Still on its way: not ours to read yet.
        assert read(arrived(raw)) is not None


def test_a_flood_uses_the_path_hash_size_given() -> None:
    [raw] = carriers.to_channel(TEST, b"x", 7, carriers.PUBLIC_KEY, flood_hash_size=3)
    assert parsed(raw).get_path_hash_size() == 3


def test_raw_data_is_direct_marked_and_addressed() -> None:
    near = Path(b"")
    [raw] = carriers.in_clear(TEST, b"hi", 7, B, path=near, marked=[B])
    packet = parsed(raw)
    assert (packet.get_payload_type(), packet.is_route_direct()) == (0x0F, True)
    got = read(raw)
    assert got is not None and got.source == ("clear", B) and got.envelope[4:] == b"hi"
    assert read(raw, nodes=[ALICE]) is None  # Heard by a neighbour it was not meant for.


def test_raw_data_is_refused_when_it_may_not_go() -> None:
    near = Path(b"")
    with pytest.raises(EnvelopeError, match="direct path"):
        carriers.in_clear(TEST, b"x", 7, B, path=None, marked=[B])
    with pytest.raises(EnvelopeError, match="banshee-v node"):
        carriers.in_clear(TEST, b"x", 7, B, path=near, marked=[A])
    with pytest.raises(EnvelopeError, match="in the clear"):
        carriers.in_clear(SECRET_KIND, b"x", 7, B, path=near, marked=[B])


def test_full_pieces_stay_inside_stock_limits() -> None:
    data = bytes(1000)
    sets = [
        carriers.to_channel(TEST, data, 7, carriers.PUBLIC_KEY),
        carriers.to_node(TEST, data, 7, ALICE, B),
        carriers.in_clear(TEST, data, 7, B, path=Path(b""), marked=[B]),
    ]
    for raws in sets:
        assert len(raws) > 1
        assert all(len(parsed(raw).get_payload()) <= 184 for raw in raws)
        assert all(read(raw) is not None for raw in raws)
    # Firmware refuses to build more than this before encryption.
    assert 3 + carriers.CHANNEL_ROOM + 1 + 15 <= 184
    assert 4 + 1 + 3 + carriers.NODE_ROOM + 2 + 15 <= 184
    assert 3 + 4 + carriers.CLEAR_ROOM == 184


def test_other_peoples_packets_are_left_alone() -> None:
    other = struct.pack("<HB", 0x0110, 5) + b"other"  # Another app's data type.
    key = carriers.PUBLIC_KEY
    from openhop_core.protocol.packet_builder import PacketBuilder

    group = PacketBuilder.create_group_data_packet(
        0x06, hashlib.sha256(key).digest()[0], key + bytes(16), other, key + bytes(16)
    )
    raw = PacketBuilder.create_raw_data(other)
    for packet in (bytes(group.write_to()), bytes(raw.write_to()), b"", b"\x18", b"\xff" * 40):
        assert read(packet) is None


def test_a_length_that_runs_past_the_end_is_not_read() -> None:
    from openhop_core.protocol.packet_builder import PacketBuilder

    raw = PacketBuilder.create_raw_data(struct.pack("<HB", carriers.DATA_TYPE, 200) + B[:4] + b"x")
    assert read(bytes(raw.write_to())) is None


@pytest.mark.parametrize("path", [(bytes(65), 1), (bytes(3), 2), (b"", 4)])
def test_a_path_that_cannot_be_is_refused(path: tuple[bytes, int]) -> None:
    with pytest.raises(ValueError, match="path"):
        Path(path[0], hash_size=path[1])


def test_a_stock_companion_shows_nothing_and_answers_nothing() -> None:
    """AC6, against openHop's companion; the real one is AC1's check on the air."""

    async def main() -> None:
        sent: list[Any] = []

        async def inject(packet: Any, **_: Any) -> bool:
            sent.append(packet)
            return True

        stock = CompanionBridge(BOB, inject, node_name="stock")
        # The hardest case: it knows the sender and has joined the channel.
        stock.add_update_contact(Contact(public_key=A, name="Alice"))
        stock.set_channel(0, "data", carriers.PUBLIC_KEY)
        messages: list[Any] = []
        data: list[Any] = []
        stock.on_channel_data_received(lambda *a: data.append(a))
        stock.on_raw_data_received(lambda *a: data.append(a))
        stock.on_message_received(lambda *a: messages.append(a))
        stock.on_channel_message_received(lambda *a: messages.append(a))
        for [raw] in (
            carriers.to_channel(TEST, b"x", 7, carriers.PUBLIC_KEY),
            carriers.to_node(TEST, b"x", 7, ALICE, B),
            carriers.in_clear(TEST, b"x", 7, B, path=Path(b""), marked=[B]),
        ):
            await stock.process_received_packet(parsed(raw))
        assert (messages, sent) == ([], [])
        assert len(data) == 2  # The channel and raw packets, handed to the app as data.

    asyncio.run(main())
