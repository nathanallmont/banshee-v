"""AC14: phone access to a companion, off by default, for the addresses the admin allows."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from banshee_v.companion_state import PersistentFrameServer
from banshee_v.settings import load_settings
from test_settings_keys import GOOD, write
from test_web_console import ANY
from test_web_manage import run


def server(allow: tuple[str, ...]) -> PersistentFrameServer:
    """The connection check alone, without a companion behind it."""
    made = PersistentFrameServer.__new__(PersistentFrameServer)
    made._allow = frozenset(allow)
    made.port = 5000
    made.client = None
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
    check.client = "192.168.1.50"
    stranger = Writer("192.168.1.77")
    asyncio.run(check._handle_client(None, stranger))  # type: ignore[arg-type]
    assert stranger.closed
    assert check.client == "192.168.1.50"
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
