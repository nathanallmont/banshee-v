"""Item 34 AC12: the console shows who is in each area, what crossed, what stayed and why not."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from banshee_v import guest, site_link
from banshee_v.cells import Tally
from banshee_v.site_link import STAMP
from banshee_v.switch import TxResult
from banshee_v.virtual_modem import LOCAL_MINUTE_S, ModemConfig, VirtualModem
from test_app_role import until
from test_carry import (
    BOB,
    DIRECT,
    GROUP,
    TEXT,
    A,
    B,
    Pair,
    carrying,
    needs_openssl,
    quick,
    raw,
    settle,
    text,
)
from test_cells import HILL, PERSON, hear, key
from test_site_link import Two
from test_virtual_modem import LORA

__all__ = ["quick"]
STRANGER = b"\x99" + BOB


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def areas(link: Any) -> dict[str, Any]:
    found: dict[str, Any] = link.snapshot()["areas"]
    return found


def counts(link: Any) -> tuple[int, int, int, dict[str, int]]:
    now = areas(link)
    return now["over"], now["came"], now["kept"], now["refused"]


def test_ac12_counts_are_for_the_last_day_and_take_no_more_room_as_they_grow() -> None:
    clock = Clock()
    tally = Tally(clock)
    for _ in range(5000):
        tally.note("over")
    clock.now += 12 * 3600
    tally.note("over")
    tally.note("late")
    assert tally.day() == {"over": 5001, "late": 1}
    assert len(tally._parts) == 2
    clock.now += 12.5 * 3600
    assert tally.day() == {"over": 1, "late": 1}
    tally.clear()
    assert tally.day() == {}


@needs_openssl
def test_ac12_the_nodes_in_each_area_by_name_and_kind(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        there = areas(pair.a)["there"]
        assert there["count"] == 2
        assert [{k: n[k] for k in ("name", "kind", "key")} for n in there["nodes"]] == [
            {"name": "hill", "kind": 2, "key": key(HILL).hex()[:8]},
            {"name": "person", "kind": 1, "key": key(PERSON).hex()[:8]},
        ]
        assert [n["name"] for n in areas(pair.a)["here"]["nodes"]] == ["room"]
        hear(two.a, "person", 200)  # Moved, so in one list and no longer in the other.
        await until(lambda: areas(pair.b)["there"]["count"] == 2)
        for link, name in ((pair.a, "here"), (pair.b, "there")):
            assert "person" in [n["name"] for n in areas(link)[name]["nodes"]]
        for link, name in ((pair.a, "there"), (pair.b, "here")):
            assert areas(link)[name]["count"] == 1

    carrying(tmp_path, body)


@needs_openssl
def test_ac12_a_long_list_is_cut_but_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_link, "MAX_SHOWN", 1)

    async def body(two: Two, pair: Pair) -> None:
        there = areas(pair.a)["there"]
        assert there["count"] == 2 and len(there["nodes"]) == 1

    carrying(tmp_path, body)


@needs_openssl
def test_ac12_what_crossed_and_what_stayed(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        packet = raw(TEXT, text(1), [A[:1]])
        pair.a.carry(A, packet)
        pair.a.carry(A, packet)  # Once is once.
        pair.a.carry(A, raw(TEXT, text(2, STRANGER), [A[:1]]))
        pair.a.carry(A, raw(GROUP, text(3), [A[:1]]))
        pair.a.carry(A, raw(TEXT, text(4), [b"\x77"], DIRECT))
        await until(lambda: len(pair.at_b.heard) == 1)
        # Sent on at B: from the other site, so it neither stays nor crosses.
        pair.b.carry(B, raw(TEXT, text(1), [A[:1], B[:1]]))
        assert counts(pair.a) == (1, 0, 3, {})
        assert counts(pair.b) == (0, 1, 0, {})
        await two.b.cut()
        await until(lambda: pair.a.snapshot()["state"] == "down")
        pair.a.carry(A, raw(GROUP, text(5), [A[:1]]))  # Not joined now, so nothing to count.
        assert counts(pair.a) == (1, 0, 3, {})

    carrying(tmp_path, body)


@needs_openssl
def test_ac12_what_was_refused_and_why(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        await settle()
        link = pair.b
        now = link._clock()

        def comes(packet: bytes, at: float = now) -> None:
            link._take(site_link.CARRY, STAMP.pack(at) + packet)

        comes(raw(TEXT, text(1), [A[:1]]), now - 60)
        link.heard(raw(TEXT, text(2), []))
        comes(raw(TEXT, text(2), [A[:1]]))
        comes(raw(TEXT, text(2), [A[:1]]))
        comes(raw(GROUP, text(3), [A[:1]]))
        comes(b"")
        link._take(site_link.CARRY, b"")
        assert counts(link)[1:] == (6, 0, {"late": 1, "heard": 2, "not_allowed": 3})
        for number in range(site_link.CARRY_BURST + 4):
            comes(raw(TEXT, text(number + 10), [A[:1]]))
        assert counts(link)[3]["too_many"] in (3, 4)  # One more may be allowed by now.
        link.not_sent("airtime")
        assert counts(link)[3]["airtime"] == 1

    carrying(tmp_path, body)


@needs_openssl
def test_ac12_one_the_line_would_not_take_did_not_cross(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        peer: Any = pair.a._peer
        peer.write = lambda _data: False
        assert pair.a.carry(A, raw(TEXT, text(1), [B[:1]], DIRECT)) is False
        assert counts(pair.a) == (0, 0, 0, {"line": 1})

    carrying(tmp_path, body)


@needs_openssl
def test_ac12_ending_the_link_ends_the_counts(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        pair.a.carry(A, raw(TEXT, text(1), [A[:1]]))
        pair.a.end()
        assert counts(pair.a) == (0, 0, 0, {})
        assert areas(pair.a)["here"] == areas(pair.a)["there"] == {"count": 0, "nodes": []}

    carrying(tmp_path, body)


@needs_openssl
def test_ac12_no_contents_are_shown_or_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    async def body(two: Two, pair: Pair) -> None:
        for number, to in ((0x5A, None), (0x5B, STRANGER)):
            pair.a.carry(A, raw(TEXT, text(number, *([to] if to else [])), [A[:1]]))
        await until(lambda: len(pair.at_b.heard) == 1)
        pair.b._take(site_link.CARRY, STAMP.pack(-1e6) + raw(TEXT, b"\x5c" * 20, [A[:1]]))
        shown = json.dumps([pair.a.snapshot(), pair.b.snapshot()]) + caplog.text
        for number in (0x5A, 0x5B, 0x5C):
            some = bytes([number]) * 4
            assert some.hex() not in shown and some.decode() not in shown
            assert repr(some)[2:-1] not in shown

    carrying(tmp_path, body)


# The repeater's end: what came over but was not sent on the air.


class Radio:
    packets_in = packets_out = 0
    last_result: TxResult | None = None

    def __init__(self, reason: Any) -> None:
        self.reason = reason

    def set_rx_callback(self, callback: Any) -> None: ...

    async def send(self, *_: Any, **__: Any) -> dict[str, Any] | None:
        self.last_result = TxResult(self.reason)
        return {} if self.reason == "sent" else None


def said(reason: Any, packets: list[bytes], **more: Any) -> list[str]:
    why: list[str] = []
    config = ModemConfig(lora=LORA, frequency_hz=869_618_000, tx_power_dbm=10, sync_word=0x12)
    one = VirtualModem(
        Radio(reason),  # type: ignore[arg-type]
        config,
        token="t",
        port=0,
        visiting=lambda packet: packet[:1] == b"v",
        not_sent=why.append,
        minute_s=LOCAL_MINUTE_S,
        **more,
    )

    async def body() -> None:
        for packet in packets:
            await one._transmit(packet)

    asyncio.run(body())
    return why


@pytest.mark.parametrize(
    ("reason", "why"),
    [
        ("sent", []),
        ("over_budget", ["airtime"]),
        ("never_fits", ["airtime"]),
        ("queue_full", ["too_many"]),
        ("skipped", ["not_needed"]),
        ("failed", ["radio"]),
        ("stopped", ["radio"]),
    ],
)
def test_ac12_why_the_radio_did_not_send_it(reason: str, why: list[str]) -> None:
    assert said(reason, [b"v"]) == why
    assert said(reason, [b"h"]) == []  # This area's own are not the other site's business.


def test_ac12_the_repeaters_own_rules_and_the_minute_are_reasons_too() -> None:
    assert said("sent", [b"v", b"h"], tx_filter=lambda _p: False) == ["heard"]
    assert said("sent", [b"v", b"h"], wanted=lambda _p: False) == ["not_needed"]
    many = said("sent", [b"v" + bytes(200)] * 20)
    assert many and set(many) == {"airtime"}


def test_ac12_a_linked_repeater_tells_the_link(monkeypatch: pytest.MonkeyPatch) -> None:
    class StopError(Exception): ...

    class Link:
        def __init__(self) -> None:
            self.told: list[str] = []

        def visiting(self, packet: bytes) -> bool:
            return True

        def not_sent(self, why: str) -> None:
            self.told.append(why)

    given: dict[str, Any] = {}

    def made(*_: Any, **more: Any) -> None:
        given.update(more)
        raise StopError

    monkeypatch.setattr(guest, "VirtualModem", made)
    link: Any = Link()
    config = ModemConfig(lora=LORA, frequency_hz=869_618_000, tx_power_dbm=10, sync_word=0x12)
    for router_key in (A, None):  # A repeater, then a room.
        role = guest.GuestRole(
            command=[],
            config=config,
            token="t",
            port=0,
            tx_filter=None,
            router_key=router_key,
            link=link,
        )
        with pytest.raises(StopError):
            asyncio.run(role.run(Radio("sent")))  # type: ignore[arg-type]
        assert (given["not_sent"] is None) is (router_key is None)
        if given["not_sent"] is not None:
            given["not_sent"]("airtime")
    assert link.told == ["airtime"]
