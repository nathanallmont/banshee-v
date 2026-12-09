"""Free local ports for new roles: suggested on the form, checked on this host before saving."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest

from banshee_v import ports
from banshee_v.settings import load_settings
from banshee_v.web import pages
from test_settings_keys import GOOD, write
from test_web_manage import post, run


def _busy() -> tuple[socket.socket, int]:
    sock = socket.socket()
    sock.bind(("0.0.0.0", 0))  # noqa: S104 - a test socket, closed at once.
    sock.listen()
    return sock, sock.getsockname()[1]


def test_suggestions_skip_role_ports_and_ports_in_use(tmp_path: Path) -> None:
    settings = load_settings(write(tmp_path, GOOD))
    taken = {r.port for r in settings.roles}
    sock, busy = _busy()
    with sock:
        found = ports.suggest(settings, first=busy - 2, last=busy + 10)
    assert len(found) == ports.SUGGESTED
    assert busy not in found and not taken & set(found)
    assert found == sorted(found)


def test_no_suggestions_when_the_range_is_full(tmp_path: Path) -> None:
    settings = load_settings(write(tmp_path, GOOD))
    sock, busy = _busy()
    with sock:
        assert ports.suggest(settings, first=busy, last=busy) == []


def test_a_port_in_use_is_refused_with_free_ones_named(tmp_path: Path) -> None:
    settings = load_settings(write(tmp_path, GOOD))
    sock, busy = _busy()
    with sock, pytest.raises(ValueError, match=f"port {busy} is in use on this computer"):
        ports.check(settings, busy)
    with pytest.raises(ValueError, match="in use by role"):
        ports.check(settings, settings.roles[0].port)
    ports.check(settings, ports.suggest(settings)[0])


def test_the_form_labels_the_port_and_offers_free_ones(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        home = await (await client.get("/")).text()
        assert "Local TCP port" in home and "used inside it only" in home
        offered = [int(p) for p in __import__("re").findall(r'data-port="(\d+)"', home)]
        assert offered and len(offered) <= 2 * ports.SUGGESTED  # Add role and import.
        assert f'id="f-add-port" name="port" type="number" value="{offered[0]}"' in home

    run(tmp_path, body)


def test_adding_a_role_on_a_port_in_use_is_refused(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        sock, busy = _busy()
        with sock:
            add = {"kind": "companion", "name": "third", "node_name": "T", "port": str(busy)}
            status, reply = await post(client, "/roles/add", {**form, **add, "share": "1"})
        assert status == 400 and "in use on this computer" in reply["message"]
        assert [r.name for r in load_settings(control.file.path).roles] == ["companion", "second"]

    run(tmp_path, body)


def test_scripts_and_styles_carry_their_version_so_an_update_is_loaded() -> None:
    page = pages.layout("x", "", script="console.js")
    assert "/static/console.js?v=" in page and "/static/app.css?v=" in page
    assert pages.asset("console.js") == pages.asset("console.js")
