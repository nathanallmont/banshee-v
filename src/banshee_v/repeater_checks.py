"""Item 30: which repeaters are in direct range, and how well one of them and we hear each other.

Both packets are standard MeshCore. A discovery request asks the repeaters in range to answer
once each. A trace names one repeater, which sends it back with the signal it heard added. An
answer counts only if it carries the random tag of the request in hand. Discovery answers are not
signed, so they are shown and mapped, never used to route.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from banshee_v.advert import refusal, wait_text
from banshee_v.files import on_disk, write_atomic
from banshee_v.listen import BULK_MAX_QUEUED_S
from banshee_v.marker import ADVERT, read_advert
from banshee_v.switch import TxResult

log = logging.getLogger(__name__)

FIND_GAP_S, FIND_WINDOW_S = 600.0, 20.0
CHECK_GAP_S, CHECK_WINDOW_S = 60.0, 15.0
KEEP_S = 24 * 3600.0
MAX_REPEATERS, MAX_NAMES = 50, 1000
SAVE_NAMES_S = 60.0  # AC16: spares the SD card.

TRACE, CONTROL = 0x09, 0x0B  # MeshCore payload types.
DISCOVER_RESPONSE = 0x90
REPEATER = 0x02  # MeshCore's node type, in adverts and discovery answers.
KEY_BYTES = 32
ANSWER_BYTES = 1 + 1 + 4 + KEY_BYTES  # Kind and node type, signal, tag, key.
# A trace's flags give the bytes per hop as a power of two: 2 is four bytes. Firmware that only
# knows one byte reads the first, which is the same repeater's.
TRACE_FLAGS, TRACE_KEY_BYTES = 2, 4

Send = Callable[[bytes], Awaitable[TxResult | None]]


class CheckRefusedError(Exception):
    """A check the screen asked for did not go; the message says why."""


@dataclass
class _Repeater:
    at: float
    we_heard: float | None = None
    heard_us: float | None = None
    heard_us_at: float | None = None


@dataclass
class _Find:
    tag: bytes
    at: float
    ends: float
    answered: set[str] = field(default_factory=set)


@dataclass
class _Check:
    key: str
    payload: bytes
    at: float
    ends: float
    done: bool = False
    heard_us: float | None = None
    we_heard: float | None = None


def _signal(quarters: int) -> float:
    """MeshCore's one-byte signal: signed quarters of a dB."""
    return (quarters - 256 if quarters > 127 else quarters) / 4


def _level(snr: float | None) -> str:
    return "an unknown level" if snr is None else f"{snr:.1f} dB"


def signal_levels(spreading_factor: int) -> dict[str, float]:
    """The lowest signal, in dB, the screen calls good and OK; anything under OK is weak.

    LoRa's weakest readable signal is -7.5 dB at SF7 and 2.5 dB lower for each step up. OK
    starts 5 dB above that, good 10 dB.
    """
    weakest = 10 - 2.5 * spreading_factor
    return {"good": weakest + 10, "ok": weakest + 5}


class RepeaterChecks:
    def __init__(
        self,
        *,
        held_s: float = BULK_MAX_QUEUED_S,
        on_neighbour: Callable[[str, float | None], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._held_s = held_s  # Item 25 AC4: how long a Bulk packet may be held before it goes.
        self._on_neighbour = on_neighbour
        self._clock, self._wall = clock, wall
        self._repeaters: OrderedDict[str, _Repeater] = OrderedDict()  # By key; oldest heard first.
        self._names: OrderedDict[str, str] = OrderedDict()
        self._names_file: Path | None = None
        self._names_changed = asyncio.Event()
        # AC14: a name from our own nodes' contacts, for a repeater whose advert we have not heard.
        self.contact_name: Callable[[str], str | None] = lambda key: None
        self._find: _Find | None = None
        self._check: _Check | None = None

    def keep_names_in(self, file: Path) -> None:
        """AC13: read the names from file; keep_names_saved writes them there."""
        self._names_file = file
        if not file.exists():
            return
        try:
            saved = json.loads(file.read_text("utf-8"))
            if not isinstance(saved, dict) or not all(
                len(bytes.fromhex(key)) == KEY_BYTES and isinstance(name, str)
                for key, name in saved.items()
            ):
                raise ValueError("not names by 32-byte key")
        except (OSError, ValueError) as err:
            log.warning("repeater names file %s is damaged (%s); starting an empty one", file, err)
            return
        self._names.update(list(saved.items())[-MAX_NAMES:])

    async def keep_names_saved(self, every_s: float = SAVE_NAMES_S) -> None:
        """AC16: write after a change, at most once a period; any last change when cancelled."""
        try:
            while True:
                await self._names_changed.wait()
                await asyncio.sleep(every_s)
                await self._save_names()
        finally:
            if self._names_changed.is_set():
                await self._save_names()

    async def _save_names(self) -> None:
        if self._names_file is None:
            return
        self._names_changed.clear()
        try:
            text = json.dumps(self._names, ensure_ascii=False) + "\n"
            await on_disk(write_atomic, self._names_file, text)
        except BaseException as err:  # AC15: marked as changed again, so it is tried again.
            self._names_changed.set()
            if not isinstance(err, Exception):
                raise
            log.exception("repeater names could not be saved")

    def _name(self, key: str) -> str | None:
        return self._names.get(key) or self.contact_name(key)

    async def find(self, send: Send) -> None:
        """AC1: ask the repeaters in range to answer; CheckRefusedError if it did not go."""
        from openhop_core.protocol.packet_builder import PacketBuilder

        now, before = self._clock(), self._find
        if before is not None and now - before.at < FIND_GAP_S:
            wait = wait_text(FIND_GAP_S - (now - before.at))
            raise CheckRefusedError(f"once in 10 minutes; try again in {wait}")
        tag = secrets.randbits(32)
        packet = PacketBuilder.create_discovery_request(tag, filter_mask=1 << REPEATER)
        # Held before the send, so a second press meanwhile is refused.
        find = self._find = _Find(tag.to_bytes(4, "little"), now, math.inf)
        gone = False
        try:
            find.ends = await self._sent(send, bytes(packet.write_to())) + FIND_WINDOW_S
            gone = True
        finally:
            if not gone:
                self._find = before

    async def check(self, key: str, send: Send) -> None:
        """AC2: trace to one listed repeater and back; CheckRefusedError if it did not go."""
        from openhop_core.protocol.packet_builder import PacketBuilder

        self._drop_old()
        if key not in self._repeaters:
            raise CheckRefusedError("that repeater is not on the list")
        now, before = self._clock(), self._check
        if before is not None and now - before.at < CHECK_GAP_S:
            wait = wait_text(CHECK_GAP_S - (now - before.at))
            raise CheckRefusedError(f"once a minute; try again in {wait}")
        packet = PacketBuilder.create_trace(
            secrets.randbits(32), 0, TRACE_FLAGS, list(bytes.fromhex(key)[:TRACE_KEY_BYTES])
        )
        check = self._check = _Check(key, bytes(packet.payload), now, math.inf)
        gone = False
        try:
            check.ends = await self._sent(send, bytes(packet.write_to())) + CHECK_WINDOW_S
            gone = True
        finally:
            if not gone:
                self._check = before

    async def _sent(self, send: Send, packet: bytes) -> float:
        """Send it; the latest it will have gone on the air."""
        result = await send(packet)
        if result is None:
            raise CheckRefusedError("no role is running to send it")
        if not result.accepted:
            raise CheckRefusedError(f"not sent: {refusal(result)}")
        return self._clock() + (0.0 if result.sent else self._held_s)

    def heard(self, packet: bytes, rssi: int | None, snr: float | None) -> None:
        """Every packet the radio hears: a repeater's advert, or an answer to us (AC3, AC7)."""
        from openhop_core.protocol.packet import Packet

        parsed = Packet()
        try:
            parsed.read_from(packet)
            kind = int(parsed.get_payload_type())
            payload, path = bytes(parsed.get_payload()), bytes(parsed.path)
        except Exception:
            return
        if kind == ADVERT:
            self._advert(packet, direct=not path, snr=snr)
        elif kind == CONTROL and not path:
            self._answer(payload, snr)
        elif kind == TRACE and len(path) == 1:
            self._returned(payload, _signal(path[0]), snr)

    def _advert(self, packet: bytes, *, direct: bool, snr: float | None) -> None:
        advert = read_advert(packet)
        if advert is None or advert.kind != REPEATER:
            return
        key = advert.key.hex()
        if self._names.pop(key, None) != (advert.name or None):
            self._names_changed.set()
        if advert.name:
            self._names[key] = advert.name
            while len(self._names) > MAX_NAMES:
                self._names.popitem(last=False)
        if direct:
            self._in_range(key, snr)

    def _answer(self, payload: bytes, snr: float | None) -> None:
        find = self._find
        if (
            find is None
            or self._clock() >= find.ends
            or len(payload) != ANSWER_BYTES
            or payload[0] != DISCOVER_RESPONSE | REPEATER
            or payload[2:6] != find.tag
        ):
            return
        key = payload[6:].hex()
        if key in find.answered:
            return
        find.answered.add(key)
        self._both_ways(key, _signal(payload[1]), snr, "is in range")

    def _returned(self, payload: bytes, heard_us: float, snr: float | None) -> None:
        check = self._check
        if check is None or check.done or self._clock() >= check.ends or payload != check.payload:
            return
        check.done, check.heard_us, check.we_heard = True, heard_us, snr
        self._both_ways(check.key, heard_us, snr, "answered a signal check")

    def _both_ways(self, key: str, heard_us: float, snr: float | None, what: str) -> None:
        repeater = self._in_range(key, snr)
        repeater.heard_us, repeater.heard_us_at = heard_us, self._clock()
        # By key: a name is the other node's own words, kept out of our log.
        log.info(
            "repeater %s %s: heard us at %s, heard here at %s",
            key[:8],
            what,
            _level(heard_us),
            _level(snr),
        )
        if self._on_neighbour is not None:
            self._on_neighbour(key, snr)

    def _in_range(self, key: str, snr: float | None) -> _Repeater:
        repeater = self._repeaters.pop(key, None) or _Repeater(0.0)
        repeater.at, repeater.we_heard = self._clock(), snr
        self._repeaters[key] = repeater
        while len(self._repeaters) > MAX_REPEATERS:
            self._repeaters.popitem(last=False)
        return repeater

    def _drop_old(self) -> None:
        cutoff = self._clock() - KEEP_S
        while self._repeaters and next(iter(self._repeaters.values())).at <= cutoff:
            self._repeaters.popitem(last=False)

    def _when(self, at: float | None) -> str | None:
        """A time on our steady clock as UTC, for the screen."""
        if at is None:
            return None
        return time.strftime("%H:%M:%S UTC", time.gmtime(self._wall() - (self._clock() - at)))

    def snapshot(self) -> dict[str, Any]:
        """What the console shows; it changes only when something happens."""
        self._drop_old()
        now, find, check = self._clock(), self._find, self._check
        listed = sorted(
            ((self._name(key), key, one) for key, one in self._repeaters.items()),
            key=lambda item: (item[0] or "~", item[1]),
        )
        return {
            "finding": find is not None and now < find.ends,
            "answered": len(find.answered) if find is not None else None,
            "asked_at": self._when(find.at) if find is not None else None,
            "check": None if check is None else self._checked(check, now),
            "repeaters": [
                {
                    "key": key,
                    "name": name,
                    "heard_us": one.heard_us,
                    "heard_us_at": self._when(one.heard_us_at),
                    "we_heard": one.we_heard,
                    "we_heard_at": self._when(one.at),
                }
                for name, key, one in listed
            ],
        }

    def _checked(self, check: _Check, now: float) -> dict[str, Any]:
        waiting = "waiting" if now < check.ends else "no answer"
        return {
            "key": check.key,
            "name": self._name(check.key),
            "state": "answered" if check.done else waiting,
            "heard_us": check.heard_us,
            "we_heard": check.we_heard,
            "at": self._when(check.at),
        }
