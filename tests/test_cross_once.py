"""Item 34 AC6, AC7 and AC11: across once, not again where it was heard, and nothing held back."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from banshee_v import site_link
from banshee_v.guest import GuestRole
from banshee_v.send_rules import FORGET_AFTER_S, HeardFloods, HeardPackets, RelayLimits
from test_app_role import until
from test_carry import (
    ACK,
    BOB,
    DIRECT,
    TEXT,
    A,
    B,
    Pair,
    carrying,
    handed_over,
    needs_openssl,
    quick,
    raw,
    settle,
    text,
)
from test_cells import hear, there
from test_site_link import Two

__all__ = ["quick"]
X = b"\x77"


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


# What a radio has heard.


def test_ac7_a_flood_heard_by_any_route_was_heard() -> None:
    clock = Clock()
    heard = HeardPackets(clock)
    heard.note(raw(TEXT, text(1), [X]))
    assert heard.before(raw(TEXT, text(1), [A[:1]]))
    assert heard.before(raw(TEXT, text(1), [B[:1]], DIRECT))
    assert not heard.before(raw(TEXT, text(2), [A[:1]]))
    clock.now += FORGET_AFTER_S + 1
    assert not heard.before(raw(TEXT, text(1), [A[:1]]))
    assert len(heard) == 0


def test_ac7_a_direct_packet_counts_only_once_it_has_come_as_far() -> None:
    heard = HeardPackets(Clock())
    here = raw(TEXT, text(1), [B[:1], X], DIRECT)
    heard.note(raw(TEXT, text(1), [A[:1], B[:1], X], DIRECT))  # Still on its way to us.
    assert not heard.before(here)
    heard.note(here)
    heard.note(raw(TEXT, text(1), [A[:1], B[:1], X], DIRECT))  # A late copy changes nothing.
    assert heard.before(here)
    assert not heard.before(raw(TEXT, text(1), [A[:1]]))  # A flood goes to others as well.


def test_ac7_nonsense_was_never_heard() -> None:
    heard = HeardPackets(Clock())
    for bad in (b"", b"\xff" * 300):
        heard.note(bad)
        assert not heard.before(bad)
    assert len(heard) == 0


# At the site it is for.


@needs_openssl
@pytest.mark.parametrize("route", [1, DIRECT])
def test_ac7_what_our_radio_heard_is_not_given_to_our_repeater_again(
    tmp_path: Path, route: int
) -> None:
    async def body(two: Two, pair: Pair) -> None:
        path = [A[:1]] if route == 1 else [B[:1]]
        pair.b.heard(raw(TEXT, text(1), [X] if route == 1 else path, route))
        pair.a.carry(A, raw(TEXT, text(1), path, route))
        pair.a.carry(A, raw(TEXT, text(2), path, route))
        await until(lambda: len(pair.at_b.heard) == 1)
        await settle()
        assert pair.at_b.heard == [raw(TEXT, text(2), path, route)]
        # Our own area's, so not in the other site's part of the airtime.
        assert not pair.b.visiting(raw(TEXT, text(1), path, route))

    carrying(tmp_path, body)


@needs_openssl
def test_ac7_one_heard_on_its_way_to_the_other_repeater_still_crosses(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        pair.b.heard(raw(TEXT, text(1), [A[:1], B[:1]], DIRECT))
        packet = raw(TEXT, text(1), [B[:1]], DIRECT)
        assert pair.a.carry(A, packet) is True
        await until(lambda: pair.at_b.heard == [packet])

    carrying(tmp_path, body)


@needs_openssl
def test_ac6_when_both_heard_it_it_crosses_once_and_comes_back_to_neither(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        room = there(two.b).pop()
        hear(two.b, "room", 200)
        await until(lambda: room in there(two.a))
        packet = raw(TEXT, text(1, room[:1] + BOB), [])
        by_a, by_b = handed_over(pair.a), handed_over(pair.b)
        pair.a.heard(packet)
        pair.b.heard(packet)
        pair.a.carry(A, raw(TEXT, text(1, room[:1] + BOB), [A[:1]]))
        await settle()
        assert pair.b.carry(B, raw(TEXT, text(1, room[:1] + BOB), [B[:1]])) is False
        await settle()
        assert (len(by_a), len(by_b)) == (1, 0)
        assert pair.at_a.heard == pair.at_b.heard == []

    carrying(tmp_path, body)


@needs_openssl
def test_ac6_both_at_the_same_moment_reach_neither(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        room = there(two.b).pop()
        hear(two.b, "room", 200)
        await until(lambda: room in there(two.a))
        for link in (pair.a, pair.b):
            link.heard(raw(TEXT, text(1, room[:1] + BOB), []))
        pair.a.carry(A, raw(TEXT, text(1, room[:1] + BOB), [A[:1]]))
        pair.b.carry(B, raw(TEXT, text(1, room[:1] + BOB), [B[:1]]))
        await settle()
        assert pair.at_a.heard == pair.at_b.heard == []

    carrying(tmp_path, body)


@needs_openssl
def test_ac7_stopping_forgets_what_was_heard(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        pair.b.heard(raw(TEXT, text(1), [X]))
        assert len(pair.b._by_radio) > 0
        pair.b.share(False)
        pair.b.heard(raw(TEXT, text(2), [X]))
        assert len(pair.b._by_radio) == 0

    carrying(tmp_path, body)


def test_ac7_while_it_waits_another_repeater_here_may_pass_it_on() -> None:
    class Modem:
        def hear(self, packet: bytes) -> None: ...

    limits = RelayLimits(4, HeardFloods(Clock()), clock=Clock())
    guest: Any = GuestRole.__new__(GuestRole)
    guest.modem, guest._wanted = Modem(), limits
    came, ours = raw(TEXT, text(1), [A[:1]]), raw(TEXT, text(1), [A[:1], B[:1]])
    guest.hear_by_link(came)
    limits.heard.heard(came)  # The other site's repeater, by radio: ours still passes it on.
    assert limits(ours)
    limits.heard.heard(raw(TEXT, text(1), [A[:1], X]))
    assert not limits(ours)
    # The same when that is the first our radio hears of it.
    guest.hear_by_link(raw(TEXT, text(2), [A[:1]]))
    limits.heard.heard(raw(TEXT, text(2), [A[:1], X]))
    assert not limits(raw(TEXT, text(2), [A[:1], B[:1]]))
    guest._wanted = None  # A repeater with no limits set.
    guest.hear_by_link(came)


# The link down, or as good as.


def ahead(clock: Callable[[], float], shift: float) -> float:
    return clock() + shift


def stopped(link: Any) -> Any:
    """Nothing more is read from the other site until the transport returned here resumes."""
    transport = link._peer.writer.transport
    transport.pause_reading()
    return transport


@needs_openssl
def test_ac11_what_was_held_up_is_dropped_when_the_line_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_link, "LATE_S", 0.3)

    async def body(two: Two, pair: Pair) -> None:
        await settle()
        line = stopped(pair.b)
        for number in range(8):
            pair.a.carry(A, raw(TEXT, text(number), [A[:1]]))
        await asyncio.sleep(0.8)
        line.resume_reading()
        await settle()
        assert pair.at_b.heard == []
        late = raw(TEXT, text(20), [A[:1]])
        pair.a.carry(A, late)
        await until(lambda: pair.at_b.heard == [late])  # The link itself is as good as before.

    carrying(tmp_path, body)


@needs_openssl
def test_ac11_a_quiet_line_carries_nothing_and_all_is_sent_here_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(two: Two, pair: Pair) -> None:
        given, packet = handed_over(pair.a), raw(TEXT, text(1), [B[:1]], DIRECT)
        clock = Clock()
        clock.now = pair.a._clock() + site_link.QUIET_S + 5
        line = stopped(pair.a)
        await settle()
        pair.a._clock = clock
        assert pair.a.carry(A, packet) is False
        assert pair.a.snapshot()["carries"] == "waiting"
        assert given == []
        line.resume_reading()
        await until(lambda: pair.a.snapshot()["carries"] == "on")
        assert pair.a.carry(A, packet) is True

    carrying(tmp_path, body)


@needs_openssl
def test_ac11_the_two_clocks_need_not_agree(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        real = pair.a._clock
        for shift in (5000.0, 15000.0):
            await two.b.cut()
            await until(lambda: two.a.link.snapshot()["state"] == "down")
            pair.a._clock = partial(ahead, real, shift)
            two.b.task = asyncio.create_task(two.b.link.run())
            await two.up()
            await until(lambda: pair.a.snapshot()["carries"] == "on")
            await settle()
            packet = raw(TEXT, text(int(shift // 5000)), [A[:1]])
            pair.a.carry(A, packet)
            await until(partial(pair.at_b.heard.__contains__, packet))

    carrying(tmp_path, body)


@needs_openssl
def test_ac11_a_packet_without_its_time_is_left_alone(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        for short in (b"", b"1234567"):
            pair.b._take(site_link.CARRY, short)
            pair.b._take(site_link.PING, short)
        assert pair.at_b.heard == []
        assert pair.b.snapshot()["carries"] == "on"

    carrying(tmp_path, body)


def test_ac11_a_clock_that_drifts_over_days_does_not_make_packets_late() -> None:
    from banshee_v.site_link import _Lag

    lag, ours, theirs = _Lag(), 0.0, 500.0
    for _ in range(2 * 8640):  # Two days, ours fast by 100 parts in a million.
        ours, theirs = ours + 10.001, theirs + 10
        lag.note(ours, theirs)
    assert lag.of(ours + 0.2, theirs) < 0.5
    assert lag.of(ours + 20, theirs) > 19


# The guest's confirmations are packets like any other.


@needs_openssl
def test_ac7_a_confirmation_heard_by_radio_is_not_sent_again(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        pair.a.carry(A, raw(TEXT, text(1), [B[:1]], DIRECT))
        await until(lambda: len(pair.at_b.heard) == 1)
        confirm = raw(ACK, b"abcd", [A[:1]], DIRECT)
        pair.a.heard(confirm)
        pair.b.carry(B, confirm)
        await settle()
        assert pair.at_a.heard == []

    carrying(tmp_path, body)
