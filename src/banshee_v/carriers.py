"""Item 26: banshee-v data inside packet types stock MeshCore already has (DATA-FORMAT.md).

Channel data goes as a group datagram, data for one node as an encrypted request, and data fine
in the clear as a raw packet on a known direct path. In all three the envelope sits in one frame:
a 16-bit data type and a length, as MeshCore's own group datagrams have.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Container, Iterable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from banshee_v.envelope import HEADER_BYTES, EnvelopeError, Kind, Signer, Source, pack

if TYPE_CHECKING:
    from openhop_core.protocol.identity import LocalIdentity
    from openhop_core.protocol.packet import Packet

REQ, GRP_DATA, RAW_CUSTOM = 0x00, 0x06, 0x0F
RAW_DATA_CODE = 0x00  # The request code MeshCore nodes give no meaning, so they ignore it.
# In MeshCore's range for development; a range of our own is asked for before a release
# (MeshCore docs/number_allocations.md).
DATA_TYPE = 0xFF42
# The channel every install has. Published, so anyone can read it and write to it.
PUBLIC_KEY = bytes.fromhex("04ebd41879bc01b8858963047427d0b8")
CHANNEL_KEY_BYTES = 16
MAX_PAYLOAD, MAX_PATH = 184, 64

_FRAME = struct.Struct("<HB")
_TO_BYTES = 4  # A raw packet names its receiver by this much of its key.
# Envelope room in each carrier: MeshCore's payload limit, less what it adds and the frame.
CHANNEL_ROOM = 165
NODE_ROOM = 159
CLEAR_ROOM = MAX_PAYLOAD - _FRAME.size - _TO_BYTES


@dataclass(frozen=True)
class Path:
    """A known direct path: each repeater's hash in turn; empty for a neighbour."""

    hops: bytes
    hash_size: int = 1

    def __post_init__(self) -> None:
        if self.hash_size not in (1, 2, 3) or len(self.hops) % self.hash_size:
            raise ValueError("a path is whole hops of 1 to 3 bytes")
        if len(self.hops) > MAX_PATH or len(self.hops) // self.hash_size > 63:
            raise ValueError("the path is too long")

    @property
    def encoded(self) -> int:
        return (self.hash_size - 1) << 6 | len(self.hops) // self.hash_size


@dataclass(frozen=True)
class Received:
    """One envelope off the air, where it came from, and our node it was for, if it named one."""

    source: Source
    envelope: bytes
    to: bytes | None = None


def _frame(envelope: bytes) -> bytes:
    return _FRAME.pack(DATA_TYPE, len(envelope)) + envelope


def _unframe(data: bytes) -> bytes | None:
    """The bytes inside a banshee-v frame; None for another app's data."""
    if len(data) < _FRAME.size:
        return None
    kind, length = _FRAME.unpack_from(data)
    end = _FRAME.size + length
    if kind != DATA_TYPE or end > len(data):
        return None
    return data[_FRAME.size : end]


def _routed(packet: Packet, path: Path | None, flood_hash_size: int) -> bytes:
    from openhop_core.protocol.constants import PH_ROUTE_MASK, ROUTE_TYPE_DIRECT, ROUTE_TYPE_FLOOD

    route = ROUTE_TYPE_FLOOD if path is None else ROUTE_TYPE_DIRECT
    way = path or Path(b"", flood_hash_size)
    packet.header = (packet.header & ~PH_ROUTE_MASK) | route
    packet.set_path(way.hops, way.encoded)
    return bytes(packet.write_to())


def channel_hash(key: bytes) -> int:
    """The byte MeshCore puts first in a channel's packets."""
    return hashlib.sha256(key).digest()[0]


def to_channel(
    kind: Kind,
    data: bytes,
    message_id: int,
    channel_key: bytes,
    *,
    path: Path | None = None,
    flood_hash_size: int = 1,
    signer: Signer | None = None,
    **flags: Any,
) -> list[bytes]:
    """Packets for everyone with a channel's key; a flood unless a path is given."""
    from openhop_core.protocol.packet_builder import PacketBuilder

    if len(channel_key) != CHANNEL_KEY_BYTES:
        raise EnvelopeError(f"a channel key is {CHANNEL_KEY_BYTES} bytes")
    if channel_key == PUBLIC_KEY and not kind.public:
        raise EnvelopeError(f"{kind.name} data may not go on the public channel")
    secret = channel_key + bytes(CHANNEL_KEY_BYTES)
    return [
        _routed(
            PacketBuilder.create_group_data_packet(
                GRP_DATA, channel_hash(channel_key), secret, _frame(envelope), secret
            ),
            path,
            flood_hash_size,
        )
        for envelope in pack(kind, data, message_id, CHANNEL_ROOM, signer=signer, **flags)
    ]


def channel_packet_bytes(size: int) -> int:
    """How long a one-piece channel packet is when sent, with this much of a kind's own data."""
    from openhop_core.protocol.constants import CIPHER_BLOCK_SIZE, CIPHER_MAC_SIZE

    blocks = -(-(_FRAME.size + HEADER_BYTES + size) // CIPHER_BLOCK_SIZE)
    return 3 + int(CIPHER_MAC_SIZE + blocks * CIPHER_BLOCK_SIZE)  # Header, path length, channel.


def to_node(
    kind: Kind,
    data: bytes,
    message_id: int,
    sender: LocalIdentity,
    receiver: bytes,
    *,
    path: Path | None = None,
    flood_hash_size: int = 1,
    signer: Signer | None = None,
    **flags: Any,
) -> list[bytes]:
    """Packets only one node can read; a flood unless its path is known."""
    from openhop_core.protocol.packet_builder import PacketBuilder

    contact = SimpleNamespace(public_key=receiver.hex(), out_path=b"", out_path_len=-1)
    return [
        _routed(
            PacketBuilder.create_protocol_request(contact, sender, RAW_DATA_CODE, _frame(envelope))[
                0
            ],
            path,
            flood_hash_size,
        )
        for envelope in pack(kind, data, message_id, NODE_ROOM, signer=signer, **flags)
    ]


def in_clear(
    kind: Kind,
    data: bytes,
    message_id: int,
    receiver: bytes,
    *,
    path: Path | None,
    marked: Container[bytes],
    signer: Signer | None = None,
    **flags: Any,
) -> list[bytes]:
    """Unencrypted packets along a direct path to a banshee-v node (AC7); refused otherwise."""
    from openhop_core.protocol.packet_builder import PacketBuilder

    if not kind.clear:
        raise EnvelopeError(f"{kind.name} data may not go in the clear")
    if path is None:
        raise EnvelopeError("raw data needs a direct path")
    if receiver not in marked:
        raise EnvelopeError("raw data goes only to a banshee-v node")
    return [
        _routed(
            PacketBuilder.create_raw_data(
                _FRAME.pack(DATA_TYPE, _TO_BYTES + len(envelope)) + receiver[:_TO_BYTES] + envelope
            ),
            path,
            1,
        )
        for envelope in pack(kind, data, message_id, CLEAR_ROOM, signer=signer, **flags)
    ]


def read(
    raw: bytes,
    *,
    channels: Iterable[bytes],
    nodes: Iterable[LocalIdentity],
    peers: Iterable[bytes],
) -> Received | None:
    """The envelope in a packet heard, or None if it holds none that is ours to read.

    channels are the channel keys held, nodes our own identities, and peers the public keys of
    nodes that may write to them. A direct packet with hops left is still on its way.
    """
    from openhop_core.protocol.packet import Packet

    packet = Packet()
    try:
        packet.read_from(raw)
        kind, payload = packet.get_payload_type(), packet.get_payload()
        if packet.is_route_direct() and packet.get_path_hash_count() > 0:
            return None
    except Exception:
        return None
    if kind == GRP_DATA:
        return _read_channel(payload, channels)
    if kind == REQ:
        return _read_request(payload, nodes, peers)
    if kind == RAW_CUSTOM and packet.is_route_direct():
        return _read_clear(payload, nodes)
    return None


def packet_id(raw: bytes) -> bytes | None:
    """One id for a packet and every repeat of it, or None if it is no carrier of ours."""
    from openhop_core.protocol.packet import Packet

    packet = Packet()
    try:
        packet.read_from(raw)
        kind, payload = packet.get_payload_type(), packet.get_payload()
        if packet.is_route_direct() and packet.get_path_hash_count() > 0:
            kind |= 0x80  # On its way to another node: it may still come to us.
    except Exception:
        return None
    if kind & 0x7F not in (REQ, GRP_DATA, RAW_CUSTOM):
        return None
    return hashlib.sha256(bytes([kind]) + payload).digest()[:16]


def _decrypt(secret: bytes, sealed: bytes) -> bytes | None:
    from openhop_core.protocol.crypto import CryptoUtils

    try:
        return bytes(CryptoUtils.mac_then_decrypt(secret[:16], secret, sealed))
    except ValueError:
        return None


def _read_channel(payload: bytes, channels: Iterable[bytes]) -> Received | None:
    for key in channels:
        if not payload or payload[0] != channel_hash(key):
            continue
        plain = _decrypt(key + bytes(CHANNEL_KEY_BYTES), payload[1:])
        # The check value is two bytes, so a wrong key can pass it: the frame must fit too.
        if plain is not None and (envelope := _unframe(plain)) is not None:
            return Received(("public" if key == PUBLIC_KEY else "private", key), envelope)
    return None


def _read_request(
    payload: bytes, nodes: Iterable[LocalIdentity], peers: Iterable[bytes]
) -> Received | None:
    from openhop_core.protocol.identity import Identity

    if len(payload) < 2:
        return None
    mine = [node for node in nodes if node.get_public_key()[0] == payload[0]]
    if not mine:
        return None
    for peer in peers:
        if peer[0] != payload[1]:
            continue
        for node in mine:
            try:
                secret = Identity(peer).calc_shared_secret(node.get_private_key())
            except Exception:  # noqa: S112 - a key that is no point on the curve is nobody's.
                continue
            plain = _decrypt(secret, payload[2:])
            if plain is None or plain[4:5] != bytes([RAW_DATA_CODE]):
                continue
            if (envelope := _unframe(plain[5:])) is not None:
                return Received(("node", peer), envelope, to=node.get_public_key())
    return None


def _read_clear(payload: bytes, nodes: Iterable[LocalIdentity]) -> Received | None:
    data = _unframe(payload)
    if data is None or len(data) < _TO_BYTES:
        return None
    for node in nodes:
        key = node.get_public_key()
        if key[:_TO_BYTES] == data[:_TO_BYTES]:
            return Received(("clear", key), data[_TO_BYTES:], to=key)
    return None
