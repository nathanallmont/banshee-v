"""Item 14: who tried to reach a companion and was refused, and two apps pushing each other off.

Kept in memory only, and small: it is for the admin screen, and never decides who gets in.
"""

from __future__ import annotations

import ipaddress
import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from banshee_v.network import home_network

log = logging.getLogger(__name__)
DAY_S = 86_400.0
SWAP_S = 600.0  # Two apps are pushing each other off after SWAPS changes in this long.
SWAPS = 3
ROWS = 5
PAIRS = 10
LOG_S = 600.0  # One log line per address in this long, and LOG_LINES for all of them.
LOG_LINES = 10


def plain(address: str | None) -> str | None:
    """The address in one form: no zone, and IPv4 as IPv4; None if it is not an address."""
    try:
        ip = ipaddress.ip_address((address or "").split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return str(ip)


@dataclass(eq=False)
class App:
    """One connection: its address, and the app's own name once it has given it."""

    address: str
    name: str | None = None

    @property
    def here(self) -> bool:
        """Whether it runs on this computer; no if its address is not known."""
        address = plain(self.address)
        return address is not None and ipaddress.ip_address(address).is_loopback

    def label(self) -> str:
        """The app by its own name, and its address if it is on another machine."""
        name = self.name or "An app"
        return name if self.here else f"{name} · {self.address}"


@dataclass
class _Refused:
    tries: int = 0
    at: float = 0.0
    wall: float = 0.0
    logged_at: float | None = None
    unlogged: int = 0


class _Swaps:
    """The changes between one pair of apps."""

    def __init__(self) -> None:
        self.at: deque[float] = deque(maxlen=SWAPS)
        self.fighting = False
        self.labels: list[str] = []


class Connections:
    """One companion's refused addresses and changes of app."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._clock = clock
        self._wall = wall
        self._refused: dict[str, _Refused] = {}
        self._swaps: dict[frozenset[str], _Swaps] = {}
        self._lines: deque[float] = deque(maxlen=LOG_LINES)

    def refuse(self, address: str | None, port: int | None = None) -> None:
        """AC1, AC7: note one refused try; the log gets a line now and then, not one a try."""
        now = self._clock()
        self._expire(now)
        key = plain(address) or "an unknown address"
        row = self._refused.pop(key, None) or _Refused()
        self._refused[key] = row  # Newest last.
        row.tries, row.at, row.wall = row.tries + 1, now, self._wall()
        while len(self._refused) > ROWS:
            del self._refused[next(iter(self._refused))]
        self._log(key, row, port, now)

    def _log(self, address: str, row: _Refused, port: int | None, now: float) -> None:
        full = len(self._lines) == LOG_LINES and now - self._lines[0] < LOG_S
        if full or (row.logged_at is not None and now - row.logged_at < LOG_S):
            row.unlogged += 1
            return
        more = f" ({row.unlogged + 1} more tries)" if row.logged_at is not None else ""
        log.warning("companion port %s refused a client from %s%s", port, address, more)
        row.logged_at, row.unlogged = now, 0
        self._lines.append(now)

    def _expire(self, now: float) -> None:
        for address in [a for a, row in self._refused.items() if now - row.at > DAY_S]:
            del self._refused[address]

    def refused(self) -> list[dict[str, Any]]:
        """AC1, AC4: newest first; home says whether it may be allowed."""
        self._expire(self._clock())
        return [
            {"address": a, "last": row.wall, "tries": row.tries, "home": home_network(a)}
            for a, row in reversed(self._refused.items())
        ]

    def can_allow(self, address: str) -> bool:
        """AC8: only a home-network address on the refused list."""
        self._expire(self._clock())
        return address in self._refused and home_network(address)

    def forget(self, address: str) -> None:
        self._refused.pop(address, None)

    def replaced(self, old: App, new: App) -> None:
        """AC5, AC6: new took the connection from old while old still had it.

        Apps are told apart by address, or on one address by the names they give.
        """
        if old.address != new.address:
            pair = frozenset((old.address, new.address))
        elif old.name and new.name and old.name != new.name:
            pair = frozenset((f"{old.address} {old.name}", f"{new.address} {new.name}"))
        else:
            return
        now = self._clock()
        self._drop_quiet(now)
        swaps = self._swaps.pop(pair, None) or _Swaps()
        self._swaps[pair] = swaps  # Newest last.
        while len(self._swaps) > PAIRS:
            del self._swaps[next(iter(self._swaps))]
        swaps.at.append(now)
        swaps.labels = sorted((old.label(), new.label()))
        if len(swaps.at) == SWAPS and now - swaps.at[0] <= SWAP_S:
            swaps.fighting = True

    def _drop_quiet(self, now: float) -> None:
        for pair in [p for p, s in self._swaps.items() if now - s.at[-1] > SWAP_S]:
            del self._swaps[pair]

    def swapping(self) -> list[str] | None:
        """The two apps pushing each other off now, or None."""
        self._drop_quiet(self._clock())
        fights = [s for s in self._swaps.values() if s.fighting]
        return max(fights, key=lambda s: s.at[-1]).labels if fights else None
