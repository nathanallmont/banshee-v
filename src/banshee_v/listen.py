"""Item 25: listen-before-talk rules and the hour's figures for the console (AC5)."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

# MeshCore's own: give up waiting after 4 s, check again about every 200 ms (AC6 defaults).
MAX_WAIT_S = 4.0
RETRY_MS = 200
# AC4: a Bulk packet put back is dropped once it has been queued this long in all.
BULK_MAX_QUEUED_S = 60.0
WINDOW_S = 3600.0
DAY_S = 24 * WINDOW_S

Event = Literal["put_back", "dropped", "scan_failed"]


@dataclass(frozen=True)
class ListenRules:
    """How long a send waits for a quiet channel, and how often it checks again."""

    max_wait_s: float = MAX_WAIT_S
    retry_s: float = RETRY_MS / 1000
    bulk_max_queued_s: float = BULK_MAX_QUEUED_S

    def __post_init__(self) -> None:
        for name in ("max_wait_s", "retry_s", "bulk_max_queued_s"):
            if not getattr(self, name) > 0:
                raise ValueError(f"{name} must be above 0")


@dataclass(frozen=True)
class _Send:
    at: float
    waited_s: float
    busy: bool
    forced: bool


class ListenStats:
    """The last hour of sends and events, and when the channel was busy in the last day; kept in
    memory only (no disk writes)."""

    def __init__(
        self, window_s: float = WINDOW_S, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._window_s = window_s
        self._clock = clock
        self._sends: deque[_Send] = deque()
        self._events: deque[tuple[float, Event]] = deque()
        self._busy_at: deque[float] = deque()

    def sent(self, waited_s: float, *, busy: bool, forced: bool) -> None:
        self._sends.append(_Send(self._clock(), waited_s, busy, forced))
        if busy:
            self._busy_at.append(self._clock())
        self._prune()

    def note(self, event: Event) -> None:
        self._events.append((self._clock(), event))
        self._prune()

    def _prune(self) -> None:
        cutoff = self._clock() - self._window_s
        while self._sends and self._sends[0].at < cutoff:
            self._sends.popleft()
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()
        while self._busy_at and self._busy_at[0] < self._clock() - DAY_S:
            self._busy_at.popleft()

    def snapshot(self) -> dict[str, Any]:
        """AC5: this hour's sends, busy ones, their waits, forced sends and Bulk put back."""
        self._prune()
        busy = [s for s in self._sends if s.busy]
        waits = [s.waited_s for s in busy]
        count = {kind: 0 for kind in ("put_back", "dropped", "scan_failed")}
        for _, kind in self._events:
            count[kind] += 1
        return {
            "sends": len(self._sends),
            "busy": len(busy),
            "busy_day": len(self._busy_at),
            "wait_avg_ms": round(1000 * sum(waits) / len(waits)) if waits else 0,
            "wait_max_ms": round(1000 * max(waits)) if waits else 0,
            "forced": sum(1 for s in self._sends if s.forced),
            **count,
        }
