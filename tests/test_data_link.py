"""Item 26: banshee-v data received and sent through the switch (AC3, AC5, AC7, AC9)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet

from banshee_v import carriers
from banshee_v.budget import AirtimeBudget
from banshee_v.carriers import PUBLIC_KEY
from banshee_v.channel_keys import ChannelKeys
from banshee_v.classes import BULK, CHAT, Class
from banshee_v.data_link import DataLink, NodeKeys
from banshee_v.envelope import TEST, EnvelopeError, Kind, Message
from banshee_v.keys import write_key_file
from banshee_v.roles import RoleManager
from banshee_v.service import on_heard
from banshee_v.switch import RadioSwitch, TxResult
from fake_radio import FakeRadio
from test_advert import AdvertRole
from test_roles import LORA, settle

ALICE, BOB = LocalIdentity(b"\x01" * 32), LocalIdentity(b"\x02" * 32)
A, B = ALICE.get_public_key(), BOB.get_public_key()
TALK = Kind(20, "talk", CHAT, public=True)
KINDS = {k.number: k for k in (TEST, TALK)}


class Link:
    """A link on a fake radio, with BOB as the role's key."""

    def __init__(self, tmp_path: Path, share: float = 0.05, total: float = 0.1) -> None:
        key_file = tmp_path / "role.key"
        write_key_file(key_file, b"\x02" * 32)
        self.keys = ChannelKeys(tmp_path / "channels.json")
        self.got: list[tuple[str, Message]] = []
        self.link = DataLink(self.keys, NodeKeys(lambda: [key_file]), peers=[A], kinds=KINDS)
        self.link.on_message(lambda source, message, _: self.got.append((source[0], message)))
        self.radio = FakeRadio()
        budget = AirtimeBudget(total_fraction=total, window_s=3600, shares={"role": share})
        self.switch = RadioSwitch(
            self.radio, budget, LORA, on_heard=on_heard(None, None, None, self.link)
        )
        self.manager = RoleManager(self.switch, {"role": AdvertRole()}, stale_after_s=600)
        self.link.attach(self.manager.send_as, flood_hash_size=2)


def run(tmp_path: Path, body: Callable[[Link], Awaitable[None]], **more: Any) -> None:
    async def main() -> None:
        link = Link(tmp_path, **more)
        await link.switch.start()
        await link.manager.start_all()
        await settle()
        await body(link)
        await link.manager.stop_all()
        await link.switch.stop()

    asyncio.run(main())


def test_data_heard_on_each_carrier_is_given_once(tmp_path: Path) -> None:
    async def body(t: Link) -> None:
        t.keys.add("Family")
        near = carriers.Path(b"")
        packets = [
            carriers.to_channel(TEST, b"1" * 400, 1, PUBLIC_KEY),
            carriers.to_channel(TEST, b"2", 2, t.keys.key("Family")),
            carriers.to_node(TEST, b"3", 3, ALICE, B),
            carriers.in_clear(TEST, b"4", 4, B, path=near, marked=[B]),
        ]
        for _ in range(2):  # Repeaters pass each on, so each is heard more than once.
            for raw in (raw for raws in packets for raw in raws):
                t.radio.hear(raw)
        assert [(where, m.data) for where, m in t.got] == [
            ("public", b"1" * 400),
            ("private", b"2"),
            ("node", b"3"),
            ("clear", b"4"),
        ]

    run(tmp_path, body)


def test_a_channel_added_or_removed_counts_at_once(tmp_path: Path) -> None:
    async def body(t: Link) -> None:
        key = bytes(range(16))
        t.radio.hear(carriers.to_channel(TEST, b"a", 1, key)[0])
        t.keys.add("Family", key.hex())
        t.radio.hear(carriers.to_channel(TEST, b"b", 2, key)[0])
        t.keys.remove("Family")
        t.radio.hear(carriers.to_channel(TEST, b"c", 3, key)[0])
        assert [m.data for _, m in t.got] == [b"b"]

    run(tmp_path, body)


def test_drops_are_counted_once_and_stop_nothing(tmp_path: Path) -> None:
    async def body(t: Link) -> None:
        unknown = carriers.to_channel(Kind(40, "later", public=True), b"x", 1, PUBLIC_KEY)[0]
        for raw in (unknown, unknown, b"\xff" * 30, b""):
            t.link.heard(raw, -90, 5.0)
        assert t.link.snapshot()["dropped"] == {"unknown": 1}
        t.radio.hear(carriers.to_channel(TEST, b"ok", 2, PUBLIC_KEY)[0])
        assert len(t.got) == 1
        assert t.link.snapshot()["received"] == 1

    run(tmp_path, body)


def test_one_listener_failing_does_not_stop_the_next(tmp_path: Path) -> None:
    async def body(t: Link) -> None:
        later: list[Message] = []

        def broken(*_: object) -> None:
            raise RuntimeError("no")

        t.link.on_message(broken)
        t.link.on_message(lambda _, message, __: later.append(message))
        t.radio.hear(carriers.to_channel(TEST, b"ok", 2, PUBLIC_KEY)[0])
        assert len(later) == 1

    run(tmp_path, body)


def test_sending_goes_out_as_the_role_and_is_not_given_back(tmp_path: Path) -> None:
    async def body(t: Link) -> None:
        sent = await t.link.to_channel("role", TEST, b"x" * 400)
        assert sent.accepted and (sent.pieces, sent.of) == (3, 3)
        assert len(t.radio.sent) == 3
        assert t.manager.health()["role"]["packets_out"] == 3
        packet = Packet()
        packet.read_from(t.radio.sent[0])
        assert packet.is_route_flood() and packet.get_path_hash_size() == 2
        for raw in list(t.radio.sent):  # A repeater passes our own packets on.
            t.radio.hear(raw)
        assert t.got == []
        assert t.link.snapshot()["received"] == 0

    run(tmp_path, body)


def test_what_it_sends_another_install_reads(tmp_path: Path) -> None:
    async def body(t: Link) -> None:
        t.keys.add("Family")
        near = carriers.Path(b"")
        await t.link.to_channel("role", TEST, b"1", channel="Family")
        await t.link.to_node("role", TEST, b"2", A, sender=BOB)
        await t.link.in_clear("role", TEST, b"3", A, path=near)
        read = [
            carriers.read(raw, channels=[t.keys.key("Family")], nodes=[ALICE], peers=[B])
            for raw in t.radio.sent
        ]
        assert [r.source[0] for r in read if r] == ["private", "node", "clear"]
        assert [r.envelope[4:] for r in read if r] == [b"1", b"2", b"3"]

    run(tmp_path, body)


@pytest.mark.parametrize(("kind", "klass"), [(TEST, BULK), (TALK, CHAT)])
def test_the_kind_sets_the_airtime_class_on_every_carrier(
    tmp_path: Path, kind: Kind, klass: Class
) -> None:
    async def body(t: Link) -> None:
        asked: list[Class | None] = []

        async def send(role: str, raw: bytes, /, klass: Class | None = None) -> TxResult:
            asked.append(klass)
            return TxResult("sent")

        t.link.attach(send)
        await t.link.to_channel("role", kind, b"x")
        await t.link.to_node("role", kind, b"x", A, sender=BOB)
        assert asked == [klass, klass]
        # And the switch charges it to that class: a request would be Chat by its header.
        t.link.attach(t.manager.send_as)
        await t.link.to_node("role", kind, b"y", A, sender=BOB)
        used = t.switch.budget.used_by_class("role")
        assert used[klass] > 0 and sum(used.values()) == used[klass]

    run(tmp_path, body)


def test_a_refusal_stops_the_rest_and_says_so(tmp_path: Path) -> None:
    async def body(t: Link) -> None:
        sent = await t.link.to_channel("role", TEST, bytes(20_000))
        assert not sent.accepted
        assert 0 < sent.pieces < sent.of
        assert sent.last.reason == "over_budget"

    run(tmp_path, body, share=0.001, total=0.002)


def test_what_may_not_go_is_refused_before_the_radio(tmp_path: Path) -> None:
    async def body(t: Link) -> None:
        with pytest.raises(EnvelopeError, match="direct path"):
            await t.link.in_clear("role", TEST, b"x", A, path=None)
        with pytest.raises(EnvelopeError, match="banshee-v node"):
            await t.link.in_clear("role", TEST, b"x", b"\x09" * 32, path=carriers.Path(b""))
        with pytest.raises(KeyError):
            await t.link.to_channel("role", TEST, b"x", channel="nobody")
        assert t.radio.sent == []
        await t.manager.stop("role")
        sent = await t.link.to_channel("role", TEST, b"x")
        assert (sent.accepted, sent.pieces) == (False, 0)

    run(tmp_path, body)


def test_a_role_given_a_new_key_is_read_with_it(tmp_path: Path) -> None:
    file = tmp_path / "role.key"
    write_key_file(file, b"\x02" * 32)
    keys = NodeKeys(lambda: [file, tmp_path / "missing.key"])
    assert [k.get_public_key() for k in keys] == [B]
    file.unlink()
    write_key_file(file, b"\x01" * 32 + b"\x01" * 32)
    assert [k.get_public_key() for k in keys] != [B]


def test_what_one_of_our_nodes_sent_is_given_to_the_others_here_once(tmp_path: Path) -> None:
    """Item 20 AC13, in pieces too; not when another role puts the same packet on the air."""

    async def body(t: Link) -> None:
        own: list[Message] = []
        t.link.on_message(lambda _, message, __: own.append(message), "role".__eq__)
        await t.link.to_channel("role", TEST, b"x" * 400)
        for role in ("relay", "role", "role"):
            for raw in t.radio.sent:
                t.link.sent(role, raw)
            assert [m.data for _, m in t.got] == ([] if role == "relay" else [b"x" * 400])
        assert own == []
        assert t.link.snapshot()["received"] == 0

    run(tmp_path, body)
