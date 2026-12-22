"""Admin console: settings table, role control (AC9), pushed figures (AC8), no secrets (AC6)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import ssl
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from banshee_v.roles import AdvertRefusedError
from banshee_v.service import run_service
from banshee_v.settings import load_settings
from banshee_v.switch import TxResult
from banshee_v.web.app import build_app
from banshee_v.web.auth import AdminStore, Lockout, Sessions
from banshee_v.web.console import Console
from test_service import ServiceRadio, start_and_stop
from test_settings_keys import GOOD

PASSWORD = "correct horse battery"
ANY = "0.0.0.0"  # noqa: S104
ADMIN = '\n[admin]\nlisten = "0.0.0.0"\nport = 8080\nadmin_file = "state/admin.json"\n'


def settings_file(tmp_path: Path, extra: str = ADMIN) -> Path:
    path = tmp_path / "banshee-v.toml"
    path.write_text(GOOD + extra, encoding="utf-8")
    return path


class FakeManager:
    def __init__(self) -> None:
        self.states = {"companion": "running", "second": "running"}
        self.calls: list[tuple[str, str]] = []
        self.advert_sent: dict[str, float] = {}
        self.refuse: str | None = None
        self.checked: list[bytes] = []

    def adverts(self, name: str) -> bool:
        return name == "companion"

    async def advert(self, name: str, flood: bool) -> None:
        if self.refuse:
            raise AdvertRefusedError(self.refuse)
        self.calls.append(("advert flood" if flood else "advert zero-hop", name))
        self.advert_sent[name] = 0.0

    async def send_check(self, packet: bytes) -> TxResult | None:
        self.checked.append(packet)
        return TxResult("sent")

    async def start(self, name: str) -> None:
        self._act("start", name, "running")

    async def stop(self, name: str) -> None:
        self._act("stop", name, "stopped")

    async def restart(self, name: str) -> None:
        self._act("restart", name, "running")

    def _act(self, what: str, name: str, state: str) -> None:
        if name not in self.states:
            raise KeyError(name)
        self.calls.append((what, name))
        self.states[name] = state

    def health(self) -> dict[str, dict[str, Any]]:
        return {
            name: {
                "state": s,
                "packets_in": 3,
                "packets_out": 1,
                "idle_s": 2.0,
                "airtime_s": 0.5,
                "stale": False,
            }
            for name, s in self.states.items()
        }


def test_admin_table_is_optional_and_checked(tmp_path: Path) -> None:
    assert load_settings(settings_file(tmp_path, "")).admin is None
    admin = load_settings(settings_file(tmp_path)).admin
    assert admin is not None
    assert (admin.listen, admin.port) == ("0.0.0.0", 8080)  # noqa: S104
    assert admin.admin_file == tmp_path / "state" / "admin.json"


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (ADMIN.replace('"0.0.0.0"', '"home"'), "admin.listen"),
        (ADMIN.replace("8080", "80"), "admin.port"),
        (ADMIN.replace("8080", "70000"), "admin.port"),
        (ADMIN.replace("8080", "5000"), "port"),
        (ADMIN + "extra = 1\n", "admin"),
    ],
)
def test_bad_admin_tables_are_refused(tmp_path: Path, extra: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_settings(settings_file(tmp_path, extra))


def run(tmp_path: Path, body: Any, manager: FakeManager | None = None, **more: Any) -> FakeManager:
    manager = manager or FakeManager()

    async def main() -> None:
        settings = load_settings(settings_file(tmp_path))
        console = Console(manager, settings, airtime_used_s=lambda: 12.5, **more)
        store = AdminStore(tmp_path / "admin.json")
        store.complete_setup(PASSWORD)
        app = build_app(store, Sessions(), Lockout(), console)
        async with TestClient(TestServer(app)) as client:
            page = await client.get("/sign-in")
            csrf = re.search(r'name="csrf" value="([^"]+)"', await page.text())
            assert csrf
            form = {"csrf": csrf.group(1), "password": PASSWORD}
            assert (await client.post("/sign-in", data=form)).status == 200
            home = await (await client.get("/")).text()
            token = re.search(r'name="csrf" value="([^"]+)"', home)
            assert token
            await body(client, token.group(1), home)

    asyncio.run(main())
    return manager


def test_the_console_lists_each_role(tmp_path: Path) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        for name in ("companion", "second", "node2"):
            assert name in home
        assert "/static/console.js" in home

    run(tmp_path, body)


def test_start_stop_restart_act_on_one_role(tmp_path: Path) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        for action in ("stop", "start", "restart"):
            response = await client.post(f"/roles/second/{action}", data={"csrf": csrf})
            assert response.status == 200
        assert (await client.post("/roles/nobody/stop", data={"csrf": csrf})).status == 404
        assert (await client.post("/roles/second/explode", data={"csrf": csrf})).status == 404
        assert (await client.post("/roles/second/stop", data={})).status == 403

    manager = run(tmp_path, body)
    assert manager.calls == [("stop", "second"), ("start", "second"), ("restart", "second")]


def test_figures_are_pushed_and_carry_no_secrets(tmp_path: Path) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        response = await client.get("/events")
        assert response.headers["Content-Type"].startswith("text/event-stream")
        line = b""
        while not line.startswith(b"data: "):
            line = await asyncio.wait_for(response.content.readline(), 5)
        snapshot = json.loads(line[6:])
        assert snapshot["airtime_used_s"] == 12.5
        assert snapshot["airtime_window_s"] == 3600  # The airtime tile shows % of this.
        assert [r["name"] for r in snapshot["roles"]] == ["companion", "second"]
        assert snapshot["roles"][1]["state"] == "running"
        # The tile bar's allowance is the role's share of the window, not of the total limit.
        for role in snapshot["roles"]:
            assert role["airtime_share_s"] == round(role["share"] * 3600, 2)
        text = json.dumps(snapshot)
        for secret in ("key_file", "token", "password", "keys/"):
            assert secret not in text
        response.close()

    run(tmp_path, body)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_the_service_serves_the_screen_and_logs_first_run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    port, secure = free_port(), free_port()
    extra = ADMIN.replace(ANY, "127.0.0.1").replace("8080", str(port))
    extra += f"https_port = {secure}\n"
    settings = load_settings(settings_file(tmp_path, extra.replace('bind = "192.0.2.1"\n', "")))
    seen: list[int] = []
    insecure = ssl.create_default_context()  # The screen's own certificate (AC8).
    insecure.check_hostname, insecure.verify_mode = False, ssl.CERT_NONE

    async def body() -> None:
        stop = asyncio.Event()
        notes: list[str] = []
        task = asyncio.create_task(
            run_service(
                settings, radio_factory=lambda _: ServiceRadio(), stop=stop, notify=notes.append
            )
        )
        for _ in range(300):
            await asyncio.sleep(0.01)
            if "READY=1" in notes or task.done():
                break
        async with aiohttp.ClientSession() as session:
            response = await session.get(f"http://127.0.0.1:{port}/", allow_redirects=False)
            seen.append(response.status)
            assert response.headers["Location"] == f"https://127.0.0.1:{secure}/"
            response = await session.get(
                f"https://127.0.0.1:{secure}/", ssl=insecure, allow_redirects=False
            )
            seen.append(response.status)
        stop.set()
        await task

    with caplog.at_level(logging.WARNING):
        asyncio.run(body())
    assert seen == [308, 303]
    assert "first run" in caplog.text and "setup code" in caplog.text


def test_a_busy_port_leaves_the_radio_running(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        extra = ADMIN.replace(ANY, "127.0.0.1").replace("8080", str(port))
        settings = load_settings(settings_file(tmp_path, extra))
        with caplog.at_level(logging.ERROR):
            start_and_stop(settings, ServiceRadio())
    assert "admin screen did not start" in caplog.text


def test_send_advert_zero_hop_or_flood_and_show_the_time(tmp_path: Path) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        assert home.count("Send advert") == 1  # Only the role that adverts has it.
        for route in ("zero-hop", "flood"):
            reply = await client.post(
                "/roles/companion/advert", data={"csrf": csrf, "route": route}
            )
            assert reply.status == 200
        assert (await client.post("/roles/companion/advert", data={"csrf": csrf})).status == 404
        bad = {"csrf": csrf, "route": "everywhere"}
        assert (await client.post("/roles/companion/advert", data=bad)).status == 404
        assert (await client.post("/roles/companion/advert", data={"route": "flood"})).status == 403
        events = await client.get("/events")
        line = await events.content.readline()
        assert b'"advert_at": "00:00:00 UTC"' in line
        events.close()

    manager = run(tmp_path, body)
    assert manager.calls == [("advert zero-hop", "companion"), ("advert flood", "companion")]


def test_each_node_shows_its_tcp_port_for_the_app(tmp_path: Path) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        assert "<dt>TCP port</dt>" in home  # The MeshCore app asks for a TCP port.
        assert "<dt>Port</dt>" not in home

    run(tmp_path, body)


def test_a_refused_advert_says_why(tmp_path: Path) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        reply = await client.post("/roles/companion/advert", data={"csrf": csrf, "route": "flood"})
        assert reply.status == 409
        assert (await reply.json())["message"].endswith("share is used up")

    manager = FakeManager()
    manager.refuse = "advert not sent: its airtime share is used up"
    run(tmp_path, body, manager)
    assert manager.calls == []


def test_a_repeater_tile_has_its_own_icon_not_the_room_servers() -> None:
    from banshee_v.web.console_page import ICONS, _role_tile

    role = {
        "name": "r",
        "node_name": "R",
        "state": "running",
        "kind": "guest",
        "send_rule": "repeater",
    }
    assert ICONS["repeater"] in _role_tile(role, "csrf")
    room = {**role, "send_rule": "room_server"}
    assert ICONS["room"] in _role_tile(room, "csrf")
    assert ICONS["repeater"] not in _role_tile(room, "csrf")


ALL = "0.0.0.0"  # noqa: S104 - a companion's bind as settings give it, not a socket here.
SHOWN = "IP address <b>192.168.40.157</b>, TCP port <b>5001</b>"


@pytest.mark.parametrize(
    ("bind", "host", "shown"),
    [
        (ALL, "192.168.40.157", SHOWN),
        ("192.168.40.157", None, SHOWN),
        (ALL, None, "This computer's IP address, TCP port <b>5001</b>"),
        ("127.0.0.1", "192.168.40.157", "Turn on phone access below first"),
    ],
)
def test_a_companion_says_where_the_app_connects(bind: str, host: str | None, shown: str) -> None:
    from banshee_v.web.console_page import _app_address

    role = {"kind": "companion", "port": 5001, "bind": bind, "phone_access": bind != "127.0.0.1"}
    line = _app_address(role, host)
    assert "Connect the MeshCore app to" in line and shown in line
    assert _app_address({**role, "kind": "guest"}, host) == ""  # Guests' ports are inside only.
