"""Send rules for guests: what a guest may put on the air, decided by banshee-v, not the guest."""

from __future__ import annotations

from collections.abc import Callable

# MeshCore payload types (openHop protocol constants).
REQ, RESPONSE, TXT_MSG, ACK, ADVERT, PATH = 0x00, 0x01, 0x02, 0x03, 0x04, 0x08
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
