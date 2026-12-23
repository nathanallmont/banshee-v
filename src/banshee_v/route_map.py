"""Item 18 (docs/requirements/route-planner.md): a map of the mesh from the packets heard.

A flood packet's path lists the repeaters that passed it on, in order, so each pair of neighbours
on it is a link, and the last one is the repeater heard here. An advert also names its sender by
whole key, which gives that node a path. A direct packet's path is the route still to go, not the
one taken, and a trace's holds signal readings, so neither is read. No airtime is spent. The map
is kept in memory since the service started and written once a minute for other programs to read
(README has the format).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from banshee_v.files import write_atomic
from banshee_v.marker import ADVERT, read_advert

log = logging.getLogger(__name__)
KEEP_S = 24 * 3600.0  # AC2: what has not been heard for this long is dropped.
WRITE_EVERY_S = 60.0
# The most kept, so made-up nodes and paths cannot fill the memory; the oldest heard go first.
MAX_NODES, MAX_LINKS, MAX_PATHS = 1000, 4000, 8
TRACE = 0x09
HERE = "banshee-v"  # The far end of a link our own radio heard.
VERSION = 1  # Of the file's format.

Path_ = tuple[str, ...]
K = TypeVar("K", bound=Hashable)


@dataclass
class _Seen:
    at: float
    snr: float | None = None


@dataclass
class _Node(_Seen):
    name: str | None = None
    paths: OrderedDict[Path_, _Seen] = field(default_factory=OrderedDict)

    def best(self) -> tuple[Path_, _Seen]:
        """The path with the fewest hops, then the latest heard."""
        return min(self.paths.items(), key=lambda item: (len(item[0]), -item[1].at))


def _note(kept: OrderedDict[K, _Seen], key: K, at: float, snr: float | None, limit: int) -> None:
    """Mark key as heard now, keeping its last known SNR when this packet has none."""
    old = kept.pop(key, None)
    kept[key] = _Seen(at, old.snr if snr is None and old is not None else snr)
    while len(kept) > limit:
        kept.popitem(last=False)


def _expire(kept: OrderedDict[K, Any], cutoff: float) -> None:
    """Drop the entries last heard at cutoff or before; the oldest are first."""
    while kept and next(iter(kept.values())).at <= cutoff:
        kept.popitem(last=False)


class RouteMap:
    def __init__(
        self,
        file: Path | None = None,
        *,
        is_ours: Callable[[bytes], bool] = lambda packet: False,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._file = file
        self._is_ours = is_ours
        self._clock, self._wall = clock, wall
        self._nodes: OrderedDict[str, _Node] = OrderedDict()
        self._links: OrderedDict[tuple[str, str], _Seen] = OrderedDict()
        self._ours: set[str] = set()  # Our own nodes, once an advert of theirs is heard back.

    def heard(self, packet: bytes, rssi: int | None, snr: float | None) -> None:
        """AC1: add what one packet heard on the radio shows."""
        from openhop_core.protocol.packet import Packet

        parsed = Packet()
        try:
            parsed.read_from(packet)
            kind = int(parsed.get_payload_type())
            flood = bool(parsed.is_route_flood())
            path: Path_ = tuple(str(hop).lower() for hop in parsed.get_path_hashes_hex())
        except Exception:
            return  # Unreadable: the map stays as it is.
        if kind == TRACE or (path and not flood):
            return
        stops = list(path)
        if kind == ADVERT:
            advert = read_advert(packet)
            if advert is None:
                return  # Damaged or forged: its path is no better.
            key = advert.key.hex()
            if self._is_ours(packet):
                self._ours.add(key)
            else:
                self._note_node(key, advert.name, path, snr)
                stops.insert(0, key)
        if not stops:
            return
        now = self._clock()
        stops.append(HERE)
        for start, end in itertools.pairwise(stops):
            if start != end:  # Two repeaters may share a short hash.
                _note(self._links, (start, end), now, snr if end == HERE else None, MAX_LINKS)

    def neighbour(self, key: str, snr: float | None) -> None:
        """Item 30 AC9: a repeater that answered us directly, so no hops away."""
        node = self._nodes.get(key)
        self._note_node(key, node.name if node is not None else None, (), snr)
        _note(self._links, (key, HERE), self._clock(), snr, MAX_LINKS)

    def route_to(self, key: str, least_snr: float) -> Path_ | None:
        """Item 31: the repeaters to a node from here, in order, or None if no route will do.

        The way it was heard, turned round. A last hop that reached us under least_snr is
        unlikely to carry our weaker side, and a route through our own node starts nowhere.
        """
        self._drop_old()
        node = self._nodes.get(key)
        if node is None:
            return None
        usable = [
            (len(path), -seen.at, path)
            for path, seen in node.paths.items()
            if (seen.snr is None or seen.snr >= least_snr)
            and not any(own.startswith(hop) for own in self._ours for hop in path)
        ]
        return tuple(reversed(min(usable)[2])) if usable else None

    def _note_node(self, key: str, name: str | None, path: Path_, snr: float | None) -> None:
        now = self._clock()
        node = self._nodes.pop(key, None) or _Node(now)
        node.at, node.name = now, name
        _note(node.paths, path, now, snr, MAX_PATHS)
        self._nodes[key] = node
        while len(self._nodes) > MAX_NODES:
            self._nodes.popitem(last=False)

    def _drop_old(self) -> None:
        cutoff = self._clock() - KEEP_S
        _expire(self._links, cutoff)
        _expire(self._nodes, cutoff)
        for node in self._nodes.values():
            _expire(node.paths, cutoff)

    def _when(self, at: float) -> str:
        """A time on our steady clock as UTC, right even if the host's clock was set since."""
        heard = self._wall() - (self._clock() - at)
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(heard))

    def report(self) -> dict[str, Any]:
        """The map as the file holds it; README documents the fields."""
        self._drop_old()
        nodes = []
        for key, node in self._nodes.items():
            path, seen = node.best()
            nodes.append(
                {
                    "key": key,
                    "name": node.name,
                    "path": list(path),
                    "hops": len(path),
                    "snr": seen.snr,
                    "last_heard": self._when(node.at),
                }
            )
        links = [
            {"from": start, "to": end, "snr": seen.snr, "last_heard": self._when(seen.at)}
            for (start, end), seen in self._links.items()
        ]
        return {
            "version": VERSION,
            "time": self._when(self._clock()),
            "nodes": nodes,
            "links": links,
        }

    def write(self) -> None:
        self._save(self.report())

    def _save(self, report: dict[str, Any]) -> None:
        if self._file is None:
            return
        # Rewritten often and in memory (/run): no fsync, as the health file.
        text = json.dumps(report, ensure_ascii=False) + "\n"
        write_atomic(self._file, text, fsync=False, shared=True)

    async def keep_written(self, every_s: float | None = None) -> None:
        """AC3: write the file now and once a period; a failure is logged and tried again (AC9)."""
        while True:
            try:
                await asyncio.to_thread(self._save, self.report())
            except Exception:
                log.exception("route map could not be written")
            await asyncio.sleep(WRITE_EVERY_S if every_s is None else every_s)
