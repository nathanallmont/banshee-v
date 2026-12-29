"""Faults a review of the admin screen found, each kept from coming back."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from aiohttp import FormData

from banshee_v import room_passwords, service
from banshee_v.companion_state import read_state
from banshee_v.control import Control
from banshee_v.edits import role_entry
from banshee_v.import_meshcore import export_backup
from banshee_v.roles import CompanionRole
from banshee_v.service import run_service
from banshee_v.settings import Settings, load_settings
from test_control import started
from test_identity import SEED, STATE, keys_for
from test_service import ServiceRadio, settings_for
from test_settings_keys import GOOD, GUEST
from test_web_manage import post, run


async def until(true: Any) -> None:
    for _ in range(500):
        if true():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came true")


def test_a_change_saved_while_the_radio_restarts_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[Control] = []
    radios: list[ServiceRadio] = []
    go_on = threading.Event()

    class Recorded(Control):
        def __init__(self, *args: Any) -> None:
            super().__init__(*args)
            made.append(self)

    class Slow(ServiceRadio):
        def begin(self) -> bool:
            if len(radios) == 2:
                go_on.wait(5)
            return super().begin()

    def factory(_: Settings) -> ServiceRadio:
        radios.append(Slow())
        return radios[-1]

    def rename(raw: dict[str, Any]) -> None:
        role_entry(raw, "second")["node_name"] = "Changed"

    monkeypatch.setattr(service, "Control", Recorded)

    async def body() -> None:
        stop = asyncio.Event()
        file = tmp_path / "s.toml"
        task = asyncio.create_task(
            run_service(
                settings_for(tmp_path), radio_factory=factory, stop=stop, settings_path=file
            )
        )
        await until(lambda: made and made[0].role("second"))
        control = made[0]
        await control.restart_radio()
        await until(lambda: len(radios) == 2)
        assert control.role("second") is None  # Nothing can start on the radio that stopped.
        await control.change(control.version(), rename)
        go_on.set()
        await until(lambda: len(radios) == 3 and control.role("second"))
        assert control.settings.roles[1].node_name == "Changed"
        assert not control.restart.is_set()
        stop.set()
        await task

    asyncio.run(body())


def test_a_room_added_with_a_blank_password_is_refused(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        room = {**form, "kind": "room_server", "node_name": "Hall", "port": "5033", "share": "1"}
        for given in (("", ""), ("a", ""), ("", "g")):
            words = dict(zip(room_passwords.KINDS, given, strict=True))
            status, reply = await post(client, "/roles/add", {**room, **words})
            assert status == 400 and "guest password" in reply["message"]
        assert not list(tmp_path.rglob("hall.passwords.json"))

    run(tmp_path, body, GOOD + GUEST)


def test_saving_passwords_leaves_a_stopped_room_off(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        room = {"csrf": form["csrf"], "admin_password": "new"}
        _, reply = await post(client, "/roles/room/passwords", room)
        assert "restarted" in reply["message"] and control._manager.running("room")
        await control._manager.stop("room")
        status, reply = await post(client, "/roles/room/passwords", room)
        assert status == 200 and "next start" in reply["message"]
        assert not control._manager.running("room")

    run(tmp_path, body, GOOD + GUEST)


def test_live_figures_stop_when_the_session_ends(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        figures = await client.get("/events")
        await figures.content.readuntil(b"\n\n")
        await client.post("/admin/sign-out-all", data={"csrf": form["csrf"]})
        await asyncio.wait_for(figures.content.read(), 5)
        assert figures.content.at_eof()

    run(tmp_path, body)


def test_a_removed_companion_is_imported_again(tmp_path: Path) -> None:
    keys_for(tmp_path)
    backup = json.dumps(export_backup(SEED, STATE)).encode()

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        async def load(**more: str) -> tuple[int, str]:
            upload = FormData()
            fields = {"csrf": form["csrf"], "version": control.version(), **more}
            for key, value in {**fields, "port": "5010", "share": "1"}.items():
                upload.add_field(key, value)
            upload.add_field("backup", backup, filename="b.json")
            reply = await client.post("/roles/import", data=upload)
            return reply.status, (await reply.json())["message"]

        assert (await load())[0] == 200
        gone = {"csrf": form["csrf"], "version": control.version()}
        assert (await post(client, "/roles/mine/remove", gone))[0] == 200
        status, message = await load(name="mine")
        assert status == 400 and "earlier mine" in message
        assert (await load())[0] == 200
        assert load_settings(control.file.path).roles[-1].name == "mine-2"

    run(tmp_path, body)


def test_a_location_is_kept_for_a_companion_that_never_ran(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        place = {"csrf": form["csrf"], "latitude": "51.5", "longitude": "-0.12"}
        assert (await post(client, "/roles/companion/location", place))[0] == 200
        state = read_state(control.settings.roles[0].state_file)
        assert state is not None and state["prefs"]["latitude"] == 51.5

    run(tmp_path, body)


def test_a_channel_name_with_a_comma_is_refused(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        channel = {"csrf": form["csrf"], "name": "one, two"}
        status, reply = await post(client, "/data/channels/add", channel)
        assert status == 400 and "comma" in reply["message"]

    run(tmp_path, body)


def test_a_name_given_in_the_app_is_shown_and_kept_until_another_is_typed(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        old = control.settings.roles[0].node_name
        file = control.settings.roles[0].state_file
        file.parent.mkdir(exist_ok=True)
        file.write_text(
            json.dumps(
                {"version": 1, "prefs": {"node_name": "Phone's"}, "contacts": [], "channels": []}
            ),
            "utf-8",
        )
        edit = {**form, "node_name": old, "node_name_shown": old, "share": "1"}
        assert (await post(client, "/roles/companion/edit", edit))[0] == 200
        assert read_state(file)["prefs"]["node_name"] == "Phone's"  # type: ignore[index]
        edit |= {"version": control.version(), "node_name_shown": "Phone's"}
        assert (await post(client, "/roles/companion/edit", edit))[0] == 200
        assert read_state(file)["prefs"]["node_name"] == old  # type: ignore[index]

    run(tmp_path, body)


def test_a_companion_says_its_name_as_saved(tmp_path: Path) -> None:
    def role() -> CompanionRole:
        return CompanionRole(
            seed=SEED,
            node_name="File",
            bind="127.0.0.1",
            port=0,
            state_file=tmp_path / "c.json",
            radio_config={},
        )

    assert role().shown_name() == "File"
    (tmp_path / "c.json").write_text(json.dumps({"version": 1, **STATE}), "utf-8")
    assert role().shown_name() == "Mine"
    (tmp_path / "c.json").write_text("{", "utf-8")
    assert role().shown_name() == "File"


def test_the_last_advert_is_the_newest_across_midnight(tmp_path: Path) -> None:
    from banshee_v.web.console import Console

    async def main() -> None:
        control, manager, budget, _ = await started(tmp_path)
        console = Console(manager, control.settings, airtime_used_s=budget.used_s, control=control)
        assert console.snapshot()["last_advert"] is None
        manager.advert_sent.update(companion=86_390.0, second=86_410.0)
        assert console.snapshot()["last_advert"] == "00:00:10 UTC"
        console.detach()
        assert console.snapshot()["roles"][0]["state"] == "stopped"
        await manager.stop_all()

    asyncio.run(main())
