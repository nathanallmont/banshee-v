"""Item 21: a small file as numbered pieces, any k of which rebuild it (DATA-FORMAT.md).

The first k pieces are the file itself; the rest are spares, worked out with a Reed-Solomon code
in GF(256), so a lost piece is made up for by any spare and nobody need say which one was lost.
"""

from __future__ import annotations

import functools
import hashlib
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

MAX_FILE_BYTES = 5000
MAX_NAME_BYTES = 60
PIECE_ROOM = 151  # What fits in one channel packet beside the envelope, type, id and number.
MAX_NUMBERS = 255  # Pieces 0 to 254.
ID_BYTES = 8

OFFER, WANT, PIECE, LATER = range(4)


class FileError(ValueError):
    """A file that cannot be sent or fetched as asked; the message says why."""


@dataclass(frozen=True)
class Offer:
    file_id: bytes
    size: int
    name: str


@dataclass(frozen=True)
class Want:
    file_id: bytes
    needed: int
    start: int  # The first piece number the asker has not seen.


@dataclass(frozen=True)
class Piece:
    file_id: bytes
    number: int
    data: bytes


@dataclass(frozen=True)
class Later:
    """The sender is out of airtime and carries on by itself in this many minutes."""

    file_id: bytes
    minutes: int


Part = Offer | Want | Piece | Later


def file_id(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()[:ID_BYTES]


def pieces_in(size: int) -> int:
    """k: how many pieces rebuild a file of this size."""
    return -(-size // PIECE_ROOM)


def spare_for(needed: int) -> int:
    return -(-needed // 4)


def piece_bytes(size: int) -> int:
    """Every piece of a file is this long, the last padded with zeros."""
    return -(-size // pieces_in(size))


def clean_name(name: str) -> str:
    """A name safe to show and to save under: no folders, controls or invisible characters."""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    kept = "".join(
        "_" if c in '<>:"|?*' else c
        for c in name
        if unicodedata.category(c)[0] not in "CZ" or c == " "
    )
    kept = kept.strip(" .")
    if len(kept.encode()) > MAX_NAME_BYTES:
        stem, dot, ending = kept.rpartition(".")
        tail = dot + ending if stem and len(ending.encode()) <= 8 else ""
        room = MAX_NAME_BYTES - len(tail.encode())
        body = (stem if tail else kept).encode()[:room].decode(errors="ignore")
        kept = body.rstrip(" .") + tail
    return kept or "file"


def pack(part: Part) -> bytes:
    if isinstance(part, Offer):
        rest = part.size.to_bytes(2, "little") + part.name.encode()
        return bytes([OFFER]) + part.file_id + rest
    if isinstance(part, Want):
        return bytes([WANT]) + part.file_id + bytes([part.needed, part.start])
    if isinstance(part, Piece):
        return bytes([PIECE]) + part.file_id + bytes([part.number]) + part.data
    return bytes([LATER]) + part.file_id + bytes([part.minutes])


def unpack(data: bytes) -> Part:
    """ValueError for anything that is not whole and sensible."""
    if len(data) <= 1 + ID_BYTES:
        raise ValueError("too short")
    what, ident, rest = data[0], data[1 : 1 + ID_BYTES], data[1 + ID_BYTES :]
    if what == OFFER and len(rest) >= 2:
        size = int.from_bytes(rest[:2], "little")
        if 1 <= size <= MAX_FILE_BYTES:
            return Offer(ident, size, clean_name(rest[2:].decode(errors="replace")))
    if what == WANT and len(rest) == 2 and rest[0] and rest[1] < MAX_NUMBERS:
        return Want(ident, rest[0], rest[1])
    if what == PIECE and 2 <= len(rest) <= 1 + PIECE_ROOM and rest[0] < MAX_NUMBERS:
        return Piece(ident, rest[0], rest[1:])
    if what == LATER and len(rest) == 1:
        return Later(ident, rest[0])
    raise ValueError("not a file message")


def readable(data: bytes, compressed: bool) -> bool:
    if compressed:
        return False
    try:
        unpack(data)
    except ValueError:
        return False
    return True


# GF(256), polynomial 0x11D.
def _tables() -> tuple[list[int], list[int]]:
    exp, log, x = [0] * 512, [0] * 256, 1
    for i in range(255):
        exp[i], log[x] = x, i
        x = x << 1 ^ (0x11D if x & 0x80 else 0)
    exp[255:510] = exp[:255]
    return exp, log


_EXP, _LOG = _tables()


def _mul(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _inverse(a: int) -> int:
    return _EXP[255 - _LOG[a]]


@functools.cache
def _times(factor: int) -> bytes:
    return bytes(_mul(factor, value) for value in range(256))


def _add(total: int, factor: int, data: bytes) -> int:
    """total + factor * data, with data as one big number."""
    return total ^ int.from_bytes(data.translate(_times(factor)), "big") if factor else total


def _row(number: int, k: int) -> list[int]:
    """What each of the k first pieces counts for in this piece."""
    if number < k:
        return [int(n == number) for n in range(k)]
    return [_inverse(number ^ n) for n in range(k)]


def encode(data: bytes, number: int) -> bytes:
    """One piece of the file."""
    k, each = pieces_in(len(data)), piece_bytes(len(data))
    if not 0 <= number < MAX_NUMBERS:
        raise ValueError("no such piece")
    if number < k:
        return data[number * each : (number + 1) * each].ljust(each, b"\0")
    total = 0
    for n, factor in enumerate(_row(number, k)):
        total = _add(total, factor, data[n * each : (n + 1) * each].ljust(each, b"\0"))
    return total.to_bytes(each, "big")


def decode(pieces: Mapping[int, bytes], size: int) -> bytes:
    """The file from any k pieces by number; the caller checks it against its id."""
    k, each = pieces_in(size), piece_bytes(size)
    if len(pieces) < k:
        raise ValueError("not enough pieces")
    numbers = sorted(pieces)[:k]
    if any(len(pieces[n]) != each for n in numbers):
        raise ValueError("a piece is the wrong size")
    rows = [bytes(_row(n, k)) + pieces[n] for n in numbers]
    width = k + each
    for column in range(k):
        pivot = next(r for r in range(column, k) if rows[r][column])
        rows[column], rows[pivot] = rows[pivot], rows[column]
        rows[column] = rows[column].translate(_times(_inverse(rows[column][column])))
        for r in range(k):
            if r != column and rows[r][column]:
                whole = int.from_bytes(rows[r], "big")
                rows[r] = _add(whole, rows[r][column], rows[column]).to_bytes(width, "big")
    return b"".join(row[k:] for row in rows)[:size]
