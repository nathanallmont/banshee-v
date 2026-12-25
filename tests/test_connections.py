"""Item 14: a companion's refused addresses with Allow, and two apps pushing each other off."""

from __future__ import annotations

import asyncio
import logging
from itertools import pairwise
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from banshee_v import isolation
from banshee_v.companion_state import PersistentFrameServer
from banshee_v.connections import DAY_S, SWAP_S, App, Connections
from banshee_v.control import Control
from banshee_v.roles import CompanionRole
from banshee_v.settings import load_settings
from banshee_v.web.console import Console
from test_control import started
from test_settings_keys import GOOD
from test_web_manage import post, run

PHONE = "192.168.1.60"
PC = "127.0.0.1"
# The first companion with phone access on.
OPEN = GOOD.replace("port = 5000\n", 'port = 5000\nbind = "0.0.0.0"\nallow = ["192.168.1.50"]\n')


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def made() -> tuple[Connections, Clock]:
    clock = Clock()
    return Connections(clock=clock, wall=clock), clock


def addresses(held: Connections) -> list[str]:
    return [row["address"] for row in held.refused()]


# AC1, AC4, AC7: the refused list.


def test_refused_addresses_are_newest_first_with_their_tries() -> None:
    held, clock = made()
    for address in (PHONE, "192.168.1.61", PHONE):
        clock.now += 1
        held.refuse(address)
    rows = held.refused()
    assert [(r["address"], r["tries"], r["last"]) for r in rows] == [
        (PHONE, 2, 1003.0),
        ("192.168.1.61", 1, 1002.0),
    ]
    assert all(r["home"] for r in rows)


def test_an_address_off_the_home_network_is_marked_so() -> None:
    held, _ = made()
    held.refuse("8.8.8.8")
    assert held.refused()[0]["home"] is False


def test_five_rows_at_most_and_the_oldest_try_goes_first() -> None:
    held, clock = made()
    for last in (1, 2, 3, 4, 5, 1, 6):
        clock.now += 1
        held.refuse(f"192.168.1.{last}")
    assert addresses(held) == [f"192.168.1.{n}" for n in (6, 1, 5, 4, 3)]


def test_a_row_goes_after_a_day() -> None:
    held, clock = made()
    held.refuse(PHONE)
    clock.now += DAY_S - 1
    assert addresses(held) == [PHONE]
    clock.now += 2
    assert held.refused() == []
    held.refuse(PHONE)
    assert held.refused()[0]["tries"] == 1


def test_the_log_has_one_line_per_address_every_ten_minutes(caplog: Any) -> None:
    held, clock = made()
    for _ in range(300):
        clock.now += 1
        held.refuse(PHONE, port=5000)
    assert len(caplog.records) == 1
    clock.now += 600
    held.refuse(PHONE, port=5000)
    assert len(caplog.records) == 2 and "300 more tries" in caplog.records[1].getMessage()


def test_many_addresses_do_not_fill_the_log(caplog: Any) -> None:
    held, _ = made()
    for n in range(250):
        held.refuse(f"10.0.0.{n}", port=5000)
    assert len(caplog.records) <= 10


# AC5, AC6: two apps, or one reconnecting.


def swap(held: Connections, clock: Clock, *apps: App, gap: float = 30) -> None:
    for old, new in pairwise(apps):
        clock.now += gap
        held.replaced(old, new)


def test_two_apps_pushing_each_other_off_are_named() -> None:
    held, clock = made()
    pc, phone = App(PC, "hc-radio"), App(PHONE, "MeshCore")
    swap(held, clock, pc, phone, pc)
    assert held.swapping() is None
    swap(held, clock, pc, phone)
    assert held.swapping() == ["MeshCore · 192.168.1.60", "hc-radio"]
    clock.now += SWAP_S - 1
    assert held.swapping() is not None
    clock.now += 2
    assert held.swapping() is None
    swap(held, clock, phone, pc)  # One more, much later, is not a fight again.
    assert held.swapping() is None


def test_slow_changes_are_not_a_fight() -> None:
    held, clock = made()
    pc, phone = App(PC, "hc-radio"), App(PHONE, "MeshCore")
    swap(held, clock, pc, phone, pc, phone, pc, gap=SWAP_S / 2 + 1)
    assert held.swapping() is None


def test_one_app_reconnecting_is_never_two() -> None:
    held, clock = made()
    swap(held, clock, *[App(PHONE, "MeshCore") for _ in range(9)])
    assert held.swapping() is None


@pytest.mark.parametrize(
    ("one", "two", "told"),
    [("a", "b", ["a", "b"]), ("a", "a", None), (None, None, None), ("a", None, None)],
)
def test_two_apps_on_this_computer_are_told_apart_by_name(
    one: str | None, two: str | None, told: list[str] | None
) -> None:
    held, clock = made()
    a, b = App(PC, one), App(PC, two)
    swap(held, clock, a, b, a, b, a, b)
    assert held.swapping() == told


# The real connection check.


def companion(tmp_path: Path, allow: tuple[str, ...] = (), port: int = 5000) -> CompanionRole:
    return CompanionRole(
        seed=bytes(range(32)),
        node_name="n",
        bind=PC,
        port=port,
        state_file=tmp_path / "s.json",
        radio_config={},
        allow=allow,
    )


class Writer:
    def __init__(self, address: str) -> None:
        self.address, self.closed = address, False

    def get_extra_info(self, key: str) -> Any:
        return (self.address, 40_000) if key == "peername" else None

    def close(self) -> None:
        self.closed = True


def frame_server(role: CompanionRole) -> PersistentFrameServer:
    bridge = MagicMock()
    bridge.contacts.max_contacts = 100
    return PersistentFrameServer(
        bridge,
        "f5",
        port=0,
        bind_address=PC,
        allow=role._allow,
        connections=role.connections,
    )


def test_a_refused_try_is_listed_and_a_guest_is_not(tmp_path: Path, monkeypatch: Any) -> None:
    role = companion(tmp_path)
    server = frame_server(role)
    mapped = Writer(f"::ffff:{PHONE}")
    asyncio.run(server._handle_client(None, mapped))  # type: ignore[arg-type]
    assert mapped.closed and addresses(role.connections) == [PHONE]
    monkeypatch.setattr(isolation, "from_guest", lambda *_: True)
    guest = Writer(PC)
    asyncio.run(server._handle_client(None, guest))  # type: ignore[arg-type]
    assert guest.closed and addresses(role.connections) == [PHONE]


def frame(payload: bytes) -> bytes:
    return b"<" + len(payload).to_bytes(2, "little") + payload


async def until(check: Any) -> None:
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("did not happen")


def test_real_connections_reconnects_and_fights(tmp_path: Path) -> None:
    async def main() -> None:
        _, manager, _, _ = await started(tmp_path, OPEN)
        role = companion(tmp_path, port=0)
        await manager.replace("companion", role, start=True)
        await until(lambda: role._server is not None)
        server = role._server
        port = server._server.sockets[0].getsockname()[1]
        opened = []

        async def connect(name: str) -> None:
            before = server.current
            _, writer = await asyncio.open_connection(PC, port)
            opened.append(writer)
            writer.write(frame(bytes([1]) + bytes(7) + name.encode()))
            await writer.drain()
            await until(lambda: server.current is not before and role.client() == name)

        await connect("MeshCore")
        for _ in range(4):  # AC6: the same app, before its old connection has closed.
            await connect("MeshCore")
            await asyncio.sleep(0.05)
            assert role.client() == "MeshCore"
        assert role.connections.swapping() is None
        for name in ("hc-radio", "MeshCore", "hc-radio"):
            await connect(name)
        assert role.connections.swapping() == ["MeshCore", "hc-radio"]
        opened[-1].close()
        await until(lambda: role.client() is None)
        for writer in opened:
            writer.close()
        await asyncio.wait_for(manager.stop_all(), 5)

    asyncio.run(main())


# AC2, AC3, AC8: Allow.


async def with_companion(tmp_path: Path) -> tuple[Control, Any, CompanionRole]:
    control, manager, _, _ = await started(tmp_path, OPEN)
    spec = control.settings.roles[0]
    role = companion(tmp_path, spec.allow)
    role._server = frame_server(role)
    manager._roles["companion"] = role
    return control, manager, role


def test_allow_saves_lets_in_and_restarts_nothing(tmp_path: Path, caplog: Any) -> None:
    async def main() -> None:
        caplog.set_level(logging.INFO)
        control, manager, role = await with_companion(tmp_path)
        task = manager._tasks["companion"]
        role.connections.refuse(PHONE)
        assert not role._server.allowed(PHONE)
        assert "Allowed" in await control.allow_address("companion", PHONE)
        assert manager._roles["companion"] is role and manager._tasks["companion"] is task
        assert role._server.allowed(PHONE) and PHONE in role._allow
        assert role.connections.refused() == []
        saved = load_settings(control.file.path).roles[0].allow
        assert saved == ("192.168.1.50", PHONE) == control.settings.roles[0].allow
        assert "admin allowed 192.168.1.60" in caplog.text
        await control.allow_address("companion", PHONE)  # Pressed twice.
        assert load_settings(control.file.path).roles[0].allow == saved
        await manager.stop_all()

    asyncio.run(main())


def test_allow_takes_only_a_refused_home_address(tmp_path: Path) -> None:
    async def main() -> None:
        control, manager, role = await with_companion(tmp_path)
        before = control.file.path.read_bytes()
        role.connections.refuse("8.8.8.8")
        for address in (PHONE, "8.8.8.8", "", "nonsense"):
            with pytest.raises(ValueError):
                await control.allow_address("companion", address)
        for name in ("nobody", "second"):
            with pytest.raises((KeyError, ValueError)):
                await control.allow_address(name, PHONE)
        assert control.file.path.read_bytes() == before
        assert not role._server.allowed(PHONE)
        await manager.stop_all()

    asyncio.run(main())


def test_a_failed_save_lets_nobody_in(tmp_path: Path, monkeypatch: Any) -> None:
    async def main() -> None:
        control, manager, role = await with_companion(tmp_path)
        role.connections.refuse(PHONE)

        def full(*_: Any) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("banshee_v.settings_file.write_atomic", full)
        with pytest.raises(OSError):
            await control.allow_address("companion", PHONE)
        assert not role._server.allowed(PHONE) and addresses(role.connections) == [PHONE]
        assert PHONE not in control.settings.roles[0].allow
        await manager.stop_all()

    asyncio.run(main())


def test_a_hand_edit_made_meanwhile_is_applied_too(tmp_path: Path) -> None:
    async def main() -> None:
        control, manager, role = await with_companion(tmp_path)
        second = manager._roles["second"]
        role.connections.refuse(PHONE)
        path = control.file.path
        path.write_text(
            path.read_text(encoding="utf-8").replace('node_name = "node2"', 'node_name = "Hand"'),
            encoding="utf-8",
        )
        if load_settings(path) == control.settings:
            pytest.fail("the hand edit changed nothing")
        await control.allow_address("companion", PHONE)
        assert manager._roles["second"] is not second
        await manager.stop_all()

    asyncio.run(main())


def test_allow_over_http_needs_the_token(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        role = companion(tmp_path, control.settings.roles[0].allow)
        control._manager._roles["companion"] = role
        role.connections.refuse(PHONE)
        path, ask = "/roles/companion/allow", {"address": PHONE}
        assert (await client.post(path, data=ask)).status == 403
        assert PHONE not in role._allow
        status, reply = await post(client, path, {**ask, "csrf": form["csrf"]})
        assert (status, reply["reload"]) == (200, True)
        assert PHONE in role._allow
        status, reply = await post(client, path, {"address": "192.168.1.9", "csrf": form["csrf"]})
        assert status == 400 and "try again from the phone" in reply["message"]
        assert (await client.post("/roles/nobody/allow", data={**ask, **form})).status == 404
        client.session.cookie_jar.clear()
        assert (await client.post(path, data={**ask, **form}, allow_redirects=False)).status != 200

    run(tmp_path, body, OPEN)


def test_the_snapshot_carries_both(tmp_path: Path) -> None:
    async def main() -> None:
        control, manager, role = await with_companion(tmp_path)
        console = Console(manager, control.settings, airtime_used_s=lambda: 0.0, control=control)
        role.connections.refuse(PHONE)
        for _ in range(3):
            role.connections.replaced(App(PC, "<b>x</b>"), App(PHONE, "MeshCore"))
        first, second = console.snapshot()["roles"][:2]
        row = first["connections"]["refused"][0]
        assert (row["address"], row["tries"], row["home"]) == (PHONE, 1, True)
        assert row["last"].endswith("UTC")
        assert first["connections"]["swapping"] == ["<b>x</b>", "MeshCore · 192.168.1.60"]
        assert second["connections"] is None
        await manager.stop_all()

    asyncio.run(main())
