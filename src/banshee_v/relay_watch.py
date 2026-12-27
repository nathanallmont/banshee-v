"""The safety net's listening test: how often a direct message dies at a repeater.

A direct packet names the repeaters still to carry it. Each time one is heard with a repeater next
on its path, that repeater has a turn: its own copy, without its name, should follow. If none does,
the packet probably died there, unless a later repeater's copy shows we only failed to hear it. It
only listens. Counts and repeater ids are kept, never what a packet says or who it is from or to.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from banshee_v.files import write_atomic
from banshee_v.marker import ADVERT, read_advert

log = logging.getLogger(__name__)
WAIT_S = 10.0  # How long a repeater has to pass a packet on.
LONGEST_S = 60.0  # The longest one packet is followed, however many copies come.
KEEP_S = 24 * 3600.0
NORMALLY = 3  # Times heard in KEEP_S for a repeater to count as one we normally hear.
WRITE_EVERY_S = 60.0
# The most kept, so a busy mesh or made-up nodes cannot fill the memory; the oldest go first.
MAX_WAITING, MAX_NODES = 1000, 2000
REPEATER = 2  # MeshCore's node type in an advert.
TRACE, MULTIPART = 0x09, 0x0A  # Their paths, or their bytes, change in other ways on the way.
TO_ONE_NODE = {0x00, 0x01, 0x02, 0x07, 0x08}  # The first byte says who it is for.
VERSION = 1  # Of the file's format.

PASSED_ON, MISSED = "passed_on", "missed_by_us"
COULD, COULD_NOT, UNSURE = "lost_could_help", "lost_could_not_help", "lost_unsure"
CANT_TELL = "cant_tell"
GROUPS = (PASSED_ON, MISSED, COULD, COULD_NOT, UNSURE, CANT_TELL)

Path_ = tuple[bytes, ...]


@dataclass
class _Node:
    at: float
    repeater: bool = False


@dataclass
class _Heard:
    """A node heard straight from its own radio."""

    times: list[float]
    snr: float | None


@dataclass
class _Turn:
    normally_heard: bool
    lost_as: str  # The group it goes in if nothing more is heard.


@dataclass
class _Packet:
    raw: bytes
    until: float
    at_most: float
    paths: set[Path_] = field(default_factory=set)
    turns: dict[Path_, _Turn] = field(default_factory=dict)


def _ends(path: Path_, whole: Path_) -> bool:
    """Whether path is what is left of whole once its first repeaters have passed it on."""
    return len(path) < len(whole) and whole[len(whole) - len(path) :] == path


class RelayWatch:
    def __init__(
        self,
        file: Path | None = None,
        *,
        least_snr: float,
        own_keys: Callable[[], Iterable[bytes]] = tuple,
        we_sent: Callable[[bytes], bool] = lambda packet: False,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        """least_snr is the weakest signal that says a node would hear us too; we_sent tells a
        packet our own radio has sent, whoever wrote it."""
        self._file = file
        self._least_snr = least_snr
        self._own_keys, self._we_sent = own_keys, we_sent
        self._clock, self._wall = clock, wall
        self._since = clock()
        self._nodes: OrderedDict[bytes, _Node] = OrderedDict()
        self._heard: OrderedDict[bytes, _Heard] = OrderedDict()
        self._waiting: OrderedDict[bytes, _Packet] = OrderedDict()
        self._turns: Counter[str] = Counter()
        self._by_repeater: dict[str, Counter[str]] = {}
        self._packets: Counter[str] = Counter()
        self._both = 0  # Turns where the repeater and a later one were both heard.

    def heard(self, packet: bytes, rssi: int | None, snr: float | None) -> None:
        from openhop_core.protocol.packet import Packet

        self._judge()
        parsed = Packet()
        try:
            parsed.read_from(packet)
            kind = int(parsed.get_payload_type())
            flood = bool(parsed.is_route_flood())
            path: Path_ = tuple(bytes(hop) for hop in parsed.get_path_hashes())
            payload = bytes(parsed.get_payload())
            key = bytes(parsed.calculate_packet_hash())
        except Exception:
            return
        if kind in (TRACE, MULTIPART):
            return
        if kind == ADVERT:
            self._advert(packet, straight=flood and not path, snr=snr)
        if flood:
            if path:
                self._note_heard(self._who(path[-1], repeaters=True), snr)
            return
        self._direct(packet, key, path, payload[:1] if kind in TO_ONE_NODE else b"")

    def _direct(self, packet: bytes, key: bytes, path: Path_, to: bytes) -> None:
        found = self._waiting.get(key)
        if found is None:
            if not path or self._we_sent(packet):
                return  # No repeater has it to carry, or our own radio had a part in it.
            found = _Packet(packet, self._clock() + WAIT_S, self._clock() + LONGEST_S)
            self._waiting[key] = found
            while len(self._waiting) > MAX_WAITING:
                self._waiting.popitem(last=False)
                self._packets["dropped"] += 1
        if path in found.paths:
            return
        found.paths.add(path)
        if not path or self._is_own(path[0]):
            return
        # Judged now, so what the repeater then does cannot sway which turns count.
        found.turns[path] = _Turn(self._normally_heard(path[0]), self._reach(path, to))
        found.until = min(
            self._clock() + WAIT_S, found.at_most
        )  # A later repeater has its own time to answer.

    def _advert(self, packet: bytes, *, straight: bool, snr: float | None) -> None:
        advert = read_advert(packet)
        if advert is None:
            return
        self._nodes.pop(advert.key, None)
        self._nodes[advert.key] = _Node(self._clock(), advert.kind == REPEATER)
        while len(self._nodes) > MAX_NODES:
            self._nodes.popitem(last=False)
        if straight:
            self._note_heard(advert.key, snr)

    def _is_own(self, hop: bytes) -> bool:
        return any(bytes(key).startswith(hop) for key in self._own_keys())

    def _who(self, hop: bytes, *, repeaters: bool) -> bytes | None:
        """The one node this short id fits: its key, the id itself if we know of none, or None if
        it fits several."""
        cutoff = self._clock() - KEEP_S
        while self._nodes and next(iter(self._nodes.values())).at <= cutoff:
            self._nodes.popitem(last=False)
        fits = [
            key
            for key, node in self._nodes.items()
            if key.startswith(hop) and (node.repeater or not repeaters)
        ]
        if len(fits) > 1:
            return None
        return fits[0] if fits else hop

    def _note_heard(self, who: bytes | None, snr: float | None) -> None:
        if who is None:
            return
        now = self._clock()
        old = self._heard.pop(who, None)
        times = [*(old.times if old is not None else []), now][-NORMALLY:]
        self._heard[who] = _Heard(times, old.snr if snr is None and old is not None else snr)
        while len(self._heard) > MAX_NODES:
            self._heard.popitem(last=False)

    def _normally_heard(self, hop: bytes) -> bool:
        who = self._who(hop, repeaters=True)
        found = self._heard.get(who) if who is not None else None
        cutoff = self._clock() - KEEP_S
        return found is not None and len(found.times) == NORMALLY and found.times[0] > cutoff

    def _reach(self, path: Path_, to: bytes) -> str:
        """Whether we could have carried it to the stop after the repeater whose turn it is."""
        last = len(path) == 1
        stop = to if last else path[1]
        if not stop:
            return UNSURE  # A confirmation does not say who it is for.
        if self._is_own(stop):
            return COULD
        who = self._who(stop, repeaters=not last)
        if who is None or (last and who == stop):
            return UNSURE  # Fits several nodes, or one we know nothing of.
        found = self._heard.get(who)
        if found is None or found.times[-1] <= self._clock() - KEEP_S:
            return COULD_NOT
        return COULD if found.snr is not None and found.snr >= self._least_snr else COULD_NOT

    def _judge(self) -> None:
        """Count every packet whose repeaters have had their time."""
        now = self._clock()
        for key in [key for key, packet in self._waiting.items() if packet.until <= now]:
            packet = self._waiting.pop(key)
            if self._we_sent(packet.raw):
                continue  # Our own repeater passed it on, so its copies are not the mesh's alone.
            groups = {self._count(path, turn, packet.paths) for path, turn in packet.turns.items()}
            if groups - {CANT_TELL}:
                self._packets["judged"] += 1
            for lost in groups & {COULD, COULD_NOT, UNSURE}:
                self._packets[lost] += 1

    def _count(self, path: Path_, turn: _Turn, heard: set[Path_]) -> str:
        passed_on = path[1:] in heard
        later = any(_ends(other, path[1:]) for other in heard)
        if not turn.normally_heard:
            group = CANT_TELL
        elif passed_on:
            group = PASSED_ON
            self._both += later
        else:
            group = MISSED if later else turn.lost_as
        self._turns[group] += 1
        repeater = path[0].hex()
        if repeater in self._by_repeater or len(self._by_repeater) < MAX_NODES:
            self._by_repeater.setdefault(repeater, Counter())[group] += 1
        return group

    def report(self) -> dict[str, Any]:
        """The counts so far; README documents the fields."""
        self._judge()
        later = self._turns[MISSED] + self._both
        return {
            "version": VERSION,
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._wall())),
            "running_s": round(self._clock() - self._since),
            "packets": {
                name: self._packets[name]
                for name in ("judged", COULD, COULD_NOT, UNSURE, "dropped")
            },
            "turns": {group: self._turns[group] for group in GROUPS},
            "both_heard": self._both,
            "missed_part": self._turns[MISSED] / later if later else None,
            "repeaters": {
                repeater: dict(sorted(counts.items()))
                for repeater, counts in sorted(self._by_repeater.items())
            },
        }

    def _save(self, report: dict[str, Any]) -> None:
        if self._file is not None:
            # In memory (/run) and rewritten often: no fsync, as the health file.
            write_atomic(self._file, json.dumps(report) + "\n", fsync=False, shared=True)

    async def keep_written(self) -> None:
        """Write the file now and once a period; a failure is logged and tried again."""
        while True:
            try:
                await asyncio.to_thread(self._save, self.report())
            except Exception:
                log.exception("the relay watch could not be written")
            await asyncio.sleep(WRITE_EVERY_S)
