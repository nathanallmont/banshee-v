"""Send rules for guests: what a guest may put on the air, decided by banshee-v, not the guest."""

from __future__ import annotations

import time
from collections.abc import Callable

# MeshCore payload types (openHop protocol constants).
REQ, RESPONSE, TXT_MSG, ACK, ADVERT, PATH = 0x00, 0x01, 0x02, 0x03, 0x04, 0x08
ANON_REQ = 0x07
PUBLIC_KEY_BYTES = 32


def room_server_rule(room_public_key: bytes) -> Callable[[bytes], bool]:
    """Only the room's own adverts, replies, posts, paths and ACKs; nothing else, nothing repeated.

    Senders are matched by MeshCore's one-byte source hash, so no other identity in the guest
    may share the room's first public-key byte (checked at start).
    """
    if len(room_public_key) != PUBLIC_KEY_BYTES:
        raise ValueError("the room's public key must be 32 bytes")
    source = room_public_key[0]

    def allowed(packet: bytes) -> bool:
        from openhop_core.protocol.packet import Packet

        parsed = Packet()
        try:
            parsed.read_from(packet)
        except Exception:
            return False
        kind = int(parsed.get_payload_type())
        payload = bytes(parsed.get_payload())
        if kind == ADVERT:
            return payload[:PUBLIC_KEY_BYTES] == room_public_key
        if kind in (RESPONSE, TXT_MSG, PATH):
            return len(payload) >= 2 and payload[1] == source
        return kind == ACK

    return allowed


def source_node(packet: bytes) -> int | None:
    """Item 17 AC5: the one-byte hash of the node a packet came from, where its header names it.

    Messages, requests, responses and paths carry the sender's hash after the destination's; an
    anonymous request carries the sender's whole key there, and an advert starts with it. ACKs,
    group messages, traces and the rest do not name their sender: None.
    """
    from openhop_core.protocol.packet import Packet

    parsed = Packet()
    try:
        parsed.read_from(packet)
        kind = int(parsed.get_payload_type())
        payload = bytes(parsed.get_payload())
    except Exception:
        return None
    if kind == ADVERT:
        return payload[0] if payload else None
    if kind in (REQ, RESPONSE, TXT_MSG, PATH, ANON_REQ):
        return payload[1] if len(payload) >= 2 else None
    return None


FORGET_AFTER_S = 600.0  # Ten minutes: how long a packet counts as ours, or as already relayed.


def packet_hash(packet: bytes) -> bytes | None:
    """MeshCore's path-independent packet hash, so a relayed copy matches; None if unreadable."""
    from openhop_core.protocol.packet import Packet

    parsed = Packet()
    try:
        parsed.read_from(packet)
        return bytes(parsed.calculate_packet_hash())
    except Exception:
        return None


class _Recent:
    """Hashes seen in the last ten minutes, oldest first, so the record never grows without end."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._seen: dict[bytes, float] = {}

    def __len__(self) -> int:
        self._expire()
        return len(self._seen)

    def _expire(self) -> None:
        cutoff = self._clock() - FORGET_AFTER_S
        for key in [k for k, at in self._seen.items() if at <= cutoff]:
            del self._seen[key]

    def add(self, key: bytes) -> None:
        self._expire()
        self._seen.pop(key, None)
        self._seen[key] = self._clock()

    def __contains__(self, key: bytes) -> bool:
        self._expire()
        return key in self._seen


class OwnPackets:
    """Every packet banshee-v's own roles sent in the last ten minutes, for the repeater's rule."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._recent = _Recent(clock)

    def __len__(self) -> int:
        return len(self._recent)

    def note(self, packet: bytes) -> None:
        key = packet_hash(packet)
        if key is not None:
            self._recent.add(key)

    def is_ours(self, packet: bytes) -> bool:
        key = packet_hash(packet)
        return key is not None and key in self._recent


def repeater_rule(
    own: OwnPackets,
    *,
    clock: Callable[[], float] = time.monotonic,
    is_banshee: Callable[[bytes], bool] = lambda packet: False,
) -> Callable[[bytes], bool]:
    """Relay other nodes' packets once each; never banshee-v's own, nor another banshee-v node's.

    is_banshee is the hook for the discreet advert marker; until that exists it matches nothing.
    """
    relayed = _Recent(clock)

    def allowed(packet: bytes) -> bool:
        key = packet_hash(packet)
        if key is None or key in relayed or own.is_ours(packet) or is_banshee(packet):
            return False
        relayed.add(key)
        return True

    return allowed


# One record per service: the switch notes every packet it sends; repeater rules read it.
OWN_PACKETS = OwnPackets()
