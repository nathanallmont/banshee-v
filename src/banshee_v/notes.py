"""Item 20 AC11: a short note from one node, squeezed if that makes it shorter (DATA-FORMAT.md)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from banshee_v import text_model
from banshee_v.compact import SENDER_BYTES

MODEL = 1  # What notes are sent with; any in text_model.MODELS can be read.
MAX_BYTES = 1000


class NoteError(ValueError):
    """A note that cannot be sent or read; the message says why."""


@dataclass(frozen=True)
class Note:
    sender: bytes  # The first two bytes of its key.
    text: str


def pack(sender: bytes, text: Any) -> tuple[bytes, bool]:
    """The note's bytes, and whether they are compressed."""
    if not isinstance(text, str) or not text or "\0" in text:
        raise NoteError("text must be text")
    try:
        plain = text.encode()
    except UnicodeEncodeError:
        raise NoteError("text must be text") from None
    if len(plain) > MAX_BYTES:
        raise NoteError(f"the text must fit in {MAX_BYTES} bytes")
    squeezed = bytes([MODEL]) + text_model.squeeze(MODEL, plain)
    smaller = len(squeezed) < len(plain)
    return sender + (squeezed if smaller else plain), smaller


def unpack(data: bytes, compressed: bool) -> Note:
    sender, rest = data[:SENDER_BYTES], data[SENDER_BYTES:]
    if not rest:
        raise NoteError("no text")
    if len(rest) > MAX_BYTES:
        raise NoteError("too long")
    if compressed:
        if rest[0] not in text_model.MODELS:
            raise NoteError("a text model we do not have")
        try:
            rest = text_model.expand(rest[0], rest[1:], MAX_BYTES)
        except text_model.ModelError as err:
            raise NoteError(str(err)) from None
    try:
        text = rest.decode()
    except UnicodeDecodeError:
        raise NoteError("not text") from None
    if not text or "\0" in text:
        raise NoteError("not text")
    return Note(sender, text)


def readable(data: bytes, compressed: bool) -> bool:
    try:
        unpack(data, compressed)
    except NoteError:
        return False
    return True
