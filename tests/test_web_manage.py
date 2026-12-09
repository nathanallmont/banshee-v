"""AC15 over HTTP: edits are checked, saved and applied; refusals say why and change nothing."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

from banshee_v.settings import load_settings
from banshee_v.web.app import build_app
from banshee_v.web.auth import AdminStore, Lockout, Sessions
from banshee_v.web.console import Console
from test_control import started
from test_settings_keys import GOOD, write
from test_web_console import PASSWORD

REGION = 'tx_power_dbm = 10\nregion = "eu-uk-868"'


def run(tmp_path: Path, body: Any) -> None:
    async def main() -> None:
        control, manager, budget, _ = await started(tmp_path)
        console = Console(manager, control.settings, airtime_used_s=budget.used_s, control=control)
        store = AdminStore(tmp_path / "admin.json")
        code = store.setup_code()
        assert code is not None
        store.complete_setup(code, PASSWORD)
        app = build_app(store, Sessions(), Lockout(), console)
        async with TestClient(TestServer(app)) as client:
            page = await client.get("/sign-in")
            csrf = re.search(r'name="csrf" value="([^"]+)"', await page.text())
            assert csrf
            await client.post("/sign-in", data={"csrf": csrf.group(1), "password": PASSWORD})
            home = await (await client.get("/")).text()
            token = re.search(r'name="csrf" value="([^"]+)"', home)
            version = re.search(r'name="version" value="([^"]+)"', home)
            assert token and version
            await body(client, {"csrf": token.group(1), "version": version.group(1)}, control)
        await manager.stop_all()

    asyncio.run(main())


async def post(client: Any, path: str, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
    response = await client.post(path, data=form)
    return response.status, await response.json()


def test_rename_share_and_refusals(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        status, reply = await post(
            client, "/roles/second/edit", {**form, "node_name": "Two", "share": "2"}
        )
        assert (status, reply["reload"]) == (200, True)
        settings = load_settings(control.file.path)
        assert (settings.roles[1].node_name, settings.roles[1].share) == ("Two", 0.02)
        status, reply = await post(client, "/roles/second/edit", {**form, "node_name": "Three"})
        assert status == 409 and "reload" in reply["message"]
        fresh = {**form, "version": control.version()}
        status, reply = await post(client, "/roles/second/edit", {**fresh, "share": "lots"})
        assert (status, reply["message"]) == (400, "Not saved: share must be a number.")
        status, reply = await post(client, "/roles/second/edit", {**fresh, "node_name": ""})
        assert status == 400 and "roles[1].node_name" in reply["message"]
        assert (await client.post("/roles/nobody/edit", data=fresh)).status == 404
        assert (await client.post("/roles/second/edit", data={"node_name": "x"})).status == 403

    run(tmp_path, body)


def test_add_and_remove_a_role(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        add = {"kind": "companion", "name": "third", "node_name": "Third", "port": "5009"}
        status, reply = await post(client, "/roles/add", {**form, **add, "share": "1"})
        assert (status, reply["message"]) == (200, "Saved. Restarted third.")
        third = load_settings(control.file.path).roles[-1]
        assert third.key_file.parent == control.settings.roles[0].key_file.parent
        fresh = {**form, "version": control.version()}
        status, reply = await post(client, "/roles/third/remove", fresh)
        assert status == 200 and "kept" in reply["message"]
        assert [r.name for r in load_settings(control.file.path).roles] == ["companion", "second"]
        bad = {**form, "version": control.version(), **add, "name": "no spaces", "share": "1"}
        status, reply = await post(client, "/roles/add", bad)
        assert status == 400 and "letters, digits" in reply["message"]
        status, reply = await post(client, "/roles/add", {**bad, "kind": "room_server"})
        assert status == 400

    run(tmp_path, body)


def test_radio_power_is_capped_by_region_and_saving_restarts(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        radio = {"region": "eu-uk-868", "preset": "narrow", "receive_amplifier": "off"}
        status, reply = await post(client, "/radio", {**form, **radio, "tx_power_dbm": "11"})
        assert status == 400 and "at most 10" in reply["message"]
        assert not control.restart.is_set()
        status, reply = await post(client, "/radio", {**form, **radio, "tx_power_dbm": "8"})
        assert status == 200 and control.restart.is_set()
        saved = load_settings(control.file.path)
        assert (saved.tx_power_dbm, saved.region, saved.receive_amplifier) == (
            8,
            "eu-uk-868",
            False,
        )
        status, _ = await post(client, "/radio/restart", {"csrf": form["csrf"]})
        assert status == 200

    run(tmp_path, body)


def test_location_for_a_companion(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        here = {"csrf": form["csrf"], "latitude": "51.5", "longitude": "-0.1"}
        status, reply = await post(client, "/roles/companion/location", here)
        assert status == 200 and reply["reload"] is False
        status, reply = await post(client, "/roles/companion/location", {**here, "latitude": "91"})
        assert status == 400 and "latitude" in reply["message"]
        clear = {"csrf": form["csrf"], "clear": "1"}
        assert (await post(client, "/roles/companion/location", clear))[0] == 200

    run(tmp_path, body)


def test_change_password_and_sign_out_everywhere(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        new = "a much longer new password"
        change = {"csrf": form["csrf"], "current": "wrong one", "new": new, "confirm": new}
        status, reply = await post(client, "/admin/password", change)
        assert status == 400 and "current password" in reply["message"]
        status, reply = await post(client, "/admin/password", {**change, "confirm": "other"})
        assert status == 400 and "differ" in reply["message"]
        status, _ = await post(client, "/admin/password", {**change, "current": PASSWORD})
        assert status == 200
        status, reply = await post(client, "/admin/sign-out-all", {"csrf": form["csrf"]})
        assert status == 200 and reply["reload"]
        response = await client.get("/", allow_redirects=False)
        assert response.status == 303  # Signed out.

    run(tmp_path, body)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda text: text.replace(REGION, REGION.replace("= 10", "= 12")), "at most 10"),
        (lambda text: text.replace("869618000", "868000000"), "radio.frequency_hz"),
        (lambda text: text.replace("eu-uk-868", "mars"), "radio.region must be one of"),
    ],
)
def test_a_region_in_the_file_is_checked_at_start(
    tmp_path: Path, change: Any, message: str
) -> None:
    text = GOOD.replace("tx_power_dbm = 10", REGION)
    assert load_settings(write(tmp_path, text)).region == "eu-uk-868"
    with pytest.raises(ValueError, match=re.escape(message)):
        load_settings(write(tmp_path, change(text)))
