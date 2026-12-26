"""Item 26: the banshee-v data envelope, the same inside every carrier (DATA-FORMAT.md).

A 4-byte header (version and kind, flags, message id), a piece number and count when the message
is split, then the kind's own data. banshee_v.carriers puts it in stock MeshCore packets.
"""

from __future__ import annotations

import logging
import secrets
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol

from banshee_v import compact, file_codec, notes
from banshee_v.classes import BULK, Class

log = logging.getLogger(__name__)

VERSION = 0
PIECES, LAST, COMPRESSED, NEEDS_ANSWER, SIGNED = 0x01, 0x02, 0x04, 0x08, 0x10
UNKNOWN_FLAGS = 0x20
ATTEMPT_SHIFT = 6  # Two bits: which try this is, as repeaters drop an exact repeat.
HEADER_BYTES, PIECE_BYTES = 4, 2
MAX_PIECES = 255
KEY_BYTES, SIGNATURE_BYTES = 32, 64
SIGNED_DOMAIN = b"banshee-v data"

# AC4: a message has this long per piece to arrive, and never less than the floor.
PIECE_S, LEAST_S = 10.0, 60.0
# Unfinished messages held: from one source, so junk on the public channel cannot push out a
# private one, and in all.
PER_SOURCE, TOTAL = 8, 64
FINISHED_KEPT = 1000

# Where an envelope came from: the public channel, a private one, one node, or in the clear.
Where = Literal["public", "private", "node", "clear"]
Source = tuple[Where, bytes]
Drop = Literal[
    "unknown",
    "malformed",
    "incomplete",
    "conflict",
    "crowded",
    "bad_signature",
    "not_allowed",
]


class EnvelopeError(ValueError):
    """Data that may not be sent as asked; the message says why."""


class Signer(Protocol):
    def get_public_key(self) -> bytes: ...
    def sign(self, message: bytes) -> bytes: ...


@dataclass(frozen=True)
class Kind:
    """One sort of data: its number on the air, airtime class (AC5) and where it may go (AC9)."""

    number: int
    name: str
    klass: Class = BULK
    public: bool = False  # May go on the public channel, which anyone can read and forge.
    signed: bool = False  # Must be trusted: dropped unless its sender signed it (AC10).
    clear: bool = False  # Fine unencrypted, so it may go as raw data (AC7).
    chat: bool = False  # An app may send it as Chat, though it is Bulk otherwise.
    # Whether data, compressed or not, is whole and makes sense, for a kind banshee-v reads itself.
    readable: Callable[[bytes, bool], bool] | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.number <= 63:
            raise ValueError("a kind's number must be 0 to 63")


# For checks on the air; it carries nothing that matters.
TEST = Kind(0, "test", public=True, clear=True)
# Item 20: readings, positions and statuses. Never public: anyone could read where a sender is.
COMPACT = Kind(3, "compact", chat=True, readable=compact.readable)
# Item 20: short notes. Never public either: people expect their words to be private.
NOTE = Kind(2, "note", chat=True, readable=notes.readable)
# Item 21: files, in pieces of their own so that a lost one does not lose the rest.
FILE = Kind(4, "file", readable=file_codec.readable)
KINDS: dict[int, Kind] = {kind.number: kind for kind in (TEST, NOTE, COMPACT, FILE)}


@dataclass(frozen=True)
class Message:
    kind: Kind
    data: bytes
    message_id: int
    compressed: bool = False
    needs_answer: bool = False
    sender: bytes | None = None  # The key that signed it, checked; None if unsigned.


class MessageIds:
    """Message ids in turn from a random start, so a restart does not reuse the last ones."""

    def __init__(self, start: int | None = None) -> None:
        self._next = secrets.randbelow(0x10000) if start is None else start

    def next(self) -> int:
        given, self._next = self._next, (self._next + 1) & 0xFFFF
        return given


def _signed_part(kind: int, flags: int, message_id: int, data: bytes) -> bytes:
    """What a signature covers; not the pieces or the attempt, which may differ on a resend."""
    head = bytes([VERSION << 6 | kind, flags & (COMPRESSED | NEEDS_ANSWER)])
    return SIGNED_DOMAIN + head + message_id.to_bytes(2, "little") + data


def pack(
    kind: Kind,
    data: bytes,
    message_id: int,
    room: int,
    *,
    compressed: bool = False,
    needs_answer: bool = False,
    signer: Signer | None = None,
    attempt: int = 0,
) -> list[bytes]:
    """The envelopes for one message, each at most room bytes; EnvelopeError if it cannot go."""
    if not 0 <= message_id <= 0xFFFF:
        raise EnvelopeError("a message id must fit two bytes")
    if not 0 <= attempt <= 3:
        raise EnvelopeError("an attempt must be 0 to 3")
    if room <= HEADER_BYTES + PIECE_BYTES:
        raise EnvelopeError("no room for any data")
    if kind.signed and signer is None:
        raise EnvelopeError(f"{kind.name} data must be signed")
    flags = COMPRESSED * compressed | NEEDS_ANSWER * needs_answer
    if signer is not None:
        signature = signer.sign(_signed_part(kind.number, flags, message_id, data))
        data = signer.get_public_key() + signature + data
        flags |= SIGNED
    first = VERSION << 6 | kind.number
    flags |= attempt << ATTEMPT_SHIFT
    ident = message_id.to_bytes(2, "little")
    if HEADER_BYTES + len(data) <= room:
        return [bytes([first, flags]) + ident + data]
    each = room - HEADER_BYTES - PIECE_BYTES
    count = -(-len(data) // each)
    if count > MAX_PIECES:
        raise EnvelopeError(f"too long: it needs more than {MAX_PIECES} pieces")
    return [
        bytes([first, flags | PIECES | (LAST if number == count else 0)])
        + ident
        + bytes([number, count])
        + data[(number - 1) * each : number * each]
        for number in range(1, count + 1)
    ]


@dataclass(frozen=True)
class _Piece:
    kind: int
    flags: int  # Without the piece and attempt bits: the same on every piece of a message.
    message_id: int
    number: int
    count: int
    data: bytes


def _read(envelope: bytes) -> _Piece | Drop:
    if len(envelope) < HEADER_BYTES:
        return "malformed"
    first, flags = envelope[0], envelope[1]
    if first >> 6 != VERSION or flags & UNKNOWN_FLAGS:
        return "unknown"
    number = count = 1
    data = envelope[HEADER_BYTES:]
    if flags & PIECES:
        if len(data) <= PIECE_BYTES:
            return "malformed"
        number, count, data = data[0], data[1], data[PIECE_BYTES:]
        if count < 2 or not 1 <= number <= count or bool(flags & LAST) != (number == count):
            return "malformed"
    elif flags & LAST:
        return "malformed"
    return _Piece(
        kind=first & 0x3F,
        flags=flags & (COMPRESSED | NEEDS_ANSWER | SIGNED),
        message_id=int.from_bytes(envelope[2:4], "little"),
        number=number,
        count=count,
        data=data,
    )


_Key = tuple[Source, int, int, int, int, bytes]


@dataclass
class _Partial:
    ends_at: float
    touched_at: float
    pieces: dict[int, bytes] = field(default_factory=dict)


class Rebuilder:
    """Turns envelopes heard back into messages; anything it cannot use is dropped and counted."""

    def __init__(
        self,
        kinds: Mapping[int, Kind] = KINDS,
        *,
        clock: Callable[[], float] = time.monotonic,
        piece_s: float = PIECE_S,
        least_s: float = LEAST_S,
        per_source: int = PER_SOURCE,
        total: int = TOTAL,
    ) -> None:
        self._kinds = kinds
        self._clock = clock
        self._piece_s, self._least_s = piece_s, least_s
        self._per_source, self._total = per_source, total
        self._partials: dict[_Key, _Partial] = {}
        # Messages given or given up, until when: a late copy of a piece starts nothing new.
        self._finished: OrderedDict[_Key, float] = OrderedDict()
        self._counts: Counter[str] = Counter()

    def counts(self) -> dict[str, int]:
        """Messages delivered, and what was dropped, by reason."""
        self._expire()
        reasons: tuple[str, ...] = ("delivered", *Drop.__args__)  # type: ignore[attr-defined]
        return {reason: self._counts[reason] for reason in reasons}

    def waiting(self) -> int:
        """Messages with pieces still to come."""
        self._expire()
        return len(self._partials)

    def accept(self, source: Source, envelope: bytes) -> Message | None:
        """Take one envelope; the message, once whole. Never raises for what came off the air."""
        self._expire()
        piece = _read(envelope)
        if not isinstance(piece, _Piece):
            self._drop(piece)
            return None
        kind = self._kinds.get(piece.kind)
        if kind is None:
            self._drop("unknown")
            return None
        if (source[0] == "public" and not kind.public) or (source[0] == "clear" and not kind.clear):
            self._drop("not_allowed")
            return None
        # On a channel nobody is named, so two one-piece messages under one id differ by content.
        content = piece.data if piece.count == 1 else b""
        key = (source, piece.kind, piece.flags, piece.message_id, piece.count, content)
        if key in self._finished:
            return None
        if piece.count == 1:
            data = piece.data
        else:
            joined = self._join(key, piece)
            if joined is None:
                return None
            data = joined
        self._finish(key, piece.count)
        return self._open(kind, piece, data)

    def _drop(self, reason: Drop) -> None:
        self._counts[reason] += 1
        log.debug("banshee-v data dropped: %s", reason)

    def _wait_s(self, count: int) -> float:
        return max(self._least_s, self._piece_s * count)

    def _finish(self, key: _Key, count: int) -> None:
        self._finished[key] = self._clock() + self._wait_s(count)
        while len(self._finished) > FINISHED_KEPT:
            self._finished.popitem(last=False)

    def _join(self, key: _Key, piece: _Piece) -> bytes | None:
        now = self._clock()
        partial = self._partials.get(key)
        if partial is None:
            self._make_room(key[0])
            partial = _Partial(ends_at=now + self._wait_s(piece.count), touched_at=now)
            self._partials[key] = partial
        held = partial.pieces.get(piece.number)
        if held is not None and held != piece.data:
            # Two senders under one id, or a forgery: joining them would make a third message.
            del self._partials[key]
            self._finish(key, piece.count)
            self._drop("conflict")
            return None
        partial.pieces[piece.number] = piece.data
        partial.touched_at = now
        if len(partial.pieces) < piece.count:
            return None
        del self._partials[key]
        return b"".join(partial.pieces[n] for n in range(1, piece.count + 1))

    def _make_room(self, source: Source) -> None:
        """Give up the stalest message of a source at its limit, or of the busiest one."""
        held = Counter(key[0] for key in self._partials)
        if held[source] >= self._per_source:
            crowded = source
        elif len(self._partials) >= self._total:
            crowded = held.most_common(1)[0][0]
        else:
            return
        stalest = min(
            (key for key in self._partials if key[0] == crowded),
            key=lambda key: self._partials[key].touched_at,
        )
        del self._partials[stalest]
        self._drop("crowded")

    def _open(self, kind: Kind, piece: _Piece, data: bytes) -> Message | None:
        sender = None
        if piece.flags & SIGNED:
            start = KEY_BYTES + SIGNATURE_BYTES
            sender, signature, data = data[:KEY_BYTES], data[KEY_BYTES:start], data[start:]
            covered = _signed_part(piece.kind, piece.flags, piece.message_id, data)
            if not _verified(sender, signature, covered):
                self._drop("bad_signature")
                return None
        elif kind.signed:
            self._drop("bad_signature")
            return None
        compressed = bool(piece.flags & COMPRESSED)
        if kind.readable is not None and not kind.readable(data, compressed):
            self._drop("malformed")
            return None
        self._counts["delivered"] += 1
        return Message(
            kind=kind,
            data=data,
            message_id=piece.message_id,
            compressed=compressed,
            needs_answer=bool(piece.flags & NEEDS_ANSWER),
            sender=sender,
        )

    def _expire(self) -> None:
        now = self._clock()
        for key in [key for key, partial in self._partials.items() if partial.ends_at <= now]:
            del self._partials[key]
            self._drop("incomplete")
        for key in [key for key, until in self._finished.items() if until <= now]:
            del self._finished[key]


def _verified(key: bytes, signature: bytes, message: bytes) -> bool:
    from openhop_core.protocol.identity import Identity

    if len(key) != KEY_BYTES or len(signature) != SIGNATURE_BYTES:
        return False
    try:
        return bool(Identity(key).verify(message, signature))
    except Exception:
        return False
