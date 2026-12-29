"""Send rules for guests: what a guest may put on the air, decided by banshee-v, not the guest."""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Literal

from banshee_v.classes import confirms

log = logging.getLogger(__name__)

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
        return confirms(kind, payload)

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


class HeardPackets:
    """Item 34 AC7: which packets a radio has heard in the last ten minutes, and how far they had
    come, so that the other site's copy of one is not sent here again."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        # When, whether as a flood, and the fewest repeaters a direct copy still had to pass.
        self._heard: dict[bytes, tuple[float, bool, float]] = {}

    def __len__(self) -> int:
        self._expire()
        return len(self._heard)

    def _expire(self) -> None:
        cutoff = self._clock() - FORGET_AFTER_S
        while self._heard:  # Oldest first.
            key = next(iter(self._heard))
            if self._heard[key][0] > cutoff:
                return
            del self._heard[key]

    def clear(self) -> None:
        self._heard.clear()

    def note(self, packet: bytes) -> None:
        found = _routed(packet)
        if found is None:
            return
        self._expire()
        key, flood, path = found
        _, flooded, left = self._heard.pop(key, (0.0, False, math.inf))
        if flood:
            flooded = True
        else:
            left = min(left, len(path))
        self._heard[key] = (self._clock(), flooded, left)

    def before(self, packet: bytes) -> bool:
        """Heard as a flood, which every repeater passes on; or, for a direct packet, heard when
        it had come at least this far."""
        found = _routed(packet)
        if found is None:
            return False
        self._expire()
        key, flood, path = found
        _, flooded, left = self._heard.get(key, (0.0, False, math.inf))
        return flooded or (not flood and left <= len(path))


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


def _routed(packet: bytes) -> tuple[bytes, bool, list[bytes]] | None:
    """A packet's path-independent hash, whether it floods, and the repeaters it names."""
    from openhop_core.protocol.packet import Packet

    parsed = Packet()
    try:
        parsed.read_from(packet)
        flood = bool(parsed.is_route_flood())
        return bytes(parsed.calculate_packet_hash()), flood, parsed.get_path_hashes()
    except Exception:
        return None


def _flood(packet: bytes) -> tuple[bytes, list[bytes]] | None:
    """The same for a flood; None for the rest."""
    found = _routed(packet)
    return None if found is None or not found[1] else (found[0], found[2])


class HeardFloods:
    """Item 18 AC7: which floods heard in the last ten minutes a second repeater passed on.

    The first copy heard is the one our repeater relays. A later copy that came from another
    repeater means the flood has already been passed on without us.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._first: dict[bytes, tuple[float, bytes]] = {}  # When, and the last repeater on it.
        self._passed_on: set[bytes] = set()

    def __len__(self) -> int:
        self._expire()
        return len(self._first)

    def _expire(self) -> None:
        cutoff = self._clock() - FORGET_AFTER_S
        while self._first:  # Oldest first.
            key = next(iter(self._first))
            if self._first[key][0] > cutoff:
                return
            del self._first[key]
            self._passed_on.discard(key)

    def heard(self, packet: bytes) -> None:
        found = _flood(packet)
        if found is None:
            return
        self._expire()
        key, path = found
        last = path[-1] if path else b""
        first = self._first.setdefault(key, (self._clock(), last))
        if last and last != first[1]:
            self._passed_on.add(key)

    def passed_on(self, key: bytes) -> bool:
        self._expire()
        return key in self._passed_on


SKIP_WINDOW_S = 3600.0
KEPT_S = 24 * SKIP_WINDOW_S
DEFAULT_MAX_HOPS = 4
MAX_HOPS = (1, 64)  # MeshCore's own range; 64 is no limit, as a path holds 63.


class RelayLimits:
    """Item 18: whether a flood the repeater is about to relay is still worth its airtime.

    AC6: not once it has come max_hops hops. AC7: not when another repeater has already passed
    it on. Asked when the guest hands the packet over and again just before it goes on the air,
    since the wait for a quiet channel is often another repeater sending the same flood.
    """

    def __init__(
        self, max_hops: int, heard: HeardFloods, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.max_hops = max_hops
        self.heard = heard
        self._clock = clock
        self._skips: deque[tuple[float, Literal["hop_limit", "already_relayed"]]] = deque()

    def __call__(self, packet: bytes) -> bool:
        found = _flood(packet)
        if found is None or not found[1]:
            return True  # Direct, or the repeater's own: relays carry at least our own hash.
        key, path = found
        if len(path) - 1 >= self.max_hops:  # Less our own, which the guest has added.
            self._skips.append((self._clock(), "hop_limit"))
            log.info("relay skipped: past the %d-hop limit", self.max_hops)
            return False
        if self.heard.passed_on(key):
            self._skips.append((self._clock(), "already_relayed"))
            log.info("relay skipped: another repeater has passed it on")
            return False
        return True

    def skipped(self, window_s: float = SKIP_WINDOW_S) -> dict[str, Any]:
        """Relays skipped in the last hour, or up to a day, by reason."""
        now = self._clock()
        while self._skips and self._skips[0][0] <= now - KEPT_S:
            self._skips.popleft()
        reasons = [reason for at, reason in self._skips if at > now - window_s]
        return {kind: reasons.count(kind) for kind in ("hop_limit", "already_relayed")}


class DirectSends:
    """Item 18 AC8: our own packets sent direct, each a flood avoided.

    Only kinds that flood when no path is known: a zero-hop advert or a trace never would.
    """

    KINDS = (REQ, RESPONSE, TXT_MSG, ACK, PATH, ANON_REQ)

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._sent: deque[float] = deque()

    def note(self, packet: bytes) -> None:
        from openhop_core.protocol.packet import Packet

        parsed = Packet()
        try:
            parsed.read_from(packet)
            avoided = parsed.is_route_direct() and int(parsed.get_payload_type()) in self.KINDS
        except Exception:
            return
        if avoided:
            self._sent.append(self._clock())
            self._expire()

    def _expire(self) -> None:
        cutoff = self._clock() - KEPT_S
        while self._sent and self._sent[0] <= cutoff:
            self._sent.popleft()

    def count(self, window_s: float = SKIP_WINDOW_S) -> int:
        """In the last hour, or up to a day."""
        self._expire()
        cutoff = self._clock() - window_s
        return sum(at > cutoff for at in self._sent)


# One record per service: the switch notes every packet it sends; repeater rules read it.
OWN_PACKETS = OwnPackets()
# And every flood it hears, for the repeater's limits.
HEARD_FLOODS = HeardFloods()
