"""Item 17 AC1 (docs/requirements/airtime-scheduler.md): a class for every outgoing packet."""

from __future__ import annotations

import pytest
from openhop_core.protocol.constants import ROUTE_TYPE_DIRECT, ROUTE_TYPE_FLOOD
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet_builder import PacketBuilder

from banshee_v.classes import BULK, CHAT, URGENT, classify

REQ, RESPONSE, TXT_MSG, ACK, ADVERT, GRP_TXT, GRP_DATA, ANON_REQ = 0, 1, 2, 3, 4, 5, 6, 7
PATH, TRACE, MULTIPART, CONTROL, RAW_CUSTOM = 8, 9, 10, 11, 15


def raw(kind: int, route: int = ROUTE_TYPE_FLOOD, path: bytes = b"") -> bytes:
    """A minimal MeshCore packet of one payload type: header, path length, path, payload."""
    return bytes([(kind << 2) | route, len(path)]) + path + bytes(range(1, 21))


@pytest.mark.parametrize("kind", [ACK, PATH])
def test_acks_and_paths_are_urgent(kind: int) -> None:
    assert classify(raw(kind)) == URGENT


@pytest.mark.parametrize("kind", [TXT_MSG, GRP_TXT, REQ, RESPONSE, ANON_REQ])
def test_messages_and_requests_are_chat(kind: int) -> None:
    assert classify(raw(kind)) == CHAT


@pytest.mark.parametrize(
    "kind", [ADVERT, TRACE, RAW_CUSTOM, GRP_DATA, MULTIPART, CONTROL, 12, 13, 14]
)
def test_everything_else_is_bulk(kind: int) -> None:
    assert classify(raw(kind)) == BULK


def test_class_ignores_route_and_path() -> None:
    assert classify(raw(TXT_MSG, ROUTE_TYPE_DIRECT, b"\x11\x22")) == CHAT
    assert classify(raw(ACK, ROUTE_TYPE_FLOOD, b"\x33")) == URGENT


def test_a_real_advert_is_bulk() -> None:
    identity = LocalIdentity(bytes(range(32)))
    advert = bytes(PacketBuilder.create_self_advert(identity, "node").write_to())
    assert classify(advert) == BULK


@pytest.mark.parametrize("packet", [b"", b"\x09"])
def test_unparsable_is_bulk(packet: bytes) -> None:
    assert classify(packet) == BULK


def test_classes_rank_urgent_first() -> None:
    assert URGENT < CHAT < BULK
