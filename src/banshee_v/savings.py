"""What compact data, notes and compressed chat saved on the air: the console's Radio savings.

Kept in memory for a day. A saving is against the same thing as text in the same packets, sent
once; airtime is worked out by formula. Each repeater that passes one on saves as much again.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from banshee_v.envelope import COMPACT, NOTE, Kind

HOUR_S = 3600.0
DAY_S = 24 * HOUR_S
WAYS = ("sent", "heard")
CHAT = "chat"  # Item 28: a direct message, which has no kind of its own.
NAMES: dict[Kind | str, str] = {COMPACT: "compact", NOTE: "notes", CHAT: "chat"}


@dataclass(frozen=True)
class _Event:
    at: float
    what: str
    size: int = 0  # Bytes not sent.
    airtime_s: float = 0.0


class Savings:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._events: deque[_Event] = deque()

    def sent(self, kind: Kind | str, size: int, airtime_s: float) -> None:
        self._note(kind, "sent", size, airtime_s)

    def heard(self, kind: Kind | str) -> None:
        self._note(kind, "heard")

    def _note(self, kind: Kind | str, way: str, size: int = 0, airtime_s: float = 0.0) -> None:
        if kind in NAMES:
            self._expire()
            self._events.append(_Event(self._clock(), f"{NAMES[kind]}_{way}", size, airtime_s))

    def _expire(self) -> None:
        cutoff = self._clock() - DAY_S
        while self._events and self._events[0].at <= cutoff:
            self._events.popleft()

    def snapshot(self, window_s: float) -> dict[str, Any]:
        """The last window_s seconds, a day at most."""
        self._expire()
        cutoff = self._clock() - window_s
        events = [event for event in self._events if event.at > cutoff]
        whats = [event.what for event in events]
        return {
            "bytes": sum(event.size for event in events),
            "airtime_s": round(sum(event.airtime_s for event in events), 3),
            **{f"{n}_{way}": whats.count(f"{n}_{way}") for n in NAMES.values() for way in WAYS},
        }
