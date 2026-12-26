"""Item 21: a file as pieces, any k of which rebuild it (AC1, AC3, AC11)."""

from __future__ import annotations

import random

import pytest

from banshee_v import file_codec as codec
from banshee_v.file_codec import Later, Offer, Piece, Want

RNG = random.Random(21)  # noqa: S311
ID = b"12345678"


@pytest.mark.parametrize("size", [1, 2, 150, 151, 152, 450, 2000, 4999, 5000])
def test_any_k_pieces_rebuild_the_file(size: int) -> None:
    data = RNG.randbytes(size)
    k = codec.pieces_in(size)
    every = {n: codec.encode(data, n) for n in range(codec.MAX_NUMBERS)}
    assert {len(piece) for piece in every.values()} == {codec.piece_bytes(size)}
    for numbers in (
        range(k),
        range(255 - k, 255),
        *(RNG.sample(range(255), k) for _ in range(6)),
        *(RNG.sample(range(k + codec.spare_for(k)), k) for _ in range(6)),
    ):
        assert codec.decode({n: every[n] for n in numbers}, size) == data


def test_too_few_or_odd_pieces_are_refused() -> None:
    data = RNG.randbytes(450)
    with pytest.raises(ValueError, match="not enough"):
        codec.decode({0: codec.encode(data, 0)}, 450)
    with pytest.raises(ValueError, match="wrong size"):
        codec.decode({0: b"x", 1: b"y", 2: b"z"}, 450)
    with pytest.raises(ValueError, match="no such piece"):
        codec.encode(data, 255)


@pytest.mark.parametrize(
    "part",
    [
        Offer(ID, 5000, "a photo 📷.jpg"),
        Want(ID, 34, 254),
        Piece(ID, 0, b"\0" * codec.PIECE_ROOM),
        Later(ID, 255),
    ],
)
def test_each_message_reads_back_and_fits_one_packet(part: codec.Part) -> None:
    raw = codec.pack(part)
    assert codec.unpack(raw) == part
    assert codec.readable(raw, False) and not codec.readable(raw, True)
    assert len(raw) <= 161


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\x00" + ID,
        b"\x00" + ID + b"\x00\x00name",  # An empty file.
        b"\x00" + ID + (5001).to_bytes(2, "little") + b"name",
        b"\x01" + ID + b"\x00\x00",  # None needed.
        b"\x01" + ID + b"\x01\xff",
        b"\x01" + ID + b"\x01\x00\x00",
        b"\x02" + ID + b"\x00",
        b"\x02" + ID + b"\xffdata",
        b"\x02" + ID + b"\x00" + b"x" * 152,
        b"\x03" + ID + b"\x01\x01",
        b"\x04" + ID + b"\x01",
    ],
)
def test_nonsense_is_not_readable(raw: bytes) -> None:
    assert not codec.readable(raw, False)


@pytest.mark.parametrize(
    ("given", "clean"),
    [
        ("photo.jpg", "photo.jpg"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\a.txt", "a.txt"),
        ("a\r\nSet-Cookie: x.txt", "aSet-Cookie_ x.txt"),
        ("evil\u202egpj.exe", "evilgpj.exe"),
        ("...", "file"),
        ("", "file"),
        ("<b>.html", "_b_.html"),
        ("é" * 80 + ".jpg", "é" * 28 + ".jpg"),
    ],
)
def test_names_are_made_safe(given: str, clean: str) -> None:
    assert codec.clean_name(given) == clean
    assert codec.clean_name(clean) == clean
    assert len(clean.encode()) <= codec.MAX_NAME_BYTES
