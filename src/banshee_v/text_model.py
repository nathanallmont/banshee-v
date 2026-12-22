"""Item 20 AC11: a text model, so short notes take fewer bytes (DATA-FORMAT.md, "Text model").

It counts how often each byte follows the three before it in a fixed list of made-up messages. A
note is then one number: each byte in turn narrows a range, a likely byte only a little, and the
shortest number inside the last range is sent. All of it is whole-number arithmetic, as both ends
must agree exactly.
"""

from __future__ import annotations

from array import array
from bisect import bisect_right
from collections import Counter
from collections.abc import Mapping
from functools import lru_cache
from itertools import accumulate
from pathlib import Path

ORDER = 3  # Bytes before that count.
SCALE = 2**24
END = 0  # Marks a message's start and end, so a message may not hold it.
MODELS = frozenset({1})  # Numbers with a file here. One already released must never change.


class ModelError(ValueError):
    """Data that no message squeezes to, or one that is too long."""


def samples(number: int) -> list[str]:
    """The messages a model is made from, one a line."""
    file = Path(__file__).with_name(f"notes-{number}.txt")
    return file.read_text(encoding="utf-8").splitlines()


@lru_cache(maxsize=2)
def _counts(number: int) -> Mapping[bytes, Mapping[int, int]]:
    """How often each byte came after each run of up to ORDER bytes."""
    counts: dict[bytes, Counter[int]] = {}
    for sample in samples(number):
        text = bytes([END]) + sample.encode() + bytes([END])
        for at in range(1, len(text)):
            for start in range(max(0, at - ORDER), at + 1):
                counts.setdefault(text[start:at], Counter())[text[at]] += 1
    return counts


def load(number: int) -> None:
    """Made ready ahead, as it takes long enough to hold up the radio."""
    _counts(number)


@lru_cache(maxsize=2048)  # 1 KB each.
def _weights(number: int, seen: bytes) -> array[int]:
    """Each byte's weight after a run that is in the samples: from nothing known to all of it."""
    counts = _counts(number)[seen]
    weights = _weights(number, seen[1:]) if seen else array("I", [SCALE // 256] * 256)
    new, total = len(counts), sum(counts.values())
    whole = total + new
    after = array("I", [new * weight // whole for weight in weights])
    for byte, count in counts.items():
        after[byte] = (count * SCALE + new * weights[byte]) // whole
    return after


@lru_cache(maxsize=2048)  # 1 KB each.
def _shares_after(number: int, seen: bytes) -> array[int]:
    return array("I", accumulate((weight + 1 for weight in _weights(number, seen)), initial=0))


def _shares(number: int, before: bytes) -> array[int]:
    """Each byte's share after these: byte b has the numbers from shares[b] to shares[b + 1]."""
    counts = _counts(number)
    while before not in counts:  # The longest run the samples hold.
        before = before[1:]
    return _shares_after(number, before)


def _before(text: bytes | bytearray) -> bytes:
    return bytes(text[-ORDER:])


def squeeze(number: int, message: bytes) -> bytes:
    if END in message:
        raise ModelError("a message may not hold a zero byte")
    low, size, whole = 0, 1, 1  # The range is low to low + size, out of whole.
    text = bytes([END])
    for byte in message + bytes([END]):
        shares = _shares(number, _before(text))
        low = low * shares[-1] + shares[byte] * size
        size *= shares[byte + 1] - shares[byte]
        whole *= shares[-1]
        text = _before(text) + bytes([byte])
    # Any range has a number of about this length; one much shorter is too rare to look for.
    length = max(0, (whole.bit_length() - size.bit_length()) // 8 - 2)
    while True:
        point = -(-(low << 8 * length) // whole)
        if point * whole < (low + size) << 8 * length:
            return point.to_bytes(length, "big")
        length += 1


def expand(number: int, data: bytes, most: int) -> bytes:
    """The message, of at most this many bytes; ModelError otherwise."""
    point, size = int.from_bytes(data, "big"), 1 << 8 * len(data)
    text = bytearray([END])
    while True:
        shares = _shares(number, _before(text))
        point *= shares[-1]
        byte = bisect_right(shares, point // size) - 1
        point -= shares[byte] * size
        size *= shares[byte + 1] - shares[byte]
        if byte == END:
            return bytes(text[1:])
        if len(text) > most:
            raise ModelError("too long")
        text.append(byte)
