"""Item 20 AC10: the last compact message from each sender, for the console.

In memory only, as it may say where someone is; nothing here is logged or written to disk.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from banshee_v import compact
from banshee_v.envelope import COMPACT, Message, Source

KEEP_S = 24 * 3600.0
MAX_SENDERS = 50


@dataclass(frozen=True)
class _Heard:
    at: float
    report: compact.Report


class Reports:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._clock, self._wall = clock, wall
        # By channel key and sender, oldest first; None and the whole key for one sent to a node
        # of ours, which proves its sender. So nobody can overwrite what came another way.
        self._heard: OrderedDict[tuple[bytes | None, bytes], _Heard] = OrderedDict()

    def heard(self, source: Source, message: Message, _to: bytes | None) -> None:
        if message.kind is not COMPACT:
            return
        where, key = source
        report = compact.unpack(message.data)
        sender = (None, key) if where == "node" else (key, report.sender)
        self._heard.pop(sender, None)
        self._heard[sender] = _Heard(self._clock(), report)
        while len(self._heard) > MAX_SENDERS:
            self._heard.popitem(last=False)

    def snapshot(
        self, channels: Mapping[bytes, str], nodes: Callable[[], Mapping[str, str]]
    ) -> list[dict[str, Any]]:
        """Newest first; channels are those still held, nodes the names known, by key in hex."""
        cutoff = self._clock() - KEEP_S
        while self._heard and next(iter(self._heard.values())).at <= cutoff:
            self._heard.popitem(last=False)
        shown = [
            (channel, sender, one)
            for (channel, sender), one in reversed(self._heard.items())
            if channel is None or channel in channels
        ]
        if not shown:
            return []
        names = nodes()
        return [
            {
                **compact.named(sender, names.items()),
                "channel": None if channel is None else channels[channel],
                "at": self._when(one.at),
                **compact.to_json(one.report),
            }
            for channel, sender, one in shown
        ]

    def _when(self, at: float) -> str:
        return time.strftime("%H:%M:%S UTC", time.gmtime(self._wall() - (self._clock() - at)))
