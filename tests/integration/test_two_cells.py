"""Item 34 AC4: two banshee-v sites with real repeaters, and one ordinary radio near each."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet

from banshee_v import build, room_passwords, site_link
from banshee_v.app_role import AppHost
from banshee_v.budget import AirtimeBudget
from banshee_v.keys import load_or_create_seed
from banshee_v.roles import CompanionRole, RoleManager
from banshee_v.send_rules import HeardFloods, OwnPackets, packet_hash
from banshee_v.settings import load_settings
from banshee_v.site_link import SiteLink
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_app_role import RADIO, until
from test_roles import LORA
from test_site_link import link_port

# Another Python that has openhop_repeater, to run this where the tests' own does not.
REPEATER_PYTHON = os.environ.get("BANSHEE_REPEATER_PYTHON", "")
pytestmark = pytest.mark.skipif(
    not REPEATER_PYTHON and (importlib.util.find_spec("repeater") is None or os.name == "nt"),
    reason="needs openhop_repeater on Linux (the integration CI job installs it)",
)
TEMPLATE = Path(__file__).parents[2] / "deploy" / "repeater.example.yaml.template"
SETTINGS = """
[radio]
spreading_factor = 8
bandwidth_hz = 62500
coding_rate = 8
preamble_symbols = 16
frequency_hz = 869618000
tx_power_dbm = 10
[modem]
kind = "usb"
device = "unused"
[service]
health_file = "health.json"
health_interval_s = 5
[airtime]
total_fraction = 0.50
window_s = 3600
[health]
stale_after_s = 600
[[roles]]
name = "relay"
kind = "guest"
share = 0.40
port = {port}
key_file = "keys/relay.key"
host_key_file = "keys/relay-host.key"
token_file = "keys/relay.token"
command = ['{python}', "-m", "repeater.main", "--config", "{{{{config_file}}}}"]
config_template = "relay.yaml.template"
config_file = "state/relay.yaml"
send_rule = "repeater"
node_name = "Relay"
advert_interval_hours = 12
max_hops = 4
[[roles]]
name = "desk"
kind = "companion"
share = 0.10
port = {desk}
bind = "127.0.0.1"
key_file = "keys/desk.key"
state_file = "state/desk.json"
node_name = "Desk"
"""
FIRST_BYTES = {b"\x00", b"\xff", b"\x22"}  # In use, refused by MeshCore, or Carol's.


def make_key(path: Path) -> None:
    """A role's key whose first byte no other node here has: routes name nodes by it."""

    def unused(seed: bytes) -> bool:
        return bytes(LocalIdentity(seed).get_public_key())[:1] not in FIRST_BYTES

    seed = load_or_create_seed(path, unused)
    FIRST_BYTES.add(bytes(LocalIdentity(seed).get_public_key())[:1])


class AirRadio(FakeRadio):
    air: Air

    async def send(self, data: bytes) -> dict[str, object] | None:
        done = await super().send(data)
        self.air.spread(self, data)
        return done


class Air:
    """One cell: what any radio in it sends, all the others hear."""

    def __init__(self) -> None:
        self.radios: list[FakeRadio] = []
        self.sent: list[bytes] = []
        self.beyond: dict[FakeRadio, FakeRadio] = {}  # One radio here, and one it reaches there.

    def radio(self) -> AirRadio:
        radio = AirRadio(send_s=0.02)
        self.enter(radio)
        return radio

    def enter(self, radio: AirRadio) -> None:
        radio.air = self
        self.radios.append(radio)

    def spread(self, radio: FakeRadio, data: bytes) -> None:
        self.sent.append(data)
        for other in [*self.radios, *filter(None, [self.beyond.get(radio)])]:
            if other is not radio and other.rx_callback is not None:
                other.hear(data)

    def routes(self) -> list[tuple[int, str, list[bytes]]]:
        """Each packet sent since the last look: its type, how it is routed, and its route."""
        said, self.sent = self.sent, []
        found = []
        for raw in said:
            packet = Packet()
            packet.read_from(raw)
            way = "flood" if packet.is_route_flood() else "direct"
            found.append((int(packet.get_payload_type()), way, packet.get_path_hashes()))
        return found


class Person:
    """An ordinary MeshCore radio: openHop's companion on a radio of its own, no banshee-v."""

    def __init__(self, folder: Path, name: str, first: int, air: Air) -> None:
        self.role = CompanionRole(
            seed=bytes([first]) * 32,
            node_name=name,
            bind="127.0.0.1",
            port=0,
            state_file=folder / f"{name}.json",
            radio_config=RADIO,
        )
        budget = AirtimeBudget(total_fraction=0.5, window_s=3600, shares={"me": 0.5})
        self.radio = air.radio()
        self.switch = RadioSwitch(self.radio, budget, LORA)
        self.manager = RoleManager(self.switch, {"me": self.role}, stale_after_s=600)
        self.watch(self.role)

    def watch(self, role: CompanionRole) -> None:
        self.role = role
        self.read: list[str] = []
        self.confirmed: list[int] = []

    async def listen(self) -> None:
        await until(lambda: self.role.listening is not None)
        self.role._companion.on_message_event(lambda e: self.read.append(e.text))
        self.role._companion.on_send_confirmed(lambda crc, _ms: self.confirmed.append(crc))

    async def start(self) -> None:
        await self.switch.start()
        await self.manager.start_all()
        await self.listen()

    async def stop(self) -> None:
        await self.manager.stop_all()
        await self.switch.stop()

    @property
    def key(self) -> bytes:
        return self.role.public_key()

    async def moves(self, air: Air) -> None:
        """To the other cell, and sends an advert there."""
        self.radio.air.radios.remove(self.radio)
        air.enter(self.radio)
        await asyncio.sleep(1.1)  # An advert says when, to the second.
        await self.role._companion.advertise(False)

    async def meets(self, other: Person) -> None:
        """Has the other in its contacts, as from a scanned code."""
        from openhop_core.companion.models import Contact

        self.role._companion.add_update_contact(
            Contact(public_key=other.key, name="them", adv_type=1, out_path_len=-1)
        )

    async def says(self, other: Person, text: str) -> int:
        sent = await self.role._companion.send_text_message(
            other.key, text, attempt=0, wait_for_ack=False
        )
        assert sent.success
        return int(sent.expected_ack)


class Desk(Person):
    """A companion that banshee-v hosts."""

    def __init__(self, role: CompanionRole) -> None:
        self.watch(role)


class Site:
    """banshee-v with a repeater, built from settings as the service builds it."""

    def __init__(self, folder: Path, air: Air, monkeypatch: pytest.MonkeyPatch) -> None:
        folder.mkdir()
        (folder / "keys").mkdir()
        template = TEMPLATE.read_text("utf-8").replace(
            "/var/lib/banshee-v/{{name}}", (folder / "data").as_posix()
        )
        (folder / "relay.yaml.template").write_text(template, "utf-8")
        python = REPEATER_PYTHON or sys.executable
        text = SETTINGS.format(port=link_port(), desk=link_port(), python=python)
        (folder / "s.toml").write_text(text, "utf-8")
        settings = load_settings(folder / "s.toml")
        for name in ("relay", "relay-host", "desk"):
            make_key(folder / "keys" / f"{name}.key")
        room_passwords.save(folder / "keys" / "relay.passwords.json", "test-admin", "test-guest")
        # In one process here; each site has its own.
        own, heard = OwnPackets(), HeardFloods()
        monkeypatch.setattr(build, "OWN_PACKETS", own)
        monkeypatch.setattr(build, "HEARD_FLOODS", heard)
        self.link = SiteLink(folder, software="1.0")
        host = AppHost()
        host.link = self.link
        roles = build.build_roles(settings, host)
        self.desk = Desk(roles["desk"])  # type: ignore[arg-type]
        self.key: bytes = roles["relay"].router_key  # type: ignore[attr-defined]

        def on_heard(packet: bytes, rssi: int | None, snr: float | None) -> None:
            heard.heard(packet)
            self.link.heard(packet, rssi, snr)

        def on_sent(packet: bytes) -> None:
            own.note(packet)
            self.link.heard(packet)

        self.radio = air.radio()
        self.switch = RadioSwitch(
            self.radio,
            AirtimeBudget(total_fraction=0.5, window_s=3600, shares=settings.shares),
            settings.lora,
            on_sent=on_sent,
            on_heard=on_heard,
        )
        self.manager = RoleManager(self.switch, roles, stale_after_s=600)
        self.running: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await self.switch.start()
        await self.manager.start_all()
        self.link.attach(self.manager.chat_nodes, lambda _size: 0.0, self.manager.site_router)
        self.running = asyncio.create_task(self.link.run())
        await self.desk.listen()

    async def cut(self) -> None:
        """The internet goes away."""
        if self.running is not None:
            self.running.cancel()
            await asyncio.gather(self.running, return_exceptions=True)
            self.running = None

    async def stop(self) -> None:
        await self.cut()
        await self.manager.stop_all()
        await self.switch.stop()


class World:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.here, self.there = Air(), Air()
        self.bob = Person(tmp_path, "Bob", 0x21, self.here)
        self.alice = Person(tmp_path, "Alice", 0x32, self.there)
        FIRST_BYTES.update((self.bob.key[:1], self.alice.key[:1]))
        self.a = Site(tmp_path / "a", self.here, monkeypatch)
        self.b = Site(tmp_path / "b", self.there, monkeypatch)
        self.all = (self.a, self.b, self.bob, self.alice)

    async def link_up(self) -> None:
        self.b.link.join(await self.a.link.offer("127.0.0.1", link_port()))
        await wait(lambda: self.a.link.snapshot()["state"] == "up")

    async def join(self, *, meet: bool = True) -> None:
        await self.link_up()
        self.a.link.share(True)
        self.b.link.share(True)
        await wait(lambda: self.carries() == ["on", "on"])
        for person in (self.bob, self.alice):
            await person.role._companion.advertise(False)
        await wait(lambda: self.a.link._heard_there.nodes() and self.b.link._heard_there.nodes())
        if meet:
            await self.bob.meets(self.alice)
            await self.alice.meets(self.bob)
        self.here.routes(), self.there.routes()

    def overlap(self) -> None:
        """The two repeaters hear each other by radio too."""
        self.here.beyond[self.a.radio] = self.b.radio
        self.there.beyond[self.b.radio] = self.a.radio

    def carries(self) -> list[str]:
        return [site.link.snapshot()["carries"] for site in (self.a, self.b)]


async def wait(ready: Callable[[], Any], limit_s: float = 60.0) -> None:
    async with asyncio.timeout(limit_s):
        while not ready():
            await asyncio.sleep(0.02)


def run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: Callable[[World], Awaitable[None]]
) -> None:
    monkeypatch.setattr(site_link, "TICK_S", 0.2)

    async def main() -> None:
        world = World(tmp_path, monkeypatch)
        try:
            await asyncio.gather(*(one.start() for one in world.all))
            await body(world)
        finally:
            await asyncio.gather(*(one.stop() for one in world.all))

    asyncio.run(main())


async def exchange(world: World, frm: Person, to: Person, text: str) -> None:
    number = await frm.says(to, text)
    await wait(lambda: number in frm.confirmed, 30)
    assert to.read[-1] == text and to.read.count(text) == 1


def test_ac4_two_ordinary_radios_talk_across_and_then_go_direct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(world: World) -> None:
        await world.join()
        bob, alice, here, there = world.bob, world.alice, world.here, world.there
        a, b = world.a.key[:1], world.b.key[:1]
        await exchange(world, bob, alice, "first")
        await asyncio.sleep(3)  # Bob's radio tells Alice's the way back.
        first = here.routes(), there.routes()
        assert (2, "flood", []) in first[0] and (2, "flood", [a, b]) in first[1]
        await exchange(world, alice, bob, "and back")
        await exchange(world, bob, alice, "again")
        await asyncio.sleep(3)
        after = here.routes(), there.routes()
        assert {way for _, way, _ in (*after[0], *after[1])} == {"direct"}
        # Each names both repeaters; the near one hands it over unsent, the far one sends it on.
        assert [r for k, _, r in after[0] if k == 2] == [[], [a, b]]
        assert [r for k, _, r in after[1] if k == 2] == [[b, a], []]

    run(tmp_path, monkeypatch, body)


def test_ac4_an_ordinary_radio_talks_to_a_companion_the_other_site_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(world: World) -> None:
        await world.join()
        bob, desk = world.bob, world.b.desk
        await bob.meets(desk)
        await desk.meets(bob)
        await exchange(world, bob, desk, "first")
        await asyncio.sleep(3)
        world.here.routes(), world.there.routes()
        await exchange(world, desk, bob, "and back")
        await exchange(world, bob, desk, "again")
        said = (*world.here.routes(), *world.there.routes())
        assert {way for _, way, _ in said} == {"direct"}

    run(tmp_path, monkeypatch, body)


def test_ac10_a_quick_chat_loses_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(world: World) -> None:
        await world.join()
        for number in range(6):  # More in a minute than openhop_repeater's own limit lets by.
            await exchange(world, world.bob, world.alice, f"ask {number}")
            await exchange(world, world.alice, world.bob, f"answer {number}")

    run(tmp_path, monkeypatch, body)


def test_ac6_ac7_where_the_areas_overlap_each_packet_is_sent_on_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(world: World) -> None:
        await world.join()
        world.overlap()
        before = [len(site.radio.sent) for site in (world.a, world.b)]
        await exchange(world, world.bob, world.alice, "first")
        await asyncio.sleep(3)
        await exchange(world, world.alice, world.bob, "and back")
        await exchange(world, world.bob, world.alice, "again")
        await asyncio.sleep(3)
        for site, start in zip((world.a, world.b), before, strict=True):
            sent = [packet_hash(packet) for packet in site.radio.sent[start:]]
            assert sent and len(sent) == len(set(sent))
        assert world.alice.read == ["first", "again"] and world.bob.read == ["and back"]

    run(tmp_path, monkeypatch, body)


def test_ac11_with_the_link_down_each_area_carries_on_and_nothing_bursts_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(world: World) -> None:
        await world.join()
        bob, alice, desk = world.bob, world.alice, world.a.desk
        await bob.meets(desk)
        await desk.meets(bob)
        await exchange(world, bob, alice, "before")
        await asyncio.sleep(3)
        await world.b.cut()
        await wait(lambda: world.carries() == ["waiting", "waiting"])
        lost = [await bob.says(alice, f"lost {number}") for number in range(3)]
        await exchange(world, bob, desk, "still here")
        await exchange(world, desk, bob, "so am I")
        await asyncio.sleep(2)
        world.there.routes()
        world.b.running = asyncio.create_task(world.b.link.run())
        await wait(lambda: world.carries() == ["on", "on"])
        await asyncio.sleep(3)
        assert world.there.routes() == [] and alice.read == ["before"]
        assert not set(lost) & set(bob.confirmed)
        await exchange(world, bob, alice, "after")

    run(tmp_path, monkeypatch, body)


def test_ac8_someone_who_moves_is_followed_there_and_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(world: World) -> None:
        await world.join()
        bob, alice, here, there = world.bob, world.alice, world.here, world.there
        await exchange(world, bob, alice, "you are there")
        await asyncio.sleep(3)
        known = world.a.link.snapshot()["heard_there"]
        await alice.moves(here)
        await wait(lambda: world.a.link.snapshot()["heard_there"] == known - 1)
        bob.role._companion.reset_path(alice.key)  # As apps do when a route stops working.
        there.routes()
        await exchange(world, bob, alice, "you are here")
        await asyncio.sleep(3)
        await exchange(world, alice, bob, "so I am")
        assert there.routes() == []
        await alice.moves(there)
        await wait(lambda: world.a.link.snapshot()["heard_there"] == known)
        bob.role._companion.reset_path(alice.key)
        await exchange(world, bob, alice, "and back again")
        assert there.routes() != []

    run(tmp_path, monkeypatch, body)


def test_ac9_someone_announced_here_can_be_added_and_messaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def knows(person: Person) -> set[str]:
        return {contact.name for contact in person.role._companion.contacts.get_all()}

    async def body(world: World) -> None:
        await world.join(meet=False)
        bob, alice, link = world.bob, world.alice, world.a.link
        await asyncio.sleep(2)
        assert "Alice" not in knows(bob)
        link.announce(alice.key.hex(), True)
        await wait(lambda: "Alice" in knows(bob))
        await asyncio.sleep(3)
        assert [k for k, _, _ in world.here.routes()] == [4]  # Once, and only here.
        assert world.there.routes() == []
        assert alice.key not in link._heard_here.nodes()
        assert "Bob" not in knows(alice)
        await alice.meets(bob)
        await exchange(world, bob, alice, "found you")

    run(tmp_path, monkeypatch, body)


def test_ac4_unlinked_the_same_message_stays_in_its_cell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(world: World) -> None:
        await world.join()
        world.b.link.share(False)
        number = await world.bob.says(world.alice, "not joined")
        await asyncio.sleep(5)
        assert number not in world.bob.confirmed and world.alice.read == []
        assert world.there.routes() == []

    run(tmp_path, monkeypatch, body)
