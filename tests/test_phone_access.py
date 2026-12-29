"""AC14: phone access to a companion, off by default, for the addresses the admin allows."""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from typing import Any

import pytest

from banshee_v.companion_state import _MINE, PersistentFrameServer
from banshee_v.connections import App, Connections
from banshee_v.settings import load_settings
from test_settings_keys import GOOD, write
from test_web_console import ANY
from test_web_manage import run


def server(allow: tuple[str, ...]) -> PersistentFrameServer:
    """The connection check alone, without a companion behind it."""
    made = PersistentFrameServer.__new__(PersistentFrameServer)
    made._allow = frozenset(allow)
    made.port = 5000
    made.connections, made.current = Connections(), None
    return made


class Writer:
    def __init__(self, address: str) -> None:
        self.address = address
        self.closed = False

    def get_extra_info(self, key: str) -> Any:
        return (self.address, 40_000) if key == "peername" else None

    def close(self) -> None:
        self.closed = True


def test_only_loopback_and_allowed_addresses_may_connect() -> None:
    check = server(("192.168.1.50",))
    for address in ("127.0.0.1", "::1", "192.168.1.50", "::ffff:192.168.1.50"):
        assert check.allowed(address), address
    for other in ("192.168.1.51", "10.0.0.1", "8.8.8.8", "", None, "nonsense"):
        assert not check.allowed(other), other


def test_a_refused_client_never_pushes_the_phone_off(caplog: Any) -> None:
    check = server(("192.168.1.50",))
    phone = check.current = App("192.168.1.50")
    stranger = Writer("192.168.1.77")
    asyncio.run(check._handle_client(None, stranger))  # type: ignore[arg-type]
    assert stranger.closed
    assert check.current is phone
    assert "refused a client from 192.168.1.77" in caplog.text


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('bind = "0.0.0.0"\n', "allow must list the phones"),
        ('bind = "0.0.0.0"\nallow = ["8.8.8.8"]\n', "8.8.8.8 is not on the home network"),
        ('bind = "0.0.0.0"\nallow = ["phone"]\n', "allow must list IP addresses"),
    ],
)
def test_listening_beyond_the_host_needs_a_home_allow_list(
    tmp_path: Path, text: str, message: str
) -> None:
    bad = GOOD.replace('bind = "192.0.2.1"\nallow = ["192.168.1.50"]\n', text)
    with pytest.raises(ValueError, match=message):
        load_settings(write(tmp_path, bad))


def test_phone_access_is_switched_per_companion(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        on = {**form, "access": "on", "allow": "192.168.1.60, 192.168.1.61"}
        reply = await client.post("/roles/companion/phone", data=on)
        assert reply.status == 200
        first = load_settings(control.file.path).roles[0]
        assert (first.bind, first.allow) == (ANY, ("192.168.1.60", "192.168.1.61"))
        fresh = {**form, "version": control.version()}
        reply = await client.post("/roles/companion/phone", data={**fresh, "access": "on"})
        assert reply.status == 400 and "allow must list" in (await reply.json())["message"]
        reply = await client.post("/roles/companion/phone", data={**fresh, "access": "off"})
        assert reply.status == 200
        first = load_settings(control.file.path).roles[0]
        assert (first.bind, first.allow) == ("127.0.0.1", ())

    run(tmp_path, body)


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        (b"MeshCore", "MeshCore"),
        (b"MeshCore\x00junk", "MeshCore"),
        (b"  Kitchen\x07 Radio\n", "Kitchen Radio"),
        (b"\xff\xfeapp", "��app"),
        (b"x" * 80, "x" * 32),
        (b"", None),
        (b"\x00", None),
        (b"\x01\x02", None),
    ],
)
def test_an_apps_own_name_is_made_safe_to_show(raw: bytes, shown: str | None) -> None:
    from banshee_v.companion_state import app_name

    assert app_name(raw) == shown


def test_app_start_records_the_apps_name_and_a_short_frame_none() -> None:
    from openhop_core.companion.frame_server.server import CompanionFrameServer

    check = server(())
    seen: list[bytes] = []
    app = App("127.0.0.1")
    _MINE.set((app, None))

    async def base(self: Any, data: bytes) -> None:
        seen.append(data)

    original = CompanionFrameServer._cmd_app_start
    CompanionFrameServer._cmd_app_start = base
    try:
        asyncio.run(check._cmd_app_start(bytes([1]) + bytes(6) + b"MeshCore"))
        assert app.name == "MeshCore" and len(seen) == 1
        asyncio.run(check._cmd_app_start(b"\x01"))
        assert app.name is None and len(seen) == 2
    finally:
        CompanionFrameServer._cmd_app_start = original


@pytest.mark.parametrize(
    ("address", "name", "shown"),
    [
        (None, None, None),
        ("127.0.0.1", "test", "test"),
        ("::1", "MeshCore", "MeshCore"),
        ("192.168.1.50", "MeshCore", "MeshCore · 192.168.1.50"),
        ("192.168.1.50", None, "An app · 192.168.1.50"),
    ],
)
def test_the_screen_names_the_app_and_where_it_is(
    tmp_path: Path, address: str | None, name: str | None, shown: str | None
) -> None:
    from types import SimpleNamespace

    from banshee_v.roles import CompanionRole

    role = CompanionRole(
        seed=bytes(range(32)),
        node_name="n",
        bind="127.0.0.1",
        port=5000,
        state_file=tmp_path / "s.json",
        radio_config={},
    )
    role._server = SimpleNamespace(current=App(address, name) if address else None)
    assert role.client() == shown


# A companion's private key leaves only on this computer, or by the admin screen's password.
@pytest.mark.parametrize(
    ("address", "code", "length"),
    [("127.0.0.1", 14, 65), ("192.168.1.50", 15, 1), ("::ffff:192.168.1.50", 15, 1)],
)
def test_the_private_key_is_not_given_to_another_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, address: str, code: int, length: int
) -> None:
    from banshee_v.roles import CompanionRole
    from fake_radio import FakeRadio

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    whole = asyncio.StreamWriter.get_extra_info

    def seen_from(self: Any, key: str, default: Any = None) -> Any:
        return (address, 40_000) if key == "peername" else whole(self, key, default)

    async def body() -> bytes:
        role = CompanionRole(
            seed=bytes(range(1, 33)),
            node_name="n",
            bind="127.0.0.1",
            port=port,
            state_file=tmp_path / "s.json",
            radio_config={},
            allow=("192.168.1.50",),
        )
        running = asyncio.create_task(
            role.run(FakeRadio())  # type: ignore[arg-type]
        )
        try:
            while not role.listening and not running.done():
                await asyncio.sleep(0.01)
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"<\x01\x00\x17")
            head = await asyncio.wait_for(reader.readexactly(3), 5)
            reply = await reader.readexactly(int.from_bytes(head[1:], "little"))
            writer.close()
            return reply
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    monkeypatch.setattr(asyncio.StreamWriter, "get_extra_info", seen_from)
    reply = asyncio.run(body())
    assert (reply[0], len(reply)) == (code, length)
