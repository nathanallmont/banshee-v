"""Item 32: a channel message typed on a companion's tile (docs/requirements/send-a-message.md)."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Any, Protocol

from banshee_v import channels
from banshee_v.advert import refusal, wait_text
from banshee_v.sending import TextTooLongError, channel_room, send_to_channel
from banshee_v.switch import TxResult

log = logging.getLogger(__name__)
MAX_AN_HOUR = 10
HOUR_S = 3600.0
MAX_REMEMBERED = 50  # Confirmations whose answer is kept, for a second press.
ONCE = re.compile(r"[0-9a-f]{32}")


class SayRefusedError(Exception):
    """Nothing was sent; the message says why."""


class SayUnknownError(Exception):
    """It may or may not have been sent."""


def options(companion: Any) -> dict[str, Any]:
    """AC1, AC4: what the tile's forms offer."""
    return {
        "name": companion.prefs.node_name,
        "room": channel_room(companion),
        "channels": channels.options(companion),
    }


def _slot(companion: Any, ref: str) -> tuple[int, str]:
    if (found := channels.find(companion, ref)) is None:
        raise SayRefusedError("Not sent: that channel has changed. Choose it again.")
    return found[0], found[1].name


def _checked(text: str) -> str:
    text = text.strip()
    if not text:
        raise SayRefusedError("Not sent: type a message first.")
    if any(unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp") for ch in text):
        raise SayRefusedError("Not sent: it must be one line of plain text.")
    if text.startswith("!"):  # AC11: a repeater's copy of "!today" would set a bot off.
        raise SayRefusedError("Not sent: a message can't start with !, as bots answer it.")
    return text


class Sayer(Protocol):
    def companion(self) -> Any: ...


class Says:
    """The hour's limit and the confirmations seen; kept across radio restarts."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._sent: dict[str, deque[float]] = {}
        self._once: OrderedDict[tuple[str, ...], asyncio.Task[str]] = OrderedDict()

    async def say(
        self, name: str, role: Sayer, ref: str, text: str, once: str, address: str | None
    ) -> str:
        """What the tile says once it is sent; the same confirmation again gets the same answer
        and sends nothing (AC7)."""
        if not ONCE.fullmatch(once):
            raise SayRefusedError("Not sent: reload the page and try again.")
        key = (name, once, ref, text)
        task = self._once.get(key)
        if task is None:
            task = asyncio.create_task(self._say(name, role, ref, text, address))
            self._once[key] = task
            while len(self._once) > MAX_REMEMBERED:
                self._once.popitem(last=False)
        return await asyncio.shield(task)

    async def _say(self, name: str, role: Sayer, ref: str, text: str, address: str | None) -> str:
        companion = role.companion()
        if companion is None:
            raise SayRefusedError("Not sent: this node is not running.")
        text = _checked(text)
        index, channel = _slot(companion, ref)
        now = self._clock()
        sent = self._sent.setdefault(name, deque())
        while sent and sent[0] <= now - HOUR_S:
            sent.popleft()
        if len(sent) >= MAX_AN_HOUR:
            wait = wait_text(sent[0] + HOUR_S - now)
            raise SayRefusedError(f"Not sent: {MAX_AN_HOUR} messages an hour; try again in {wait}.")
        sent.append(now)  # Held before the send, and given back if nothing went.
        result: TxResult | None = None
        try:
            result = await send_to_channel(companion, index, text)
        except TextTooLongError as err:
            sent.remove(now)
            unit = "byte" if err.over == 1 else "bytes"
            raise SayRefusedError(f"Not sent: it is {err.over} {unit} too long.") from None
        log.info(
            "admin message from %s on %s, %d bytes, from %s: %s",
            name,
            "".join(ch for ch in channel if ch.isprintable()),
            len(text.encode()),
            address,
            "not known" if result is None else result.reason,
        )
        # A modem that gave no answer may still have sent it.
        if result is None or result.reason == "failed":
            raise SayUnknownError("Not known if it was sent: the radio gave no answer.")
        if not result.accepted:
            sent.remove(now)
            raise SayRefusedError(f"Not sent: {refusal(result)}.")
        return "Sent." if result.sent else "Waiting for a quiet channel, then it goes."
