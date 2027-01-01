"""Item 31: a first message goes along the route the link map knows, and floods if that fails."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.crypto import CryptoUtils
from openhop_core.protocol.identity import Identity, LocalIdentity
from openhop_core.protocol.packet import Packet

from banshee_v import known_paths, service
from banshee_v.app_role import AppRole
from banshee_v.classes import BULK
from banshee_v.known_paths import KnownPaths
from banshee_v.roles import CompanionRole
from banshee_v.route_map import KEEP_S, RouteMap
from banshee_v.send_rules import OWN_PACKETS
from banshee_v.settings import load_settings
from fake_radio import FakeRadio
from test_app_role import FRIEND, FRIEND_KEY, SEEDS, Host, ack, advert_of, key_of, until
from test_app_role import run as run_host
from test_repeater_rule import COMPANION, REPEATER, STRANGER, advert
from test_route_map import STRANGER_KEY, made
from test_service import ServiceRadio
from test_settings_keys import GOOD, write

WEAK, OK = -8.0, 7.5  # At SF8, under -5 dB is weak.
THEIRS = advert(STRANGER, "stranger")


def came(packet: bytes, *hops: str) -> bytes:
    """A flood as heard here, passed on by these repeaters in turn."""
    parsed = Packet()
    parsed.read_from(packet)
    parsed.header = (parsed.header & ~0x03) | 0x01
    size = len(hops[0]) // 2 if hops else 1
    parsed.set_path(bytes.fromhex("".join(hops)), (size - 1) << 6 | len(hops))
    return bytes(parsed.write_to())


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(known_paths, "wait_s", lambda *_: 0.15)


def run(
    tmp_path: Path, body: Callable[[Host], Awaitable[None]], radio: FakeRadio | None = None
) -> None:
    run_host(tmp_path, body, radio=radio, share=0.04, known=True)


def packets(h: Host) -> list[tuple[str, list[str]]]:
    """Each message sent: how it was routed, and by which repeaters."""
    sent = []
    for raw in h.radio.sent:
        packet = Packet()
        packet.read_from(raw)
        if int(packet.get_payload_type()) == 2:
            route = "flood" if packet.is_route_flood() else "direct"
            sent.append((route, [str(hop).lower() for hop in packet.get_path_hashes_hex()]))
    return sent


def read(raw: bytes, app: str = "bot") -> bytes:
    """What the friend's node finds in a message: time, flags, text."""
    packet = Packet()
    packet.read_from(raw)
    secret = Identity(key_of(app)).calc_shared_secret(FRIEND.get_private_key())
    return bytes(CryptoUtils.mac_then_decrypt(secret[:16], secret, bytes(packet.payload[2:])))


async def far(h: Host, *hops: str, snr: float = OK, at: int | None = None) -> None:
    h.radio.hear(came(advert_of(FRIEND, "Friend", at or int(time.time())), *hops), snr=snr)
    await until(lambda: h.apps["bot"].contacts())


async def send(h: Host, text: str = "hello", **more: Any) -> str:
    status, reply = await h.call("POST", "/v1/messages", {"to": "Friend", "text": text, **more})
    assert status == 200, reply
    return str(reply["id"])


def contact(h: Host) -> Any:
    return h.apps["bot"]._companion.contacts.get_by_key(FRIEND_KEY)


# AC2: which route.


def test_ac2_the_route_is_the_heard_one_reversed() -> None:
    _, routes = made()
    routes.heard(came(THEIRS, "a1b2", "c3d4"), -90, OK)
    assert routes.route_to(STRANGER_KEY, -5) == ("c3d4", "a1b2")
    assert routes.route_to("ab" * 32, -5) is None


def test_ac2_the_fewest_hops_then_the_latest_but_never_a_weak_one() -> None:
    clock, routes = made()
    routes.heard(THEIRS, -120, WEAK)
    assert routes.route_to(STRANGER_KEY, -5) is None
    routes.heard(came(THEIRS, "aa", "bb"), -90, OK)
    assert routes.route_to(STRANGER_KEY, -5) == ("bb", "aa")
    routes.heard(came(THEIRS, "cc"), -90, OK)
    clock.now += 1
    routes.heard(came(THEIRS, "dd"), -90, None)
    assert routes.route_to(STRANGER_KEY, -5) == ("dd",)


def test_ac2_not_through_our_own_node() -> None:
    ours = advert(COMPANION, "ours")
    _, routes = made(own_keys=lambda: [bytes(COMPANION.get_public_key())])
    routes.heard(came(ours, "ee"), -90, OK)
    mine = bytes(COMPANION.get_public_key()).hex()
    routes.heard(came(THEIRS, mine[:2], "ee"), -90, OK)
    assert routes.route_to(STRANGER_KEY, -5) is None
    routes.heard(came(THEIRS, "aa", "ff", "ee"), -90, OK)
    assert routes.route_to(STRANGER_KEY, -5) == ("ee", "ff", "aa")


def test_ac2_a_repeater_whose_advert_ours_passed_on_is_not_ours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made_maps: list[RouteMap] = []

    class Kept(RouteMap):
        def __init__(self, *args: Any, **more: Any) -> None:
            super().__init__(*args, **more)
            made_maps.append(self)

    monkeypatch.setattr(service, "RouteMap", Kept)
    text = GOOD.replace("[service]\n", '[service]\nroute_map = "r.json"\n')
    text = text.replace('bind = "192.0.2.1"\n', "")
    settings = load_settings(write(tmp_path, text))
    theirs = advert(REPEATER, "hill")
    hop = bytes(REPEATER.get_public_key()).hex()[:4]  # One byte can match our new random keys.

    async def main() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            service.run_service(settings, radio_factory=lambda _: ServiceRadio(), stop=stop)
        )
        await until(lambda: bool(made_maps))
        OWN_PACKETS.note(came(theirs, "aa"))  # As our repeater does, passing it on.
        made_maps[0].heard(came(theirs, "5b"), -90, OK)
        made_maps[0].heard(came(THEIRS, hop), -90, OK)
        assert made_maps[0].route_to(STRANGER_KEY, -5) == (hop,)
        stop.set()
        await task

    asyncio.run(main())


def test_ac2_an_old_route_is_not_used() -> None:
    clock, routes = made()
    routes.heard(THEIRS, -90, OK)
    clock.now += KEEP_S
    assert routes.route_to(STRANGER_KEY, -5) is None


# AC1, AC4: it goes direct, and a confirmation keeps the path.


@pytest.mark.parametrize("hops", [(), ("a1",), ("a1b2", "c3d4")])
def test_ac1_ac4_it_goes_direct_and_the_path_is_kept(tmp_path: Path, hops: tuple[str, ...]) -> None:
    async def body(h: Host) -> None:
        await far(h, *hops)
        number = await send(h)
        assert packets(h) == [("direct", list(reversed(hops)))]
        assert contact(h).out_path_len == -1  # Not proven yet.
        h.radio.hear(ack(number))
        await until(lambda: contact(h).out_path_len >= 0)
        assert bytes(contact(h).out_path) == bytes.fromhex("".join(reversed(hops)))
        await send(h, "again")
        await asyncio.sleep(0.3)
        assert packets(h) == [("direct", list(reversed(hops)))] * 2
        assert h.host.paths is not None and h.host.paths.failures(3600) == 0

    run(tmp_path, body)


def test_ac1_a_companion_does_it_too_and_its_app_is_told_to_wait_for_both(tmp_path: Path) -> None:
    from banshee_v.companion_state import PersistentCompanion

    async def body() -> None:
        radio, routes = FakeRadio(), RouteMap()
        companion = PersistentCompanion(
            radio,
            COMPANION,
            node_name="c",
            state_file=tmp_path / "c.json",
            radio_config={"spreading_factor": 8},
            paths=KnownPaths(routes),
        )
        await companion.start()
        heard = came(advert_of(FRIEND, "Friend", int(time.time())), "a1")
        routes.heard(heard, -90, OK)
        radio.hear(heard)
        await until(lambda: companion.contacts.get_by_key(FRIEND_KEY))
        result = await companion.send_text_message(FRIEND_KEY, "hi", wait_for_ack=False)
        assert result.success and not result.is_flood and result.timeout_ms > 10_000
        await until(lambda: len(radio.sent) == 2)
        await companion.stop()

    asyncio.run(body())


# AC3: the flood, when it is not confirmed.


def test_ac3_not_confirmed_it_floods_once_as_the_same_message(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await far(h, "a1")
        ws = await h.events("delivered")
        number = await send(h, "hello", **{"class": "bulk"})
        await until(lambda: len(packets(h)) == 2)
        await asyncio.sleep(0.3)
        assert [route for route, _ in packets(h)] == ["direct", "flood"]
        first, second = (read(raw) for raw in h.radio.sent)
        assert first[:5] == second[:5] and h.radio.sent[0][-20:] != h.radio.sent[1][-20:]
        assert first[5:].split(b"\0")[0] == second[5:].split(b"\0")[0] == b"hello"
        used = h.switch.budget.used_by_class("bot")
        assert {k for k, seconds in used.items() if seconds > 0} == {BULK}
        h.radio.hear(ack(number))
        assert (await ws.receive_json(timeout=5))["id"] == number
        assert contact(h).out_path_len == -1  # The flood was confirmed, not the path.

    run(tmp_path, body)


def test_ac3_a_held_message_is_given_its_time_in_the_queue_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    real = asyncio.sleep

    async def body(h: Host) -> None:
        await far(h, "a1")
        app: AppRole = h.apps["bot"]
        assert app._companion is not None
        monkeypatch.setattr(app._companion, "_queued_for_s", lambda: 60.0)

        async def sleep(seconds: float, *rest: Any) -> None:
            waits.append(seconds)
            await real(0 if seconds > 60 else seconds, *rest)

        monkeypatch.setattr(asyncio, "sleep", sleep)
        await send(h)
        await until(lambda: len(packets(h)) == 2)

    run(tmp_path, body)
    assert 60.15 in waits


def test_ac3_a_send_the_radio_refused_is_not_followed_by_a_flood(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await far(h, "a1")
        h.radio.fail_next = True
        await h.call("POST", "/v1/messages", {"to": "Friend", "text": "x"})
        await asyncio.sleep(0.4)
        assert packets(h) == []
        await send(h)
        assert packets(h) == [("direct", ["a1"])]

    run(tmp_path, body)


# AC5, AC6: after a failure, and two at once.


def test_ac5_after_a_failure_messages_flood_for_a_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        now = [1000.0]
        paths = h.host.paths
        assert paths is not None
        paths._clock = lambda: now[0]
        await far(h, "a1")
        await send(h)
        await until(lambda: len(packets(h)) == 2)
        await send(h, "two")
        assert packets(h)[2][0] == "flood"
        now[0] += known_paths.HOLD_S + 1
        await send(h, "three")
        assert packets(h)[3][0] == "direct"

    run(tmp_path, body)


def test_ac6_one_try_at_a_time(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await far(h, "a1")
        number = await send(h, "one")
        await send(h, "two")
        assert [route for route, _ in packets(h)] == ["direct", "flood"]
        h.radio.hear(ack(number))
        await asyncio.sleep(0.4)
        assert len(packets(h)) == 2

    run(tmp_path, body)


def test_ac6_the_apps_own_second_try_takes_the_place_of_ours(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await far(h, "a1")
        companion = h.apps["bot"]._companion
        assert companion is not None
        for attempt in (0, 1):
            await companion.send_text_message(
                FRIEND_KEY, "x", attempt=attempt, wait_for_ack=False, timestamp=1_900_000_000
            )
        await asyncio.sleep(0.4)
        assert [route for route, _ in packets(h)] == ["direct", "flood"]
        assert h.host.paths is not None and h.host.paths.failures(3600) == 1

    run(tmp_path, body)


# AC7: otherwise as before.


def test_ac7_no_route_a_failing_map_or_a_text_with_no_room_is_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await far(h, "a1", snr=WEAK)
        await send(h)
        h.routes.heard(came(advert_of(FRIEND, "Friend", int(time.time())), "b2"), -90, OK)
        await send(h, "x" * 159)  # Its second try would not fit.

        def broken(*_: Any) -> None:
            raise RuntimeError("map")

        monkeypatch.setattr(h.routes, "route_to", broken)
        await send(h)
        await asyncio.sleep(0.3)
        assert [route for route, _ in packets(h)] == ["flood"] * 3

    run(tmp_path, body)


def test_ac7_a_learnt_path_is_left_to_meshcore(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await far(h, "a1")
        await h.apps["bot"]._companion._on_contact_path_updated(FRIEND_KEY, 1, b"\xcc")
        await send(h)
        await asyncio.sleep(0.3)
        assert packets(h) == [("direct", ["cc"])]

    run(tmp_path, body)


def test_ac7_a_role_stopped_in_the_wait_sends_nothing_more(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await far(h, "a1")
        await send(h)
        await h.manager.stop("bot")
        await asyncio.sleep(0.4)
        assert len(packets(h)) == 1

    run(tmp_path, body)


def test_ac8_failures_are_counted_for_their_window() -> None:
    now = [0.0]
    paths = KnownPaths(RouteMap(), clock=lambda: now[0])
    paths.failed(b"a")
    now[0] = 3601.0
    paths.failed(b"b")
    assert paths.failures(3600) == 1 and paths.failures(7200) == 2


def test_the_service_gives_the_map_to_companions_and_apps(tmp_path: Path) -> None:
    from banshee_v.app_role import AppHost
    from banshee_v.build import build_roles
    from banshee_v.settings import load_settings
    from test_service import settings_for

    host = AppHost()
    host.paths = KnownPaths(RouteMap())
    settings = settings_for(tmp_path)
    settings = settings if not isinstance(settings, Path) else load_settings(settings)
    made_ = [r for r in build_roles(settings, host).values() if isinstance(r, CompanionRole)]
    assert made_ and all(role._paths is host.paths for role in made_)


class Repeater(FakeRadio):
    """With a repeater in range that passes on a direct packet when it is the next hop."""

    def __init__(self, hop: str) -> None:
        super().__init__()
        self.hop = bytes.fromhex(hop)

    async def send(self, data: bytes) -> dict[str, object] | None:
        packet = Packet()
        with contextlib.suppress(ValueError):  # The host's other role sends no real packets.
            packet.read_from(data)
        if packet.is_route_direct() and bytes(packet.path) == self.hop:
            packet.set_path(b"")
            asyncio.get_running_loop().call_later(0.01, self.hear, bytes(packet.write_to()))
        return await super().send(data)


@pytest.mark.parametrize(("works", "routes"), [(True, ["direct"]), (False, ["direct", "flood"])])
def test_ac1_ac3_openhops_own_node_confirms_either(
    tmp_path: Path, works: bool, routes: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other end is openHop as it comes: it reads and confirms both kinds."""
    monkeypatch.setattr(known_paths, "wait_s", lambda *_: 1.0)  # It takes a moment to confirm.

    async def body(h: Host) -> None:
        two = LocalIdentity(SEEDS["two"])
        me = LocalIdentity(SEEDS["bot"])
        h.radio.hear(came(advert_of(two, "Two", int(time.time())), "a1"))
        h.radio.hear(advert_of(me, "Bot", int(time.time())))
        await until(lambda: h.apps["bot"].contacts() and h.apps["two"].contacts())
        mine, theirs = await h.events("delivered"), await h.events("messages", app="two")
        status, reply = await h.call("POST", "/v1/messages", {"to": "Two", "text": "hello"})
        assert status == 200
        assert (await theirs.receive_json(timeout=5))["text"] == "hello"
        assert (await mine.receive_json(timeout=5))["id"] == reply["id"]
        await asyncio.sleep(1.2)
        assert [route for route, _ in packets(h)] == routes
        assert h.host.paths is not None and h.host.paths.failures(3600) == (not works)

    run(tmp_path, body, Repeater("a1" if works else "b2"))
