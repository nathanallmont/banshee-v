"""Item 20 AC11, AC12: short notes, compressed with the same text model in every install."""

from __future__ import annotations

import contextlib
import hashlib
import random
from typing import Any

import pytest

from banshee_v import carriers, notes, text_model
from banshee_v.envelope import NOTE, Rebuilder, pack
from banshee_v.notes import MAX_BYTES, MODEL, Note, NoteError

ME = b"\x81\x39"
KEY = bytes(range(16))

# Messages the model was not built from: made up, and nobody's.
UNSEEN = [
    "Landed safely, be with you by teatime",
    "Anyone got jump leads? Stuck by the reservoir",
    "The footbridge at Mill Lane is closed, use the ford",
    "Generator is running again, lights back on in the hall",
    "Fog is bad on the tops, we are turning round",
    "Checkpoint 4 closing in ten minutes",
    "Water is up to the second step now",
    "Medical tent please, twisted ankle at stage two",
    "Any chance of borrowing a wheelbarrow?",
    "Bike has a puncture, pushing it back",
    "Yellow jacket, grey rucksack, heading for the col",
    "Pharmacy shuts early on Wednesdays",
]


def through(text: str) -> str:
    data, compressed = notes.pack(ME, text)
    note = notes.unpack(data, compressed)
    assert note.sender == ME
    return note.text


@pytest.mark.parametrize(
    "text",
    [
        *UNSEEN,
        "a",
        " ",
        "ok",
        "Nous sommes au refuge, tout va bien",
        "\u6211\u4eec\u5230\u4e86",
        "\U0001f600",
        "two\nlines\tand a tab",
        "zq" * 200,
        "e" * MAX_BYTES,
        "\U0010ffff\x01\x7f",
    ],
)
def test_ac11_what_goes_in_comes_out(text: str) -> None:
    assert through(text) == text


def test_ac11_any_bytes_survive_the_model() -> None:
    rng = random.Random(20)  # noqa: S311
    for length in (0, 1, 2, 3, 4, 50, 300):
        data = bytes(rng.randrange(1, 256) for _ in range(length))
        assert text_model.expand(MODEL, text_model.squeeze(MODEL, data), MAX_BYTES) == data


def test_ac11_one_that_would_not_get_smaller_goes_as_it_is() -> None:
    data, compressed = notes.pack(ME, "\u6211")
    assert (data, compressed) == (ME + "\u6211".encode(), False)
    for text in (*UNSEEN, "Q7#xK!", "a"):
        assert len(notes.pack(ME, text)[0]) <= len(ME + text.encode())


def test_ac12_notes_it_has_not_seen_take_about_half_the_bytes() -> None:
    before = sum(len(text) for text in UNSEEN)
    after = sum(len(notes.pack(ME, text)[0]) - len(ME) for text in UNSEEN)
    assert after < 0.6 * before


def test_ac11_the_model_never_changes() -> None:
    """Every install must hold the same one. For a better model add a file with a new number;
    changing this one garbles every note between installs."""
    samples = "\n".join(text_model.samples(MODEL)).encode()
    assert (
        hashlib.sha256(samples).hexdigest()
        == "76b9f23cc1716cffa1eca4f7b132fb21cc4ba7312ed4718184ead0509e8fe249"
    )
    assert text_model.squeeze(MODEL, b"The road is flooded").hex() == "b2e2e476"


@pytest.mark.parametrize(
    ("data", "compressed"),
    [
        (b"", False),
        (b"\x81", False),
        (ME, False),  # No text.
        (ME + b"\xff\xfe", False),  # Not text.
        (ME + b"a\x00b", False),
        (ME + b"a" * (MAX_BYTES + 1), False),
        (ME, True),
        (ME + b"\x02abc", True),  # A model we do not have.
        (ME + b"\x00abc", True),
        (ME + b"\x01", True),  # No text.
    ],
)
def test_ac11_a_damaged_note_is_dropped_and_counted(data: bytes, compressed: bool) -> None:
    with pytest.raises(NoteError):
        notes.unpack(data, compressed)
    rebuilder = Rebuilder()
    envelopes = pack(NOTE, data, 1, 165, compressed=compressed)
    assert [rebuilder.accept(("private", KEY), e) for e in envelopes] == [None] * len(envelopes)
    assert rebuilder.counts()["malformed"] == 1


def test_ac11_one_that_unpacks_too_long_is_dropped() -> None:
    words = "see you at the hall " * 60
    longest, longer = words[:MAX_BYTES], words[: MAX_BYTES + 1]
    assert notes.unpack(*notes.pack(ME, longest)).text == longest
    squeezed = text_model.squeeze(MODEL, longer.encode())
    with pytest.raises(NoteError, match="too long"):
        notes.unpack(ME + bytes([MODEL]) + squeezed, True)


def test_ac11_junk_from_the_air_is_read_or_dropped_never_a_crash() -> None:
    rng = random.Random(20)  # noqa: S311
    for _ in range(300):
        junk = ME + bytes([MODEL]) + rng.randbytes(rng.randrange(150))
        with contextlib.suppress(NoteError):
            assert notes.unpack(junk, True).text


@pytest.mark.parametrize(
    "text", [None, "", 3, ["a"], "a\0b", "a" * (MAX_BYTES + 1), "\u00e9" * 501, "\ud800"]
)
def test_what_is_not_a_note_is_refused(text: Any) -> None:
    with pytest.raises(NoteError):
        notes.pack(ME, text)


def test_a_note_never_goes_public_or_in_the_clear() -> None:
    rebuilder = Rebuilder()
    data, compressed = notes.pack(ME, "hello there")
    (envelope,) = pack(NOTE, data, 1, 165, compressed=compressed)
    assert rebuilder.accept(("public", carriers.PUBLIC_KEY), envelope) is None
    assert rebuilder.accept(("clear", KEY), envelope) is None
    message = rebuilder.accept(("private", KEY), envelope)
    assert message is not None
    assert notes.unpack(message.data, message.compressed) == Note(ME, "hello there")
