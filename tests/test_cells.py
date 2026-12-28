"""Item 34 AC2 and AC3: each site tells the other who it hears, and what could be for them."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.identity import LocalIdentity

from banshee_v import cells, site_link
from banshee_v.cells import KEEP_S, Crossing, Heard
from banshee_v.files import on_disk
from banshee_v.link_sends import packet_of
from test_app_role import until
from test_site_link import Site, Two, quick, run

__all__ = ["quick"]
needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
PERSON, HILL, ROOM = (LocalIdentity(bytes([n]) * 32) for n in (0x41, 0x42, 0x43))
KINDS = {"person": (PERSON, 0x81), "hill": (HILL, 0x82), "room": (ROOM, 0x83)}


def key(identity: LocalIdentity) -> bytes:
    return bytes(identity.get_public_key())


def advert(who: str, stamp: int) -> bytes:
    """A node's signed advert, made at the time its own clock shows."""
    identity, flags = KINDS[who]
    said, name = stamp.to_bytes(4, "little"), bytes([flags]) + who.encode()
    return key(identity) + said + bytes(identity.sign(key(identity) + said + name)) + name


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


# AC2: the list.


def test_ac2_only_a_genuine_advert_lists_a_node() -> None:
    heard = Heard()
    forged = bytearray(advert("person", 100))
    forged[-1] ^= 1
    for bad in (bytes(forged), b"", b"x" * 40, bytes(200)):
        heard.note(bad)
    assert heard.nodes() == {}
    heard.note(advert("person", 100))
    heard.note(advert("hill", 100))
    assert {k: n.kind for k, n in heard.nodes().items()} == {key(PERSON): 1, key(HILL): 2}


def test_ac2_a_node_not_heard_drops_off_and_an_old_advert_does_not_keep_it() -> None:
    clock = Clock()
    heard = Heard(clock)
    first = advert("person", 100)
    heard.note(first)
    clock.now += KEEP_S - 10
    heard.note(first)  # A copy, or somebody playing it again.
    heard.note(advert("person", 99))
    assert key(PERSON) in heard.nodes()
    clock.now += 20
    assert heard.nodes() == {}
    heard.note(advert("person", 200))
    clock.now += KEEP_S / 2
    heard.note(advert("person", 300))
    clock.now += KEEP_S / 2 + 10
    assert key(PERSON) in heard.nodes()


def test_ac2_the_list_is_bounded_and_the_oldest_go(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cells, "MAX_NODES", 2)
    clock = Clock()
    heard = Heard(clock)
    for who in ("person", "hill", "room"):
        clock.now += 1
        heard.note(advert(who, 100))
    assert set(heard.nodes()) == {key(HILL), key(ROOM)}


def hear(site: Site, who: str, stamp: int) -> None:
    raw = bytes(packet_of(4, advert(who, stamp)).write_to())
    site.link.heard(raw, -90, 5.0)


def there(site: Site) -> set[bytes]:
    return set(site.link._heard_there.nodes())


@needs_openssl
def test_ac2_each_site_tells_the_other_only_once_its_owner_says_so(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        hear(two.a, "person", 100)
        await asyncio.sleep(0.3)
        assert there(two.b) == set() and not two.a.link.snapshot()["shares"]
        assert two.a.link._heard_here.nodes() == {}  # Nor kept for later.
        two.a.link.share(True)
        hear(two.a, "person", 100)
        await until(lambda: there(two.b) == {key(PERSON)})
        hear(two.a, "hill", 100)
        await until(lambda: there(two.b) == {key(PERSON), key(HILL)})
        assert two.b.link.snapshot()["heard_there"] == 2
        hear(two.b, "room", 100)
        await asyncio.sleep(0.3)
        assert there(two.a) == set()  # The other owner has not.
        two.a.link.share(False)
        await until(lambda: there(two.b) == set())

    run(tmp_path, body)


@needs_openssl
def test_ac2_the_list_and_the_choice_outlast_a_lost_link(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        two.a.link.share(True)
        for who in KINDS:
            hear(two.a, who, 100)
        await until(lambda: len(there(two.b)) == 3)
        await two.b.cut()
        await until(lambda: two.a.link.snapshot()["state"] == "down")
        two.a.link._heard_here._nodes.pop(key(ROOM))
        two.b.task = asyncio.create_task(two.b.link.run())
        await two.up()
        assert len(there(two.b)) == 3
        await on_disk(lambda: None)  # Written by now.
        saved = json.loads((tmp_path / "a" / "site-link.json").read_text("utf-8"))
        assert saved["share"] is True and "code" not in saved
        two.a.link.end()
        await until(lambda: two.b.link.snapshot()["state"] == "off")
        assert there(two.b) == set() and two.a.link._heard_here.nodes() == {}

    run(tmp_path, body)


@needs_openssl
def test_ac2_sharing_stopped_while_the_link_is_down_still_reaches_the_other_site(
    tmp_path: Path,
) -> None:
    async def body(two: Two) -> None:
        two.a.link.share(True)
        hear(two.a, "person", 100)
        await until(lambda: there(two.b))
        await two.a.cut()
        await until(lambda: two.b.link.snapshot()["state"] == "down")
        two.a.link.share(False)
        two.a.task = asyncio.create_task(two.a.link.run())
        await two.up()
        await until(lambda: there(two.b) == set())

    run(tmp_path, body)


@needs_openssl
def test_ac2_ages_cross_so_a_node_drops_off_at_both(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        clock = Clock()
        two.a.link._heard_here._clock = clock
        two.a.link.share(True)
        hear(two.a, "person", 100)
        clock.now += KEEP_S - 600
        await until(lambda: there(two.b))
        listed = two.b.link._heard_there.nodes()[key(PERSON)]
        left = listed.at + KEEP_S - two.b.link._heard_there._clock()
        assert 500 < left < 700

    run(tmp_path, body)


@needs_openssl
def test_ac2_many_nodes_go_in_parts_and_a_forged_or_broken_list_does_no_harm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_link, "TELL_AT_ONCE", 1)

    async def body(two: Two) -> None:
        two.a.link.share(True)
        for who in KINDS:
            hear(two.a, who, 100)
        await until(lambda: len(there(two.b)) == 3)
        forged = bytearray(advert("person", 900))
        forged[-1] ^= 1
        two.b.link._heard_there_told(site_link.packed_heard([(0, bytes(forged))]))
        assert two.b.link._heard_there.nodes()[key(PERSON)].stamp == 100
        for bad in (b"", b"\x00\x00", b"\x00\x00\x00\xff\x01"):
            with pytest.raises(ValueError, match="list"):
                two.b.link._heard_there_told(bad)

    run(tmp_path, body)


@needs_openssl
def test_ac2_far_too_many_lists_end_the_connection_and_the_list_is_told_again(
    tmp_path: Path,
) -> None:
    async def body(two: Two) -> None:
        two.a.link.share(True)
        hear(two.a, "person", 100)
        await until(lambda: there(two.b))
        first = two.a.link._peer
        assert first is not None
        flood = site_link.frame(site_link.HEARD, site_link.packed_heard([], afresh=True))
        for _ in range(site_link.LIST_BURST + 5):
            first.write(flood)
        await until(lambda: two.a.link._peer not in (None, first))
        await until(lambda: there(two.b) == {key(PERSON)})

    run(tmp_path, body)


# AC3: what could cross.


def to(identity: LocalIdentity, kind: int, more: bytes = bytes(20)) -> bytes:
    return bytes(packet_of(kind, key(identity)[:1] + more).write_to())


@needs_openssl
def test_ac3_only_what_could_be_for_a_node_listed_there(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        link = two.b.link
        stranger = LocalIdentity(b"\x99" * 32)
        for kind in (0, 1, 2, 7, 8):
            assert not link.could_cross(to(PERSON, kind))
        two.a.link.share(True)
        for who in KINDS:
            hear(two.a, who, 100)
        await until(lambda: len(there(two.b)) == 3)
        for who in (PERSON, HILL, ROOM):
            assert link.could_cross(to(who, 2))  # A message.
            assert link.could_cross(to(who, 8)) and link.could_cross(to(who, 1))  # An answer.
        for kind in (0, 7):  # A request, a login.
            assert link.could_cross(to(HILL, kind)) and link.could_cross(to(ROOM, kind))
            assert not link.could_cross(to(PERSON, kind))
        assert link.could_cross(bytes(packet_of(2, two.a.key()[:1] + bytes(20)).write_to()))
        for kind in (0, 1, 2, 7, 8):
            assert not link.could_cross(to(stranger, kind))
        for kind in (3, 4, 5, 6, 9, 10, 11, 15):  # Channels, adverts, traces and the rest.
            assert not link.could_cross(to(PERSON, kind))
        for junk in (b"", b"\x0a", b"\xff" * 300, to(PERSON, 2, b"")):
            assert not link.could_cross(junk)
        await two.a.cut()
        await until(lambda: link.snapshot()["state"] == "down")
        assert not link.could_cross(to(PERSON, 2))

    run(tmp_path, body)


def test_ac3_a_confirmation_only_while_a_message_from_there_awaits_one() -> None:
    clock = Clock()
    crossing = Crossing(clock)
    plain, multi = (3, b"abcd"), (10, bytes([0x13]) + b"abcd")
    others: list[Any] = [(10, b""), (10, bytes([0x12]) + b"abcd"), (5, b"abcd")]
    assert not crossing.could_be_for({}, *plain)
    crossing.came_over(0, b"a request")
    assert not crossing.could_be_for({}, *plain)
    crossing.came_over(2, b"a message")
    assert crossing.could_be_for({}, *plain) and crossing.could_be_for({}, *multi)
    assert not any(crossing.could_be_for({}, *other) for other in others)
    clock.now += cells.CONFIRM_S + 1
    assert not crossing.could_be_for({}, *plain)
