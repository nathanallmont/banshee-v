"""Item 26: the header, pieces and signatures (docs/requirements/data-envelope.md AC2-AC5, AC10)."""

from __future__ import annotations

import random

import pytest
from openhop_core.protocol.identity import LocalIdentity

from banshee_v.classes import BULK, CHAT
from banshee_v.envelope import (
    MAX_PIECES,
    TEST,
    EnvelopeError,
    Kind,
    Message,
    MessageIds,
    Rebuilder,
    Source,
    pack,
)

ROOM = 165
NOTE = Kind(9, "note", CHAT, public=True, signed=True)
PRIVATE = Kind(10, "private", BULK, public=False)
KINDS = {k.number: k for k in (TEST, NOTE, PRIVATE)}
PUBLIC: Source = ("public", b"p")
SIGNER = LocalIdentity(b"\x07" * 32)


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def rebuilder(clock: Clock | None = None, **more: int) -> Rebuilder:
    return Rebuilder(KINDS, clock=clock or Clock(), **more)


def feed(box: Rebuilder, pieces: list[bytes], source: Source = PUBLIC) -> list[Message]:
    return [m for piece in pieces if (m := box.accept(source, piece)) is not None]


def test_one_piece_costs_four_bytes_and_comes_back_whole() -> None:
    [piece] = pack(TEST, b"hello", 0x1234, ROOM)
    assert piece == bytes([0x00, 0x00, 0x34, 0x12]) + b"hello"
    assert feed(rebuilder(), [piece]) == [Message(TEST, b"hello", 0x1234)]


def test_the_class_is_the_kinds_and_bulk_unless_it_says_otherwise() -> None:
    assert Kind(11, "plain").klass == BULK
    assert NOTE.klass == CHAT


@pytest.mark.parametrize("size", [0, 1, ROOM - 4])
def test_what_fits_is_one_piece(size: int) -> None:
    data = bytes(size)
    pieces = pack(TEST, data, 1, ROOM)
    assert len(pieces) == 1
    assert feed(rebuilder(), pieces)[0].data == data


def test_a_byte_too_many_is_split_and_every_piece_fits() -> None:
    data = random.Random(1).randbytes(ROOM - 3)  # noqa: S311
    pieces = pack(TEST, data, 1, ROOM)
    assert len(pieces) == 2
    assert all(len(p) <= ROOM for p in pieces)
    assert feed(rebuilder(), pieces)[0].data == data


def test_pieces_out_of_order_and_twice() -> None:
    data = random.Random(2).randbytes(1000)  # noqa: S311
    pieces = pack(TEST, data, 5, ROOM)
    shuffled = [*pieces, *pieces[:-1]]
    random.Random(3).shuffle(shuffled)  # noqa: S311
    box = rebuilder()
    assert [m.data for m in feed(box, shuffled)] == [data]
    assert box.counts()["delivered"] == 1
    assert box.waiting() == 0


def test_a_message_heard_again_is_given_once() -> None:
    box = rebuilder()
    assert len(feed(box, pack(TEST, b"x", 5, ROOM) * 3)) == 1
    long = pack(TEST, bytes(400), 6, ROOM)
    assert len(feed(box, long * 2)) == 1
    assert box.waiting() == 0


def test_two_senders_same_id_different_words_are_both_given() -> None:
    box = rebuilder()
    pieces = pack(TEST, b"one", 5, ROOM) + pack(TEST, b"two", 5, ROOM)
    assert [m.data for m in feed(box, pieces)] == [b"one", b"two"]


def test_pieces_that_disagree_are_never_joined() -> None:
    one, two = pack(TEST, b"a" * 400, 5, ROOM), pack(TEST, b"b" * 400, 5, ROOM)
    box = rebuilder()
    # Once they disagree the rest is dropped too, or a mix of both would come out.
    assert feed(box, [one[0], two[0], one[1], two[2], two[0]]) == []
    assert box.counts()["conflict"] == 1


def test_pieces_from_two_sources_are_kept_apart() -> None:
    one, two = pack(TEST, b"a" * 200, 5, ROOM), pack(TEST, b"b" * 200, 5, ROOM)
    box = rebuilder()
    assert box.accept(PUBLIC, one[0]) is None
    assert box.accept(("node", b"n"), two[1]) is None
    done = box.accept(PUBLIC, one[1])
    assert done is not None and done.data == b"a" * 200


def test_a_later_attempt_fills_the_gap() -> None:
    data = bytes(range(200)) * 2
    first, again = pack(TEST, data, 5, ROOM), pack(TEST, data, 5, ROOM, attempt=2)
    assert first[1] != again[1]  # Repeaters drop an exact repeat, so a resend must differ.
    assert feed(rebuilder(), [first[0], first[2], again[1]])[0].data == data


@pytest.mark.parametrize(("count", "limit_s"), [(3, 60), (20, 200), (255, 2550)])
def test_the_wait_grows_with_the_pieces(count: int, limit_s: int) -> None:
    pieces = pack(TEST, bytes(count * (ROOM - 6)), 5, ROOM)
    assert len(pieces) == count
    clock = Clock()
    box = rebuilder(clock)
    feed(box, pieces[:-1])
    clock.now += limit_s - 1
    assert box.waiting() == 1
    clock.now += 1
    assert box.counts()["incomplete"] == 1
    assert box.waiting() == 0


def test_a_slow_steady_long_message_arrives() -> None:
    data = random.Random(4).randbytes(MAX_PIECES * (ROOM - 6))  # noqa: S311
    clock = Clock()
    box = rebuilder(clock)
    got = []
    for piece in pack(TEST, data, 5, ROOM):
        got += feed(box, [piece])
        clock.now += 9.9
    assert [m.data for m in got] == [data]


def test_too_long_is_refused_before_sending() -> None:
    with pytest.raises(EnvelopeError, match="255 pieces"):
        pack(TEST, bytes(MAX_PIECES * (ROOM - 6) + 1), 5, ROOM)


@pytest.mark.parametrize(
    ("piece", "why"),
    [
        (bytes([0xC0, 0, 1, 0]) + b"x", "unknown"),  # Version 3.
        (bytes([0x3E, 0, 1, 0]) + b"x", "unknown"),  # A kind nobody has yet.
        (bytes([0x00, 0x20, 1, 0]) + b"x", "unknown"),  # A flag nobody has yet.
        (b"", "malformed"),
        (b"\x00\x00\x01", "malformed"),
        (bytes([0, 0x01, 1, 0, 1]), "malformed"),  # Pieces, but no count.
        (bytes([0, 0x01, 1, 0, 0, 2]) + b"x", "malformed"),  # Piece 0.
        (bytes([0, 0x01, 1, 0, 3, 2]) + b"x", "malformed"),  # Piece 3 of 2.
        (bytes([0, 0x01, 1, 0, 1, 1]) + b"x", "malformed"),  # Split into one.
        (bytes([0, 0x01, 1, 0, 1, 2]), "malformed"),  # Nothing in it.
        (bytes([0, 0x03, 1, 0, 1, 2]) + b"x", "malformed"),  # Last, but it is not.
        (bytes([0, 0x01, 1, 0, 2, 2]) + b"x", "malformed"),  # Last, but does not say so.
        (bytes([0, 0x02, 1, 0]) + b"x", "malformed"),  # Last of no pieces.
    ],
)
def test_bad_packets_are_dropped_and_counted(piece: bytes, why: str) -> None:
    box = rebuilder()
    assert box.accept(PUBLIC, piece) is None
    counts = box.counts()
    assert counts.pop(why) == 1
    assert not any(counts.values())


def test_random_bytes_never_raise() -> None:
    rng = random.Random(5)  # noqa: S311
    box = rebuilder()
    for _ in range(5000):
        box.accept(PUBLIC, rng.randbytes(rng.randrange(0, 185)))
    assert box.waiting() <= 64


def test_a_signed_message_names_its_sender() -> None:
    for size in (10, 500):
        pieces = pack(NOTE, bytes(size), 5, ROOM, signer=SIGNER)
        [got] = feed(rebuilder(), pieces)
        assert (got.data, got.sender) == (bytes(size), SIGNER.get_public_key())


def test_a_kind_that_must_be_signed_is_refused_or_dropped_without_it() -> None:
    with pytest.raises(EnvelopeError, match="signed"):
        pack(NOTE, b"x", 5, ROOM)
    [forged] = pack(TEST, b"x" * 120, 5, ROOM)
    box = rebuilder()
    assert box.accept(PUBLIC, bytes([NOTE.number]) + forged[1:]) is None
    assert box.counts()["bad_signature"] == 1


@pytest.mark.parametrize("at", [0, 1, 2, 4, 40, 101])
def test_any_change_breaks_the_signature(at: int) -> None:
    [piece] = pack(NOTE, b"words", 5, ROOM, signer=SIGNER)
    changed = bytearray(piece)
    changed[at] ^= {0: NOTE.number ^ TEST.number, 1: 0x08}.get(at, 1)
    box = rebuilder()
    assert box.accept(PUBLIC, bytes(changed)) is None
    assert box.counts()["bad_signature"] == 1


def test_a_signed_message_too_short_for_a_signature_is_dropped() -> None:
    box = rebuilder()
    assert box.accept(PUBLIC, bytes([NOTE.number, 0x10, 5, 0]) + b"short") is None
    assert box.counts()["bad_signature"] == 1


def test_a_kind_not_for_that_place_is_dropped() -> None:
    [piece] = pack(PRIVATE, b"x", 5, ROOM)
    box = rebuilder()
    assert box.accept(PUBLIC, piece) is None
    assert box.accept(("clear", b""), piece) is None
    assert box.counts()["not_allowed"] == 2
    assert box.accept(("private", b"k"), piece) is not None
    assert box.accept(("node", b"n"), piece) is not None


def test_junk_on_one_channel_cannot_push_out_another() -> None:
    box = rebuilder(per_source=4, total=8)
    kept = pack(TEST, b"k" * 200, 1, ROOM)
    box.accept(("private", b"k"), kept[0])
    for n in range(100):
        box.accept(PUBLIC, pack(TEST, bytes(200), n, ROOM)[0])
    assert box.waiting() == 5
    assert box.counts()["crowded"] == 96
    assert box.accept(("private", b"k"), kept[1]) is not None


def test_many_sources_stay_under_the_total() -> None:
    box = rebuilder(per_source=4, total=8)
    for n in range(50):
        box.accept(("node", bytes([n])), pack(TEST, bytes(200), n, ROOM)[0])
    assert box.waiting() == 8


def test_flags_are_carried() -> None:
    pieces = pack(TEST, bytes(300), 5, ROOM, compressed=True, needs_answer=True)
    [got] = feed(rebuilder(), pieces)
    assert (got.compressed, got.needs_answer) == (True, True)


def test_ids_run_on_from_a_random_start_and_wrap() -> None:
    ids = MessageIds(start=0xFFFF)
    assert [ids.next(), ids.next()] == [0xFFFF, 0]
    assert len({MessageIds().next() for _ in range(20)}) > 1


@pytest.mark.parametrize(
    "bad", [{"message_id": 0x10000}, {"message_id": -1}, {"attempt": 4}, {"room": 6}]
)
def test_values_that_do_not_fit_the_header_are_refused(bad: dict[str, int]) -> None:
    values = {"message_id": 1, "room": ROOM, "attempt": 0} | bad
    with pytest.raises(EnvelopeError):
        pack(TEST, b"x", values["message_id"], values["room"], attempt=values["attempt"])


@pytest.mark.parametrize("number", [-1, 64])
def test_a_kind_number_must_fit_six_bits(number: int) -> None:
    with pytest.raises(ValueError, match="0 to 63"):
        Kind(number, "bad")
