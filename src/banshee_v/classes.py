"""Item 17: the airtime class of an outgoing packet, read from its MeshCore header alone.

Urgent goes first and may use the whole allowance, Chat next, Bulk only in the gaps
(docs/requirements/airtime-scheduler.md). Lower numbers rank first.
"""

from __future__ import annotations

from typing import Literal

Class = Literal[0, 1, 2]
URGENT: Class = 0
CHAT: Class = 1
BULK: Class = 2

# AC3: how far into the hour's total each class may take the window's use, by default; the
# admin screen sets Chat's and Bulk's (AC6, [airtime] in the settings file).
CEILINGS: dict[Class, float] = {URGENT: 1.0, CHAT: 0.90, BULK: 0.70}
NAMES: dict[Class, str] = {URGENT: "urgent", CHAT: "chat", BULK: "bulk"}

# MeshCore payload types (openHop protocol constants).
REQ, RESPONSE, TXT_MSG, ACK, GRP_TXT, ANON_REQ, PATH = 0x00, 0x01, 0x02, 0x03, 0x05, 0x07, 0x08
MULTIPART = 0x0A

_CLASSES: dict[int, Class] = {
    PATH: URGENT,
    TXT_MSG: CHAT,
    GRP_TXT: CHAT,
    REQ: CHAT,
    RESPONSE: CHAT,
    ANON_REQ: CHAT,
}


def confirms(kind: int, payload: bytes) -> bool:
    """An ACK, or the extra one a node may send ahead of it, which MeshCore wraps as a part."""
    return kind == ACK or (kind == MULTIPART and payload[:1] != b"" and payload[0] & 0x0F == ACK)


def classify(packet: bytes) -> Class:
    """Urgent for ACK and PATH, Chat for messages and requests, else Bulk (unreadable too)."""
    from openhop_core.protocol.packet import Packet

    parsed = Packet()
    try:
        parsed.read_from(packet)
        kind = int(parsed.get_payload_type())
        if confirms(kind, bytes(parsed.get_payload())):
            return URGENT
    except Exception:
        return BULK
    return _CLASSES.get(kind, BULK)
