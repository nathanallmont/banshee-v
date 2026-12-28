"""Item 34 AC13: what test_two_cells.py leaves of each criterion, with the same real repeaters."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from test_two_cells import (
    REPEATER_PYTHON,
    SETTINGS,
    TEMPLATE,
    Air,
    AirRadio,
    Person,
    Site,
    World,
    exchange,
    make_key,
    pytestmark,
    run,
    wait,
)

from banshee_v import build, cells, room_passwords, site_link
from banshee_v.airtime import time_on_air_s
from banshee_v.budget import AirtimeBudget
from banshee_v.link_sends import read
from banshee_v.roles import RoleManager
from banshee_v.settings import load_settings
from banshee_v.switch import RadioSwitch
from banshee_v.virtual_modem import VISITING_MINUTE_S
from test_carry import raw
from test_cells import advert as made_advert
from test_roles import LORA
from test_site_link import link_port

__all__ = ["pytestmark"]
ROOM = """
[[roles]]
name = "room"
kind = "guest"
share = 0.40
port = {port}
key_file = "keys/room.key"
host_key_file = "keys/room-host.key"
token_file = "keys/room.token"
command = ['{python}', "-m", "repeater.main", "--config", "{{{{config_file}}}}"]
config_template = "room.yaml.template"
config_file = "state/room.yaml"
send_rule = "room_server"
node_name = "Room"
advert_interval_hours = 12
"""


async def stays_here(world: World, text: str) -> None:
    """Bob writes to Alice, and nothing of it is sent in her area."""
    world.there.routes()
    number = await world.bob.says(world.alice, text)
    await asyncio.sleep(3)
    assert world.there.routes() == [] and number not in world.bob.confirmed
    assert text not in world.alice.read


def stranger(air: Air, packet: bytes) -> None:
    """Something sent by a radio that is none of ours."""
    for radio in air.radios:
        if radio.rx_callback is not None:
            radio.hear(packet)


def test_ac1_nothing_crosses_until_both_owners_ask_and_either_can_stop_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(world: World) -> None:
        await world.link_up()
        bob, alice, a, b = world.bob, world.alice, world.a.link, world.b.link
        await bob.meets(alice)
        await alice.meets(bob)
        await alice.role._companion.advertise(False)
        assert world.carries() == ["off", "off"]
        await stays_here(world, "off at both")
        a.share(True)
        await stays_here(world, "on at one")
        assert not a._heard_there.nodes() and world.carries() == ["waiting", "off"]
        b.share(True)
        await asyncio.sleep(1.1)  # Only what is heard from now on is told.
        for person in (bob, alice):
            await person.role._companion.advertise(False)
        await wait(lambda: a._heard_there.nodes() and b._heard_there.nodes())
        await exchange(world, bob, alice, "on at both")
        await asyncio.sleep(3)
        a.share(False)
        await wait(lambda: world.carries() == ["off", "waiting"])
        bob.role._companion.reset_path(alice.key)
        await stays_here(world, "stopped by one")

    run(tmp_path, monkeypatch, body)


def test_ac2_ac8_a_forged_or_old_advert_changes_nothing_and_the_unheard_drop_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(world: World) -> None:
        old: list[bytes] = []
        await world.join()
        bob, alice, link = world.bob, world.alice, world.a.link
        old.append(link._heard_there.nodes()[alice.key].payload)
        known = set(link._heard_there.nodes())
        forged = bytearray(made_advert("hill", int(time.time())))
        forged[-1] ^= 1
        stranger(world.there, raw(4, bytes(forged), []))
        await asyncio.sleep(1)
        assert set(link._heard_there.nodes()) == known
        await alice.moves(world.here)
        await wait(lambda: alice.key not in link._there_now())
        stranger(world.there, raw(4, old[0], [b"\x77"]))  # Her old advert, played again there.
        await asyncio.sleep(1)
        assert alice.key not in link._there_now()
        world.there.routes()
        await exchange(world, bob, alice, "still here")
        assert 2 not in [kind for kind, _, _ in world.there.routes()]
        await alice.moves(world.there)
        await wait(lambda: alice.key in link._there_now())
        await asyncio.sleep(3)
        later = time.monotonic
        for site in (world.a, world.b):  # Four days on, with nothing heard from her.
            for heard in (site.link._heard_here, site.link._heard_there):
                heard._clock = lambda: later() + cells.KEEP_S
        bob.role._companion.reset_path(alice.key)
        await stays_here(world, "not heard for days")

    run(tmp_path, monkeypatch, body)


def within(one: Any, those: list[Any]) -> bool:
    return one in those


class Room:
    """A room server on a radio of its own, at no linked site."""

    def __init__(self, folder: Path, air: Air) -> None:
        (folder / "keys").mkdir(parents=True)
        template = TEMPLATE.with_name("room-server.example.yaml.template").read_text("utf-8")
        template = template.replace("/var/lib/banshee-v/room", (folder / "data").as_posix())
        (folder / "room.yaml.template").write_text(template, "utf-8")
        python = REPEATER_PYTHON or sys.executable
        head = SETTINGS.split("[[roles]]")[0]
        (folder / "s.toml").write_text(
            head + ROOM.format(port=link_port(), python=python), encoding="utf-8"
        )
        settings = load_settings(folder / "s.toml")
        for name in ("room", "room-host"):
            make_key(folder / "keys" / f"{name}.key")
        room_passwords.save(folder / "keys" / "room.passwords.json", "test-admin", "test-guest")
        self.role: Any = build.build_roles(settings)["room"]
        budget = AirtimeBudget(total_fraction=0.5, window_s=3600, shares=settings.shares)
        self.switch = RadioSwitch(air.radio(), budget, settings.lora)
        self.manager = RoleManager(self.switch, {"room": self.role}, stale_after_s=600)

    async def start(self) -> None:
        await self.switch.start()
        await self.manager.start_all()
        await wait(lambda: getattr(self.role, "modem", None) and self.role.modem.ready)
        await asyncio.sleep(2)

    async def stop(self) -> None:
        await self.manager.stop_all()
        await self.switch.stop()


def test_ac3_a_room_in_the_other_area_can_be_used_and_the_rest_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhop_core.companion.models import Contact

    async def body(world: World) -> None:
        await world.join()
        bob, alice, link = world.bob, world.alice, world.a.link
        room = Room(tmp_path / "room", world.there)
        await room.start()
        try:
            await room.manager.advert("room", flood=False)
            await wait(lambda: 3 in [n.kind for n in link._heard_there.nodes().values()])
            (key,) = [k for k, n in link._heard_there.nodes().items() if n.kind == 3]
            for person in (bob, alice):
                companion = person.role._companion
                companion.add_update_contact(
                    Contact(public_key=key, name="room", adv_type=3, out_path_len=-1)
                )
                said = await companion.send_login(key, "test-guest")
                assert said["success"], said
            await asyncio.sleep(3)
            for frm, to, text in ((bob, alice, "a post"), (alice, bob, "a reply")):
                sent = await frm.role._companion.send_text_message(
                    key, text, attempt=0, wait_for_ack=False
                )
                await wait(partial(within, sent.expected_ack, frm.confirmed), 30)
                await wait(partial(within, text, to.read), 45)
                assert to.read.count(text) == 1
            await asyncio.sleep(3)  # The last confirmation goes back.
        finally:
            await room.stop()
        world.there.routes()
        before = link.snapshot()["areas"]["over"]
        await bob.role._companion.advertise(True)
        bob.role._companion.set_channel(1, "test", bytes(range(32)))
        assert (await bob.role._companion.send_channel_message(1, "to everyone")).success
        stranger(world.here, raw(2, b"\x99\x98" + bytes(18), []))  # For nobody that is listed.
        stranger(world.here, raw(9, bytes(20), []))
        await asyncio.sleep(3)
        assert world.there.routes() == [] and world.here.routes() != []
        assert link.snapshot()["areas"]["over"] == before

    run(tmp_path, monkeypatch, body)


def test_ac5_ac12_unopened_unchanged_counted_and_never_written_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    words = "zebra-quartz"

    async def body(world: World) -> None:
        await world.join()
        bob, alice, a, b = world.bob, world.alice, world.a, world.b
        start = [dict(site.link.snapshot()["areas"]) for site in (a, b)]
        await exchange(world, bob, alice, f"{words} one")
        await asyncio.sleep(3)
        await exchange(world, alice, bob, f"{words} two")
        await asyncio.sleep(3)
        now = [site.link.snapshot()["areas"] for site in (a, b)]
        here = {read(packet) for packet in world.here.sent}
        there = {read(packet) for packet in world.there.sent}
        # What each repeater sent for the other site is, but for its route, what was sent there.
        for site, other in ((a, there), (b, here)):
            sent = [p for p in site.radio.sent if site.link.visiting(p)]
            assert sent and {read(packet) for packet in sent} <= other
        for one, two in ((0, 1), (1, 0)):
            over = now[one]["over"] - start[one]["over"]
            assert over > 0 and over == now[two]["came"] - start[two]["came"]
        assert {n["name"] for n in now[0]["there"]["nodes"]} >= {"Alice"}

    run(tmp_path, monkeypatch, body)
    # The two people's own radios run in this process too, and say what they send.
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("banshee_v")]
    assert ours and words not in "\n".join(ours)
    for file in (f for site in "ab" for f in (tmp_path / site).rglob("*") if f.is_file()):
        held = file.read_bytes()
        assert words.encode() not in held, file
        for first in (0x21, 0x32):  # Bob's and Alice's private keys.
            assert bytes([first]) * 32 not in held and (f"{first:02x}" * 32).encode() not in held


def test_ac9_nobody_unpicked_is_announced_and_a_picked_one_once_a_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_link, "ANNOUNCE_GAP_S", 0.0)

    async def body(world: World) -> None:
        await world.join()
        alice, link = world.alice, world.a.link
        link.announce(alice.key.hex(), True)

        def adverts(air: Air) -> int:
            return sum(1 for packet in air.sent if read(packet)[0] == 4)

        await wait(lambda: adverts(world.here) == 1)
        first = link._heard_there.nodes()[alice.key].stamp
        await asyncio.sleep(1.1)
        await alice.role._companion.advertise(False)
        await wait(lambda: link._heard_there.nodes()[alice.key].stamp > first)
        await asyncio.sleep(3)
        assert adverts(world.here) == 1
        assert adverts(world.there) == 1  # Her own; nothing of Bob's.

    run(tmp_path, monkeypatch, body)


def test_ac10_a_flood_from_the_other_area_leaves_room_for_this_ones_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(world: World) -> None:
        await world.join()
        carol, desk = Person(tmp_path, "Carol", 0x43, world.there), world.b.desk
        assert carol.key[:1] == b"\x22"  # Kept for her: no node made here has it.
        await carol.start()
        try:
            await carol.meets(desk)
            await desk.meets(carol)
            for number in range(60):
                many = world.alice.key[:1] + b"\x0b" + number.to_bytes(2, "big") * 20
                stranger(world.here, raw(2, many, []))
                if number % 20 == 10:
                    await exchange(world, carol, desk, f"while it floods {number}")
                    await exchange(world, desk, carol, f"and back {number}")
                await asyncio.sleep(0.05)
            await asyncio.sleep(5)
            sent = [p for p in world.b.radio.sent if world.b.link.visiting(p)]
            used = [time_on_air_s(LORA, len(packet)) for packet in sent]
            assert 0 < len(sent) < 60 and sum(used) <= VISITING_MINUTE_S + max(used)
            assert world.b.link.snapshot()["areas"]["refused"]
        finally:
            await carol.stop()

    run(tmp_path, monkeypatch, body)


class Both:
    """The air of a radio that reaches both areas."""

    def __init__(self, *airs: Air) -> None:
        self.airs = airs

    def spread(self, radio: AirRadio, data: bytes) -> None:
        for air in self.airs:
            air.spread(radio, data)


def goes(frm: Person, to: Person, route: bytes) -> None:
    """The route one person's radio has for the other: each repeater's first byte."""
    from openhop_core.companion.models import Contact

    frm.role._companion.add_update_contact(
        Contact(public_key=to.key, name="them", adv_type=1, out_path=route, out_path_len=len(route))
    )


def test_a_repeater_that_reaches_both_areas_does_no_harm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The requirement's limits: the areas are joined by radio already, by someone else's."""

    async def body(world: World) -> None:
        await world.join()
        monkeypatch.setattr("banshee_v.build.LOCAL_MINUTE_S", 60.0)  # Not what is tested here.
        hill = Site(tmp_path / "hill", world.here, monkeypatch)
        world.there.radios.append(hill.radio)
        hill.radio.air = Both(world.here, world.there)  # type: ignore[assignment]
        await hill.start()
        try:
            relay: Any = hill.manager.role("relay")
            await wait(lambda: getattr(relay, "modem", None) and relay.modem.ready)
            await asyncio.sleep(2)
            bob, alice = world.bob, world.alice
            # Alice kept the way by radio and Bob the way by the link, as either may come first.
            goes(alice, bob, hill.key[:1])
            goes(bob, alice, world.a.key[:1] + world.b.key[:1])
            await exchange(world, alice, bob, "there by radio, confirmed by the link")
            for number in range(2):
                bob.role._companion.reset_path(alice.key)
                alice.role._companion.reset_path(bob.key)
                await exchange(world, bob, alice, f"ask {number}")
                await asyncio.sleep(3)
                await exchange(world, alice, bob, f"answer {number}")
                await asyncio.sleep(1)
            assert (len(alice.read), len(bob.read)) == (2, 3)
        finally:
            await hill.stop()

    run(tmp_path, monkeypatch, body)
