"""Echo tracking (backlog item 6, issue 25): which repeaters pass on each role's packets.

Every packet a role sends is noted by MeshCore's path-independent packet hash. A copy heard back
on the radio within ECHO_WINDOW_S is an echo: some repeater passed it on. For a flood packet the
last hash in its path is the repeater heard. Only repeats in range of banshee-v's own radio are
heard, so this shows the first hop or two. Counts are kept in memory since the service started;
with a log file, each echo is also appended to it (written once a minute, rotated at a size).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from banshee_v import readers

log = logging.getLogger(__name__)
ECHO_WINDOW_S = 120.0  # How long after a send a copy heard counts as its echo.
TRACE = 0x09  # MeshCore's trace packets carry signal readings in their path; never echoes.
FLUSH_EVERY_S = 60.0  # At most one log write a minute, to spare the SD card.
MAX_LOG_BYTES = 1_000_000  # The log moves to <name>.1 (replacing an older one) past this size.


@dataclass
class Repeater:
    count: int = 0
    last_snr: float | None = None
    best_snr: float | None = None
    last_seen: float = 0.0  # Wall time.


@dataclass
class RoleEchoes:
    sent: int = 0
    echoed: int = 0  # Sent packets heard repeated at least once.
    repeaters: dict[str, Repeater] = field(default_factory=dict)


@dataclass
class _Sent:
    role: str
    at: float
    flood: bool
    path: list[bytes]  # What a flood had come through when we sent it, our own repeater last.
    echoed: bool = False


def _parse(packet: bytes) -> Any:
    from openhop_core.protocol.packet import Packet

    parsed = Packet()
    try:
        parsed.read_from(packet)
        parsed.calculate_packet_hash()
    except Exception:
        return None
    return parsed


class EchoTracker:
    def __init__(
        self,
        log_file: Path | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.log_file = log_file
        self._clock, self._wall = clock, wall
        self._sent: dict[bytes, _Sent] = {}
        self._roles: dict[str, RoleEchoes] = {}
        self._lines: list[str] = []

    def _expire(self) -> None:
        cutoff = self._clock() - ECHO_WINDOW_S
        for key in [k for k, s in self._sent.items() if s.at <= cutoff]:
            del self._sent[key]

    def sent(self, role: str, packet: bytes) -> None:
        """A packet a role put on the air."""
        parsed = _parse(packet)
        if parsed is None or int(parsed.get_payload_type()) == TRACE:
            return
        self._expire()
        key = bytes(parsed.calculate_packet_hash())
        flood = bool(parsed.is_route_flood())
        self._sent[key] = _Sent(role, self._clock(), flood, parsed.get_path_hashes())
        self._roles.setdefault(role, RoleEchoes()).sent += 1

    def heard(self, packet: bytes, rssi: int | None, snr: float | None) -> None:
        """A packet heard on the radio: an echo if it is a copy of one a role sent."""
        if not self._sent:
            return
        parsed = _parse(packet)
        if parsed is None:
            return
        self._expire()
        mine = self._sent.get(bytes(parsed.calculate_packet_hash()))
        if mine is None:
            return
        if mine.flood and mine.path:  # Relayed for another node: only copies of our own count.
            path = parsed.get_path_hashes()
            if len(path) <= len(mine.path) or path[: len(mine.path)] != mine.path:
                return
        stats = self._roles.setdefault(mine.role, RoleEchoes())
        if not mine.echoed:
            mine.echoed = True
            stats.echoed += 1
        hops = int(parsed.get_path_hash_count())
        repeater = None
        if mine.flood and hops:
            repeater = str(parsed.get_path_hashes_hex()[-1]).lower()
            seen = stats.repeaters.setdefault(repeater, Repeater())
            seen.count += 1
            seen.last_seen = self._wall()
            if snr is not None:
                seen.last_snr = snr
                seen.best_snr = snr if seen.best_snr is None else max(seen.best_snr, snr)
        if self.log_file is not None:
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._wall()))
            record = {"at": at, "role": mine.role, "hops": hops, "repeater": repeater}
            self._lines.append(json.dumps({**record, "rssi": rssi, "snr": snr}))

    def snapshot(self, role: str) -> dict[str, Any]:
        """For the role's card: packets sent, how many were heard repeated, and by whom."""
        stats = self._roles.get(role, RoleEchoes())
        repeaters = sorted(stats.repeaters.items(), key=lambda kv: (-kv[1].count, kv[0]))
        return {
            "sent": stats.sent,
            "echoed": stats.echoed,
            "repeaters": [
                {
                    "hash": name,
                    "count": r.count,
                    "last_snr": r.last_snr,
                    "best_snr": r.best_snr,
                    "last_seen": time.strftime("%H:%M UTC", time.gmtime(r.last_seen)),
                }
                for name, r in repeaters
            ],
        }

    def _take(self) -> list[str]:
        lines, self._lines = self._lines, []
        return lines

    def flush(self) -> None:
        """Append the echoes heard since the last flush to the log, rotating it past its size."""
        self._write(self._take())

    def _write(self, lines: list[str]) -> None:
        if self.log_file is None or not lines:
            return
        path = self.log_file
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= MAX_LOG_BYTES:
            path.replace(path.with_name(path.name + ".1"))
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("".join(line + "\n" for line in lines))
        readers.share(path)  # The readers' group may read it; the .1 copy keeps its mode.

    async def keep_flushed(self, every_s: float = FLUSH_EVERY_S) -> None:
        """Flush once a period, and once more when cancelled."""
        try:
            while True:
                await asyncio.sleep(every_s)
                try:
                    await asyncio.to_thread(self._write, self._take())
                except OSError:
                    log.exception("echo log could not be written")
        finally:
            with contextlib.suppress(OSError):
                self.flush()
