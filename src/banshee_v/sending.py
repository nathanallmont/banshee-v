"""One send in hand through openHop's companion: its class reaches the radio, and its own answer
comes back, whatever else the companion sends meanwhile (items 27 and 32)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from banshee_v.classes import CHAT, Class
from banshee_v.switch import TxResult, VirtualRadio

MAX_TEXT_BYTES = 160  # MeshCore's own limit on a message.


@dataclass
class Ask:
    klass: Class
    result: TxResult | None = None
    number: int | None = None  # The confirmation a direct message will get.


_ASK: ContextVar[Ask | None] = ContextVar("banshee_v_send", default=None)


def in_hand() -> Ask | None:
    return _ASK.get()


@contextmanager
def asking(klass: Class) -> Iterator[Ask]:
    """What is sent inside goes at this class, and leaves its answer on what this gives."""
    ask = Ask(klass)
    token = _ASK.set(ask)
    try:
        yield ask
    finally:
        _ASK.reset(token)


class AskingRadio:
    """A role's radio, with each send asked for at its class; the rest goes as before."""

    def __init__(self, radio: VirtualRadio) -> None:
        self._radio = radio

    def __getattr__(self, name: str) -> Any:
        return getattr(self._radio, name)

    async def send(self, data: bytes) -> Mapping[str, Any] | None:
        ask = in_hand()
        if ask is None:  # MeshCore's own ACKs, paths and adverts, and a connected app's sends.
            return await self._radio.send(data)
        sent = await self._radio.send(data, klass=ask.klass)
        ask.result = self._radio.last_result
        return sent


class TextTooLongError(ValueError):
    def __init__(self, over: int) -> None:
        super().__init__(f"the text must fit in {MAX_TEXT_BYTES} bytes")
        self.over = over


def channel_room(companion: Any) -> int:
    """The bytes left for text on a channel, after the node's name, a colon and a space."""
    return MAX_TEXT_BYTES - len(f"{companion.prefs.node_name}: ".encode())


async def send_to_channel(
    companion: Any, index: int, text: str, klass: Class = CHAT
) -> TxResult | None:
    """Send on the channel in this slot; TextTooLongError before anything goes. None if the
    radio was never asked, or its answer was lost."""
    over = len(text.encode()) - channel_room(companion)
    if over > 0:
        raise TextTooLongError(over)
    with asking(klass) as ask:
        await companion.send_channel_message(index, text)
    return ask.result
