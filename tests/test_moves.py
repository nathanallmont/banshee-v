"""Item 34 AC8: a node that moves from one site's cell to the other's is followed."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from test_app_role import until
from test_carry import DIRECT, TEXT, A, B, Pair, carrying, needs_openssl, quick, raw, text
from test_cells import HILL, PERSON, hear, key
from test_site_link import Two

__all__ = ["quick"]


def flood(number: int) -> bytes:
    return raw(TEXT, text(number), [A[:1]])


def stamp_there(link: Any) -> int:
    return int(link._heard_there.nodes()[key(PERSON)].stamp)


@needs_openssl
def test_ac8_the_newest_advert_says_where_a_node_is(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        assert pair.a.could_cross(flood(1))  # At B, as Pair starts.
        assert pair.a.snapshot()["heard_there"] == 2
        hear(two.a, "person", 200)  # Now at A.
        assert not pair.a.could_cross(flood(2))
        assert pair.a.snapshot()["heard_there"] == 1
        await until(lambda: key(PERSON) in pair.b._heard_there.nodes())
        assert pair.b.could_cross(flood(3))
        hear(two.b, "person", 300)  # And back at B.
        await until(lambda: stamp_there(pair.a) == 300)
        assert pair.a.could_cross(flood(4))
        assert not pair.b.could_cross(flood(5))

    carrying(tmp_path, body)


@needs_openssl
def test_ac8_an_old_advert_played_again_moves_nobody(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        hear(two.b, "person", 300)
        await until(lambda: stamp_there(pair.a) == 300)
        hear(two.a, "person", 100)  # Never heard at A before, so listed, but older.
        await until(lambda: key(PERSON) in pair.b._heard_there.nodes())
        assert pair.a.could_cross(flood(1))
        assert not pair.b.could_cross(flood(2))

    carrying(tmp_path, body)


@needs_openssl
def test_ac8_a_node_whose_newest_advert_both_heard_is_at_both(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        hear(two.a, "person", 100)
        await until(lambda: key(PERSON) in pair.b._heard_there.nodes())
        assert pair.a.could_cross(flood(1)) and pair.b.could_cross(flood(2))

    carrying(tmp_path, body)


@needs_openssl
def test_ac8_a_route_already_in_use_is_left_to_work(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        hear(two.a, "person", 200)
        packet = raw(TEXT, text(1), [B[:1]], DIRECT)
        assert pair.a.carry(A, packet) is True
        await until(lambda: pair.at_b.heard == [packet])

    carrying(tmp_path, body)


@needs_openssl
def test_ac8_one_node_moving_takes_no_other_with_it(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        hear(two.a, "person", 200)
        assert pair.a.could_cross(raw(TEXT, text(1, key(HILL)[:1] + b"\x0b"), [A[:1]]))
        # A companion the other site hosts is there, whoever's radio heard it last.
        phone = two.b.key()[:1] + b"\x0b"
        assert pair.a.could_cross(raw(TEXT, text(2, phone), [A[:1]]))

    carrying(tmp_path, body)


@needs_openssl
def test_ac8_a_move_while_the_link_was_down_is_told_when_it_returns(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        await two.b.cut()
        await until(lambda: two.a.link.snapshot()["state"] == "down")
        hear(two.a, "person", 200)
        two.b.task = asyncio.create_task(two.b.link.run())
        await two.up()
        await until(lambda: key(PERSON) in pair.b._heard_there.nodes())
        assert pair.b.could_cross(flood(1)) and not pair.a.could_cross(flood(2))

    carrying(tmp_path, body)
