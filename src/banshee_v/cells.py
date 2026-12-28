"""Item 34 AC2 and AC3 (docs/requirements/routed-mesh.md): who is in the other site's cell, and
which packets heard here could be for them.

A cell is what one site's radio hears. A node is listed from its own signed advert, so a site
cannot invent one, and MeshCore's packets name who they are for by one byte of the key: what is
decided here is that a packet could be for a listed node, not that it is.
"""

from __future__ import annotations

import time
from collections import Counter, OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass

from banshee_v.link_sends import ADVERT, packet_of
from banshee_v.marker import read_advert

# MeshCore's repeaters advert every 47 hours, so one missed advert drops nobody.
KEEP_S = 4 * 24 * 3600.0
MAX_NODES = 1000
STAMP = slice(32, 36)  # When the node says it made the advert, by its own clock.
MIN_ADVERT = 32 + 4 + 64 + 1
MAX_PAYLOAD = 184  # MeshCore's.

REQUEST, RESPONSE, TEXT, ACK, LOGIN, PATH, MULTIPART = 0, 1, 2, 3, 7, 8, 10
CHAT_NODE, REPEATER, ROOM = 1, 2, 3
SERVERS = frozenset({REPEATER, ROOM})
ADDRESSED = frozenset({REQUEST, RESPONSE, TEXT, LOGIN, PATH})
CONFIRM_S = 60.0  # How long a message that came over may be confirmed.
MAX_AWAITED = 64


@dataclass(frozen=True)
class Listed:
    at: float  # When it was last heard, by our clock.
    stamp: int
    kind: int
    payload: bytes  # The advert.
    name: str = ""  # The node's own words.


class Heard:
    """The nodes one site hears, the latest heard last."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._nodes: OrderedDict[bytes, Listed] = OrderedDict()

    def note(self, payload: bytes, age_s: float = 0.0) -> None:
        """One advert, listed if it is genuine and newer than the last from that node: an old one
        played again keeps nobody listed."""
        if not MIN_ADVERT <= len(payload) <= MAX_PAYLOAD or age_s >= KEEP_S:
            return
        key, stamp = payload[:32], int.from_bytes(payload[STAMP], "little")
        known = self.nodes().get(key)
        if known is not None and stamp <= known.stamp:
            return
        found = read_advert(bytes(packet_of(ADVERT, payload).write_to()))
        if found is None:
            return
        self._nodes[key] = Listed(
            self._clock() - age_s, stamp, found.kind, payload, found.name or ""
        )
        while len(self._nodes) > MAX_NODES:
            del self._nodes[min(self._nodes, key=lambda k: self._nodes[k].at)]

    def nodes(self) -> dict[bytes, Listed]:
        cutoff = self._clock() - KEEP_S
        for key in [k for k, node in self._nodes.items() if node.at <= cutoff]:
            del self._nodes[key]
        return dict(self._nodes)

    def minutes_since(self, node: Listed) -> int:
        return max(0, int((self._clock() - node.at) / 60))

    def clear(self) -> None:
        self._nodes.clear()


class Tally:
    """AC12: how many of each thing in the last day, in parts of ten minutes so it stays small."""

    PART_S, PARTS = 600.0, 144

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._parts: deque[tuple[int, Counter[str]]] = deque()

    def _now(self) -> int:
        now = int(self._clock() // self.PART_S)
        while self._parts and self._parts[0][0] <= now - self.PARTS:
            self._parts.popleft()
        return now

    def note(self, what: str) -> None:
        now = self._now()
        if not self._parts or self._parts[-1][0] != now:
            self._parts.append((now, Counter()))
        self._parts[-1][1][what] += 1

    def day(self) -> dict[str, int]:
        self._now()
        total: Counter[str] = Counter()
        for _, part in self._parts:
            total.update(part)
        return dict(total)

    def clear(self) -> None:
        self._parts.clear()


def may_cross(kind: int, payload: bytes) -> bool:
    """AC3: the kinds of packet that ever cross, whoever they are for."""
    if kind in ADDRESSED:
        return len(payload) >= 4
    return kind == ACK or (kind == MULTIPART and payload[:1] != b"" and payload[0] & 0x0F == ACK)


class Crossing:
    """AC3: whether a packet heard here could be for a node at the other site."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._awaited: OrderedDict[bytes, float] = OrderedDict()

    def came_over(self, kind: int, payload: bytes) -> None:
        """A packet from the other site is about to be sent here: a message may be confirmed."""
        if kind == TEXT:
            self._awaited[payload] = self._clock() + CONFIRM_S
            self._awaited.move_to_end(payload)
            while len(self._awaited) > MAX_AWAITED:
                self._awaited.popitem(last=False)

    def could_be_for(self, there: dict[int, set[int]], kind: int, payload: bytes) -> bool:
        """there: the kinds of node listed at the other site, by the first byte of their keys."""
        if not may_cross(kind, payload):
            return False
        if kind in ADDRESSED:
            kinds = there.get(payload[0], set())
            return bool(kinds & SERVERS) if kind in (REQUEST, LOGIN) else bool(kinds)
        # A confirmation names nobody: all that can be asked is whether one is awaited there.
        now = self._clock()
        return any(until > now for until in self._awaited.values())
