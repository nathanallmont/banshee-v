"""Item 39's listening test: how often only damaged copies of a message reach us.

The radio drops a packet that arrives damaged and only counts it. Asked for that count often, and
set beside the good packets heard, it shows how much is lost that several damaged copies might
have given back. It only listens and keeps counts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter, OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from banshee_v.files import write_atomic

log = logging.getLogger(__name__)
ASK_EVERY_S = 5.0
WRITE_EVERY_S = 60.0
COPIES_S = 60.0  # How long copies of one packet may keep coming.
MOST = 3  # Copies of a packet are counted as 1, 2, or this many and more.
MAX_PACKETS = 2000  # Followed at once, so a busy mesh cannot fill the memory.
VERSION = 1  # Of the file's format.


class DamageWatch:
    def __init__(
        self,
        file: Path | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._file, self._clock, self._wall = file, clock, wall
        self._since = clock()
        self._radio: Any = None
        self._reports: bool | None = None  # Whether the radio can say; None until one is there.
        self._last: tuple[float, int] | None = None  # When it last said, and its count.
        self._measured_s = 0.0
        self._good_now = 0  # Good packets since the radio last said.
        self._good_before = True  # The time before the first answer is unknown.
        self._waiting = 0  # Damaged, with nothing good beside them so far.
        self._run = 0  # Damaged alone, in answers that follow each other.
        self._counts: Counter[str] = Counter()
        self._packets: OrderedDict[bytes, tuple[float, int]] = OrderedDict()
        self._copies: Counter[int] = Counter()

    def attach(self, radio: Any) -> None:
        """The radio now in use, or None while there is none; its count starts afresh."""
        self._radio = radio
        if radio is not None:
            self._reports = getattr(radio, "get_modem_status", None) is not None
        self._lose_track()

    def heard(self, packet: bytes, rssi: int | None = None, snr: float | None = None) -> None:
        from openhop_core.protocol.packet import Packet

        self._good_now += 1
        self._counts["good"] += 1
        parsed = Packet()
        try:
            parsed.read_from(packet)
            key = bytes(parsed.calculate_packet_hash())
        except Exception:
            return
        first, copies = self._packets.get(key, (self._clock(), 0))
        self._packets[key] = (first, copies + 1)
        self._settle(self._clock() - COPIES_S)

    def _settle(self, before: float) -> None:
        """Count the packets whose copies have had their time, and the oldest past the limit."""
        while self._packets:
            key, (first, copies) = next(iter(self._packets.items()))
            if first > before and len(self._packets) <= MAX_PACKETS:
                return
            del self._packets[key]
            self._copies[min(copies, MOST)] += 1

    def _lose_track(self) -> None:
        """What happened since the last answer is unknown, so nothing beside it counts as alone."""
        self._last = None
        self._waiting = self._good_now = 0
        self._good_before = True
        self._end_run()

    def _end_run(self) -> None:
        if self._run:
            self._counts["alone_runs"] += 1
            self._counts["several_alone_runs"] += self._run > 1
        self._run = 0

    def told(self, damaged: int) -> None:
        """The radio's own count of damaged packets, since it started."""
        now, last = self._clock(), self._last
        self._last = (now, damaged)
        if last is None or damaged < last[1]:  # The first answer, or the radio has restarted.
            self._lose_track()
            self._last = (now, damaged)
            return
        self._measured_s += now - last[0]
        new, good = damaged - last[1], self._good_now > 0
        self._counts["damaged"] += new
        if good:  # The answer before had good ones after it, so its damage was not alone.
            self._end_run()
        elif self._waiting:
            self._counts["damaged_alone"] += self._waiting
            self._run += self._waiting
        else:
            self._end_run()
        self._waiting = 0 if good or self._good_before else new
        self._good_before, self._good_now = good, 0

    async def ask(self) -> None:
        """Ask the radio once; no answer means the time since the last one is unknown."""
        ask = getattr(self._radio, "get_modem_status", None)
        if ask is None:
            return
        radio, status = self._radio, await ask()
        if radio is not self._radio:
            return  # Restarted while we waited.
        if status is None:
            self._lose_track()
        else:
            self.told(int(status["crc_errors"]))

    def report(self) -> dict[str, Any]:
        """The counts so far; README documents the fields."""
        self._settle(self._clock() - COPIES_S)
        return {
            "version": VERSION,
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._wall())),
            "running_s": round(self._clock() - self._since),
            "measured_s": round(self._measured_s),
            "radio_reports": self._reports,
            **{
                name: self._counts[name]
                for name in ("good", "damaged", "damaged_alone", "alone_runs", "several_alone_runs")
            },
            "copies": {str(copies): self._copies[copies] for copies in range(1, MOST + 1)},
        }

    def _save(self, report: dict[str, Any]) -> None:
        if self._file is not None:
            # In memory (/run) and rewritten often: no fsync, as the health file.
            write_atomic(self._file, json.dumps(report) + "\n", fsync=False, shared=True)

    async def run(self) -> None:
        """Ask and write until cancelled; a failure is logged once until it works again."""
        failing, written = False, float("-inf")
        while True:
            try:
                await self.ask()
                if self._clock() - written >= WRITE_EVERY_S:
                    await asyncio.to_thread(self._save, self.report())
                    written = self._clock()
                failing = False
            except Exception:
                self._lose_track()
                if not failing:
                    log.exception("the damage watch failed; it goes on trying")
                failing = True
            await asyncio.sleep(ASK_EVERY_S)
