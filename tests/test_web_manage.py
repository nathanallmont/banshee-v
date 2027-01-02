"""AC15 over HTTP: edits are checked, saved and applied; refusals say why and change nothing."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

from banshee_v import edits
from banshee_v.bot_blocks import parse
from banshee_v.bot_role import write_bot
from banshee_v.settings import load_settings
from banshee_v.web.app import build_app
from banshee_v.web.auth import AdminStore, Lockout, Sessions
from banshee_v.web.console import Console
from banshee_v.web.keys import SESSIONS as SESSIONS_KEY
from test_bot_blocks import design, rule
from test_control import started
from test_settings_keys import GOOD, GUEST, write
from test_web_console import PASSWORD

LEGACY = 'tx_power_dbm = 10\nregion = "eu-uk-868"'


def run(tmp_path: Path, body: Any, text: str | None = None) -> None:
    async def main() -> None:
        control, manager, budget, _ = await started(tmp_path, *([text] if text else []))
        console = Console(manager, control.settings, airtime_used_s=budget.used_s, control=control)
        store = AdminStore(tmp_path / "admin.json")
        store.complete_setup(PASSWORD)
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
        unnamed = {**form, "version": control.version(), "kind": "companion"}
        unnamed |= {"node_name": "Kitchen Node", "port": "5010", "share": "1"}
        status, reply = await post(client, "/roles/add", unnamed)
        assert status == 200 and "kitchen-node" in reply["message"]

    run(tmp_path, body)


def test_radio_preset_power_cap_and_saving_restarts(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        radio = {"preset": "usa", "receive_amplifier": "off"}
        status, reply = await post(client, "/radio", {**form, **radio, "tx_power_dbm": "23"})
        assert status == 400 and "-9 to 22" in reply["message"]
        assert not control.restart.is_set()
        status, reply = await post(client, "/radio", {**form, **radio, "tx_power_dbm": "8"})
        assert status == 200 and control.restart.is_set()
        saved = load_settings(control.file.path)
        assert (saved.preset, saved.frequency_hz, saved.tx_power_dbm) == ("usa", 910_525_000, 8)
        assert (saved.lora.bandwidth_hz, saved.lora.spreading_factor) == (62_500, 7)
        assert (saved.lora.coding_rate, saved.receive_amplifier) == (5, False)
        status, _ = await post(client, "/radio/restart", {"csrf": form["csrf"]})
        assert status == 200

    run(tmp_path, body)


def test_radio_custom_settings_are_checked_and_saved(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        custom = {
            "preset": "custom",
            "frequency_mhz": "915.125",
            "bandwidth_khz": "125",
            "spreading_factor": "9",
            "coding_rate": "6",
            "tx_power_dbm": "10",
            "receive_amplifier": "unset",
        }
        before = control.file.path.read_text("utf-8")
        refused = [
            ({"frequency_mhz": "927.99"}, "863 to 928"),
            ({"frequency_mhz": "nan"}, "frequency must be a number"),
            ({"frequency_mhz": ""}, "frequency must be a number"),
            ({"bandwidth_khz": "100"}, "bandwidth"),
            ({"spreading_factor": "13"}, "spreading factor"),
            ({"coding_rate": "4"}, "coding rate"),
        ]
        for change, message in refused:
            status, reply = await post(client, "/radio", {**form, **custom, **change})
            assert status == 400 and message in reply["message"], (change, reply)
        assert control.file.path.read_text("utf-8") == before
        status, reply = await post(client, "/radio", {**form, **custom})
        assert status == 200, reply
        saved = load_settings(control.file.path)
        assert (saved.preset, saved.frequency_hz, saved.lora.bandwidth_hz) == (
            "custom",
            915_125_000,
            125_000,
        )
        assert (saved.lora.spreading_factor, saved.lora.coding_rate) == (9, 6)

    run(tmp_path, body)


def test_radio_panel_lists_meshcore_presets_and_shows_the_one_in_use(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        home = await (await client.get("/")).text()
        assert '<option value="eu-uk-narrow" selected>EU/UK (Narrow) · 869.618 MHz' in home
        assert '<option value="usa">USA · 910.525 MHz' in home
        assert '<option value="custom">Custom settings' in home
        assert "433." not in home  # The Heltec V4 cannot use 433 MHz.

    run(tmp_path, body)


def test_location_for_a_companion(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        here = {"csrf": form["csrf"], "latitude": "51.5", "longitude": "-0.1"}
        status, reply = await post(client, "/roles/companion/location", here)
        assert status == 200 and reply["reload"] is True
        status, reply = await post(client, "/roles/companion/location", {**here, "latitude": "91"})
        assert status == 400 and "latitude" in reply["message"]
        status, reply = await post(
            client, "/roles/companion/location/clear", {"csrf": form["csrf"]}
        )
        assert status == 200 and reply["reload"] is True

    run(tmp_path, body)


def test_location_for_a_room_server_or_repeater(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        home = await (await client.get("/")).text()
        assert 'action="/roles/room/location"' in home
        here = {**form, "latitude": "51.5", "longitude": "-0.12"}
        status, reply = await post(client, "/roles/room/location", here)
        assert status == 200 and "restarts" in reply["message"]
        assert load_settings(control.file.path).roles[-1].location == (51.5, -0.12)
        status, reply = await post(client, "/roles/room/location", {**here, "longitude": "181"})
        assert status == 400 and "longitude" in reply["message"]
        home = await (await client.get("/")).text()
        version = re.search(r'name="version" value="([^"]+)"', home)
        assert version
        status, reply = await post(
            client, "/roles/room/location/clear", {**form, "version": version.group(1)}
        )
        assert status == 200
        assert load_settings(control.file.path).roles[-1].location == (0.0, 0.0)

    run(tmp_path, body, GOOD.replace("share = 0.04", "share = 0.03") + GUEST)


def test_a_repeaters_hop_limit_is_set_on_its_tile(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        home = await (await client.get("/")).text()
        assert home.count('name="max_hops"') == 1  # The repeater's tile only.
        assert re.search(r'name="max_hops"[^>]*value="4"|value="4"[^>]*name="max_hops"', home)
        status, reply = await post(client, "/roles/relay/edit", {**form, "max_hops": "0"})
        assert status == 400 and "max_hops" in reply["message"]
        status, reply = await post(client, "/roles/relay/edit", {**form, "max_hops": "2.5"})
        assert status == 400 and "hop limit must be a whole number" in reply["message"]
        status, reply = await post(client, "/roles/relay/edit", {**form, "max_hops": "2"})
        assert status == 200
        assert load_settings(control.file.path).roles[-1].max_hops == 2

    room = GUEST.replace("share = 0.02", "share = 0.01")
    relay = room.replace("room", "relay").replace("5055", "5056")
    relay = relay.replace('"relay_server"', '"repeater"')
    run(tmp_path, body, GOOD.replace("share = 0.04", "share = 0.03") + room + relay)


def test_change_password_and_sign_out_everywhere(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        new = "a much longer new password"
        change = {"csrf": form["csrf"], "current": "wrong one", "new": new, "confirm": new}
        status, reply = await post(client, "/admin/password", change)
        assert status == 400 and "current password" in reply["message"]
        status, reply = await post(client, "/admin/password", {**change, "confirm": "other"})
        assert status == 400 and "differ" in reply["message"]
        other = client.app[SESSIONS_KEY].create()  # Another browser, signed in.
        status, reply = await post(client, "/admin/password", {**change, "current": PASSWORD})
        assert status == 200 and "signed out" in reply["message"]
        assert client.app[SESSIONS_KEY].get(other[0]) is None  # Console security AC4.
        assert (await client.get("/", allow_redirects=False)).status == 200  # This one stays.
        status, reply = await post(client, "/admin/sign-out-all", {"csrf": form["csrf"]})
        assert status == 200 and reply["reload"]
        response = await client.get("/", allow_redirects=False)
        assert response.status == 303  # Signed out.

    run(tmp_path, body)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda text: text.replace(LEGACY, LEGACY.replace("= 10", "= 23")), "-9 to 22"),
        (lambda text: text.replace("869618000", "868000000"), "radio.frequency_hz"),
        (lambda text: text.replace("eu-uk-868", "mars"), "radio.region must be one of"),
        (lambda text: text.replace('region = "eu-uk-868"', 'preset = "usa"'), "USA preset"),
        (lambda text: text.replace('region = "eu-uk-868"', 'preset = "mars"'), "radio.preset"),
        (lambda text: text.replace("eu-uk-868", 'eu-uk-868"\npreset = "usa'), "not both"),
    ],
)
def test_a_preset_in_the_file_is_checked_at_start(
    tmp_path: Path, change: Any, message: str
) -> None:
    text = GOOD.replace("tx_power_dbm = 10", LEGACY)
    assert load_settings(write(tmp_path, text)).preset == "eu-uk-narrow"
    with pytest.raises(ValueError, match=re.escape(message)):
        load_settings(write(tmp_path, change(text)))


def test_without_a_room_server_to_copy_add_role_offers_companion_and_app(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        home = await (await client.get("/")).text()
        assert 'value="companion" selected' in home and 'value="app"' in home
        assert 'value="room_server"' not in home
        assert '<span class="device-sub">companion or app</span>' in home

    run(tmp_path, body)


def test_a_refused_room_add_leaves_no_passwords(tmp_path: Path) -> None:
    """Console security AC3: passwords are only kept for a room that was added."""

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        keys = control.settings.roles[0].key_file.parent
        room = {"kind": "room_server", "name": "hall", "node_name": "Hall", "port": "5011"}
        room |= {"share": "1", "admin_password": "a-pass", "guest_password": "g-pass"}
        stale = {**form, "version": "0000000000000000"}  # Another window saved first.
        status, _ = await post(client, "/roles/add", {**stale, **room})
        assert status == 409
        assert not (keys / "hall.passwords.json").exists()
        # A passwords file kept from a removed role is put back as it was.
        kept = keys / "hall.passwords.json"
        kept.write_text('{"admin_password": "old"}\n', "utf-8")
        status, _ = await post(client, "/roles/add", {**stale, **room})
        assert status == 409
        assert kept.read_text("utf-8") == '{"admin_password": "old"}\n'

    run(tmp_path, body, GOOD + GUEST)


def test_item_26_private_data_channels(tmp_path: Path) -> None:
    """AC9: made, shown after the password again, and removed; the page never holds a key."""
    shared = "00112233445566778899aabbccddeeff"

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        csrf = {"csrf": form["csrf"]}
        status, reply = await post(client, "/data/channels/add", {**csrf, "name": "<b>Us</b>"})
        assert (status, reply["reload"]) == (200, True)
        named = {**csrf, "channel": "Work"}
        status, _ = await post(
            client, "/data/channels/add", {**csrf, "name": "Work", "key": shared}
        )
        assert status == 200
        home = await (await client.get("/")).text()
        assert "&lt;b&gt;Us&lt;/b&gt;" in home and "<b>Us</b>" not in home
        assert shared not in home
        status, reply = await post(client, "/data/channels/add", {**csrf, "name": "work"})
        assert status == 400 and "already" in reply["message"]
        status, reply = await post(client, "/data/channels/key", {**named, "password": "wrong"})
        assert status == 400 and "key" not in reply
        status, reply = await post(client, "/data/channels/key", {**named, "password": PASSWORD})
        assert (status, reply["key"]) == (200, shared)
        gone = {**csrf, "channel": "nobody"}
        response = await client.post("/data/channels/key", data={**gone, "password": PASSWORD})
        assert response.status == 404
        assert (await client.post("/data/channels/remove", data=gone)).status == 404
        assert (await client.post("/data/channels/add", data={"name": "x"})).status == 403
        status, reply = await post(client, "/data/channels/remove", named)
        assert status == 200
        assert "Work" not in await (await client.get("/")).text()

    run(tmp_path, body)


def test_item_27_an_app_is_added_shown_its_token_and_changed(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        add = {"kind": "app", "node_name": "Name Bot", "port": "5019", "share": "1"}
        status, reply = await post(client, "/roles/add", {**form, **add})
        assert status == 200 and "name-bot" in reply["message"]
        spec = load_settings(control.file.path).roles[-1]
        assert (spec.kind, spec.advert_interval_hours, spec.data_channels) == ("app", 12, ())
        assert spec.token_file and spec.token_file.parent == spec.key_file.parent
        csrf = {"csrf": form["csrf"]}
        status, reply = await post(client, "/roles/name-bot/token", {**csrf, "password": "wrong"})
        assert status == 400 and "key" not in reply
        asked = {**csrf, "password": PASSWORD}
        status, reply = await post(client, "/roles/name-bot/token", asked)
        token = reply["key"]
        assert status == 200 and len(token) >= 32
        home = await (await client.get("/")).text()
        assert token not in home and "http://127.0.0.1:5019/v1/" in home
        assert (await client.post("/roles/companion/token", data=asked)).status == 404
        assert (await client.post("/roles/companion/token/new", data=csrf)).status == 404
        assert (await post(client, "/roles/name-bot/token/new", csrf))[0] == 200
        assert (await post(client, "/roles/name-bot/token", asked))[1]["key"] != token
        edit = {**form, "version": control.version(), "data_channels": " Family, ,Work "}
        status, _ = await post(
            client, "/roles/name-bot/edit", {**edit, "advert_interval_hours": "0"}
        )
        assert status == 200
        spec = load_settings(control.file.path).roles[-1]
        assert (spec.advert_interval_hours, spec.data_channels) == (0, ("Family", "Work"))
        edit = {**form, "version": control.version(), "data_channels": "Family"}
        assert (await post(client, "/roles/second/edit", edit))[0] == 400

    run(tmp_path, body)


def test_an_app_has_a_location_like_any_other_node(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        add = {"kind": "app", "node_name": "Name Bot", "port": "5019", "share": "1"}
        assert (await post(client, "/roles/add", {**form, **add}))[0] == 200
        home = await (await client.get("/")).text()
        assert 'action="/roles/name-bot/location"' in home
        assert 'action="/roles/name-bot/location/clear"' in home
        here = {"csrf": form["csrf"], "latitude": "51.5", "longitude": "-0.12"}
        assert (await post(client, "/roles/name-bot/location", here))[0] == 200
        for wrong in ({"latitude": "91"}, {"longitude": "181"}, {"longitude": ""}):
            status, reply = await post(client, "/roles/name-bot/location", {**here, **wrong})
            assert status == 400 and "itude" in reply["message"]
        clear = {"csrf": form["csrf"]}
        assert (await post(client, "/roles/name-bot/location/clear", clear))[0] == 200

    run(tmp_path, body)


def test_only_removing_or_replacing_something_asks_first(tmp_path: Path) -> None:
    """The owner wants no warning for everyday actions, such as an advert or a restart."""

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        home = await (await client.get("/")).text()
        for everyday in ("/stop", "/advert", "/checks/find", "/radio/restart", "/sign-out-all"):
            assert everyday in home
        asks = set(re.findall(r'data-confirm="(\w+)', home))
        assert "Remove" in asks
        assert asks <= {"Remove", "Make", "Give"}

    run(tmp_path, body)


def test_item_41_a_bot_is_added_without_a_restart_and_shown(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        file = edits.bot_file(control.settings, "greeter")
        write_bot(file, parse(design(rule())))
        add = edits.add_bot(control.settings, "greeter", "Greeter", 0.005)
        said = await control.change(control.version(), add)
        assert "greeter" in said and not control.restart.is_set()
        spec = load_settings(control.file.path).roles[-1]
        assert (spec.kind, spec.port, spec.bot_file) == ("bot", 0, file)
        home = await (await client.get("/")).text()
        assert 'data-f="bot-problem"' in home and 'action="/roles/greeter/location"' in home
        tile = home.split('data-role="greeter"', 1)[1]
        assert "TCP port" not in tile.split('data-role="', 1)[0]
        csrf = {"csrf": form["csrf"], "password": PASSWORD}
        assert (await client.post("/roles/greeter/token", data=csrf)).status == 404
        edit = {**form, "version": control.version(), "node_name": "Hello"}
        status, _ = await post(client, "/roles/greeter/edit", edit)
        assert status == 200 and load_settings(control.file.path).roles[-1].node_name == "Hello"

    run(tmp_path, body)
