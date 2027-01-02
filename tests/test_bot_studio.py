"""Item 41: Bot Studio over HTTP: a bot is made, tried, put live and changed on the screen."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

import test_control
from banshee_v import edits
from banshee_v.app_role import AppHost
from banshee_v.bot_blocks import parse, problems
from banshee_v.bot_role import BotRole, read_bot, stored
from banshee_v.bot_templates import TEMPLATES
from banshee_v.build import build_roles
from banshee_v.companion_state import write_state
from banshee_v.roles import Role
from banshee_v.settings import Settings, load_settings
from banshee_v.web.app import build_app
from banshee_v.web.auth import AdminStore, Lockout, Sessions
from banshee_v.web.console import Console
from test_app_role import until
from test_bot_blocks import design, rule
from test_settings_keys import GOOD, write
from test_web_console import PASSWORD

SAM, WORK = "ab" * 32, "0c" * 16
REPLY = {"block": "reply", "text": ["Hi"]}
POST = {"block": "post", "channel": "Work", "text": ["Hi"]}
SEND = {"block": "send", "who": SAM, "name": "Sam", "text": ["Hi"]}


class Studio:
    def __init__(self, client: Any, csrf: str, control: Any, manager: Any) -> None:
        self.client, self.csrf, self.control, self.manager = client, csrf, control, manager

    async def ask(self, what: str, **body: Any) -> tuple[int, dict[str, Any]]:
        answer = await self.client.post(f"/studio/{what}", json=body, headers={"X-CSRF": self.csrf})
        kind = answer.headers["Content-Type"]
        return answer.status, await answer.json() if "json" in kind else {}

    async def page(self, name: str = "") -> dict[str, Any]:
        found: dict[str, Any] = await (
            await self.client.get("/studio/data", params={"bot": name})
        ).json()
        return found

    async def live(self, made: Any, **more: Any) -> tuple[int, dict[str, Any]]:
        body = {"node_name": "Greeter", "share": 0.5, "take_from": "", **more}
        return await self.ask("live", design=made, **body)

    def spec(self, name: str) -> Any:
        found = load_settings(self.control.file.path).roles
        return next(role for role in found if role.name == name)


def run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: Callable[[Studio], Awaitable[None]],
    text: str = GOOD,
) -> None:
    host = AppHost()

    class RealBots(test_control.Built):
        """The other roles are stand-ins; a bot is the real thing."""

        def __call__(self, settings: Settings) -> Mapping[str, Role]:
            real = {n: r for n, r in build_roles(settings, host).items() if isinstance(r, BotRole)}
            return {**super().__call__(settings), **real}

    async def main() -> None:
        monkeypatch.setattr(test_control, "Built", RealBots)
        for role in load_settings(write(tmp_path, text)).roles:
            if role.name == "companion" and role.state_file is not None:
                role.state_file.parent.mkdir(parents=True, exist_ok=True)
                state = {
                    "prefs": {},
                    "contacts": [
                        {"public_key": SAM, "name": "Sam", "adv_type": 1},
                        {"public_key": "cd" * 32, "name": "Hill", "adv_type": 2},
                    ],
                    "channels": [{"index": 1, "name": "Work", "secret": WORK}],
                }
                write_state(role.state_file, state)
        control, manager, budget, _ = await test_control.started(tmp_path, text)
        console = Console(manager, control.settings, airtime_used_s=budget.used_s, control=control)
        assert console.bots is not None
        host.channel_key, host.contact = console.bots.own.channel_key, console.bots.own.contact
        store = AdminStore(tmp_path / "admin.json")
        store.complete_setup(PASSWORD)
        sessions = Sessions()
        app = build_app(store, sessions, Lockout(), console)
        async with TestClient(TestServer(app)) as client:
            token, csrf = sessions.create()
            client.session.cookie_jar.update_cookies({"bv_session": token})
            await body(Studio(client, csrf, control, manager))
        await manager.stop_all()

    asyncio.run(main())


def test_ac1_a_bot_is_made_changed_put_back_and_switched_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(s: Studio) -> None:
        others = {name: s.manager.role(name) for name in ("companion", "second")}
        new = await s.page()
        assert (new["version"], new["design"], new["running"]) == ("", None, False)
        first, second = design(rule()), design(rule(do=[REPLY, REPLY]))
        status, said = await s.live(first)
        assert (status, said["name"]) == (200, "greeter")
        role = s.manager.role("greeter")
        await until(role.on_air)
        assert not s.control.restart.is_set()
        assert {name: s.manager.role(name) for name in others} == others  # AC5
        assert (s.spec("greeter").share, s.spec("greeter").node_name) == (0.005, "Greeter")

        now = await s.page("greeter")
        assert now["running"] and now["design"] == first and not now["previous"]
        save = {"name": "greeter", "design": second, "version": now["version"], "start": False}
        status, said = await s.ask("save", **save)
        assert status == 200 and "new blocks" in said["message"]
        assert s.manager.role("greeter") is role and role.on_air()  # AC11: never off the air.
        assert role._engine.design.data == second
        assert (await s.ask("save", **save))[0] == 409  # Another window's older copy.

        now = await s.page("greeter")
        assert now["previous"]
        assert (await s.ask("back", name="greeter", version=now["version"]))[0] == 200
        assert role._engine.design.data == first
        assert stored(s.spec("greeter").bot_file).design.data == first  # type: ignore[union-attr]

        await s.client.post("/roles/greeter/stop", headers={"X-CSRF": s.csrf})
        now = await s.page("greeter")
        unfinished = {"name": "greeter", "design": design(rule(do=[])), "version": now["version"]}
        assert (await s.ask("save", **unfinished, start=True))[0] == 400
        status, said = await s.ask("save", **unfinished, start=False)
        assert status == 200 and "switched off" in said["message"]
        now = await s.page("greeter")
        again = {"name": "greeter", "design": first, "version": now["version"], "start": True}
        assert (await s.ask("save", **again))[0] == 200
        await until(s.manager.role("greeter").on_air)

        remove = {"csrf": s.csrf, "version": s.control.version()}
        assert (await s.client.post("/roles/greeter/remove", data=remove)).status == 200
        assert (await s.client.get("/studio/data", params={"bot": "greeter"})).status == 404
        assert (await s.live(first))[1]["name"] == "greeter-2"

    run(tmp_path, monkeypatch, body)


def test_ac3_go_live_is_refused_until_it_is_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(s: Studio) -> None:
        bad = design(
            rule(do=[{"block": "reply", "text": []}]),
            rule(do=[{**POST, "channel": "Secret"}]),
            rule(do=[{**SEND, "who": "ef" * 32}]),
            rule(do=[POST, SEND]),
        )
        status, said = await s.ask("check", design=bad, node_name="B", name="")
        assert status == 200
        assert [p["where"] for p in said["problems"]] == [
            "rules.0.do.0",
            "rules.1.do.0",
            "rules.2.do.0",
        ]
        status, said = await s.live(bad)
        assert status == 400 and "not finished" in said["message"]
        status, said = await s.live(design(rule()), node_name=" ")
        assert status == 400 and "name" in said["message"]
        assert (await s.ask("check", design={"bot": 1}, node_name=""))[0] == 400
        assert (await s.ask("live", design=design(rule()), node_name="x", share="1"))[0] == 400
        assert (await s.live(design(rule()), node_name="x" * 40))[0] == 400
        assert not list(tmp_path.rglob("*.bot.json"))  # Nothing is left behind.

    run(tmp_path, monkeypatch, body)


def test_ac4_trying_it_uses_the_same_rules_and_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(s: Studio) -> None:
        made = next(t for t in TEMPLATES if t["name"] == "Roll call")
        asked = {"design": {"bot": 1, "rules": made["rules"]}, "node_name": "Roll"}
        said: dict[str, Any] = {"chat": ""}

        async def say(**event: Any) -> dict[str, Any]:
            nonlocal said
            status, said = await s.ask("try", chat=said["chat"], event=event, **asked)
            assert status == 200, said
            return said

        for name in ("Sam", "Alex"):
            await say(kind="message", text="Here", name=name)
        assert said["runs"][0]["blocks"] == 4 and said["lists"] == {"Here": ["Sam", "Alex"]}
        await say(kind="message", text="list", name="Jo")
        assert said["runs"][0]["steps"][0]["text"] == "Here today: Sam, Alex"
        assert said["runs"][0]["steps"][0]["where"] == "rules.1.do.0"
        await say(kind="day")
        assert said["lists"] == {} and said["timed"]
        await say(kind="message", text="list", name="Jo")
        assert said["runs"][0]["steps"][0]["text"] == "Here today: nobody yet"

        asked["design"] = design(rule({"block": "time", "at": "10:00", "days": [6]}, [POST]))
        await say(kind="next")  # The blocks changed; the chat goes on.
        assert said["clock"] == "Sun 10:00"
        assert said["runs"][0]["steps"][0] == {
            "where": "rules.0.do.0",
            "what": "sent",
            "text": "Hi",
            "to": "Work",
        }
        assert (await s.ask("try", chat="", event={"kind": "x"}, **asked))[0] == 400
        assert (await s.ask("try", chat="", event=5, **asked))[0] == 400
        long = {"kind": "message", "text": "x" * 161}
        assert (await s.ask("try", chat="", event=long, **asked))[0] == 400
        assert not s.manager._switch._radio.sent  # Nothing went out.

    with caplog.at_level(logging.DEBUG):
        run(tmp_path, monkeypatch, body)
    assert "Alex" not in caplog.text


def test_ac6_airtime_comes_only_from_the_node_picked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(s: Studio) -> None:
        free = (await s.page())["free"]
        roles = {role.name: role.share for role in s.control.settings.roles}
        want = round((free + 0.004) * 100, 4)
        status, said = await s.live(design(rule()), share=want)
        assert status == 400 and "choose a node" in said["message"]
        before = {name: s.manager.role(name) for name in roles}
        status, said = await s.live(design(rule()), share=want, take_from="second")
        assert status == 200, said
        assert s.spec("second").share == pytest.approx(roles["second"] - 0.004)
        assert s.spec("companion").share == roles["companion"]
        assert {name: s.manager.role(name) for name in roles} == before  # Neither restarted.
        assert (await s.page())["free"] == 0
        status, said = await s.live(design(rule()), share=90, take_from="second")
        assert status == 400 and "too little" in said["message"]

    run(tmp_path, monkeypatch, body)


def test_a_private_channel_and_a_contact_come_from_the_operators_companion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(s: Studio) -> None:
        new = await s.page()
        assert new["channels"] == ["Work"]
        assert new["people"] == [{"key": SAM, "name": "Sam"}]  # A repeater is not one.
        assert WORK not in json.dumps(new)
        assert (await s.live(design(rule(do=[POST, SEND]))))[0] == 200
        role = s.manager.role("greeter")
        await until(role.on_air)
        await until(lambda: role.channels() == ["Work"])
        assert role.contacts() == [{"name": "Sam", "key": SAM}]
        assert role._stored_channels()[0]["secret"].startswith(WORK)

    run(tmp_path, monkeypatch, body)


def test_ac12_a_bot_is_saved_to_a_file_and_opened_without_going_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(s: Studio) -> None:
        made = design(rule(do=[REPLY, POST, SEND]))
        status, saved = await s.ask("file", design=made, node_name="My Bot 🤖")
        assert (status, saved["file"]) == (200, "my-bot.json")
        assert SAM not in saved["text"] and "Work" not in saved["text"]
        roles = [role.name for role in s.control.settings.roles]
        status, opened = await s.ask("open", text=saved["text"])
        assert (status, opened["name"]) == (200, "My Bot 🤖")
        assert opened["design"]["rules"][0]["do"][0] == REPLY
        assert [role.name for role in s.control.settings.roles] == roles
        assert not list(tmp_path.rglob("*.bot.json"))  # Only Go live makes it a node.
        assert (await s.live(opened["design"]))[0] == 400
        status, said = await s.ask("open", text="<html>")
        assert status == 400 and "not a bot" in said["message"]
        assert (await s.ask("open", text=5))[0] == 400
        assert (await s.ask("file", design={"bot": 1}, node_name="x"))[0] == 400
        unnamed = (await s.ask("file", design=design(), node_name=""))[1]
        assert unnamed["file"] == "my-bot.json"

    run(tmp_path, monkeypatch, body)


def test_a_damaged_bot_can_be_started_afresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(s: Studio) -> None:
        await s.live(design(rule()))
        file = s.spec("greeter").bot_file
        await s.client.post("/roles/greeter/stop", headers={"X-CSRF": s.csrf})
        file.write_text('{"version": 99}', encoding="utf-8")
        now = await s.page("greeter")
        assert now["design"] is None and "another version" in now["problem"]
        again = {"name": "greeter", "design": design(rule()), "version": now["version"]}
        assert (await s.ask("save", **again, start=True))[0] == 200
        assert file.with_suffix(".unread").read_text("utf-8") == '{"version": 99}'
        assert read_bot(file)[0].data == design(rule())

    run(tmp_path, monkeypatch, body)


def test_a_rename_that_leaves_no_room_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(s: Studio) -> None:
        post = {"block": "post", "channel": "#a", "text": ["x" * 145]}
        assert (await s.live(design(rule(do=[post]))))[0] == 200
        for name, status in (("A much longer name", 400), ("Hello", 200)):
            form = {"csrf": s.csrf, "version": s.control.version(), "node_name": name}
            assert (await s.client.post("/roles/greeter/edit", data=form)).status == status

    run(tmp_path, monkeypatch, body)


def test_the_studio_is_for_the_operator_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(s: Studio) -> None:
        home = await (await s.client.get("/")).text()
        assert 'href="/studio"' in home
        page = await (await s.client.get("/studio")).text()
        assert "Bot Studio" in page and "studio.js" in page and "<style" not in page
        assert (await s.client.post("/studio/live", json={})).status == 403
        assert (await s.ask("save", name="companion", design=design(rule()), version=""))[0] == 404
        s.client.session.cookie_jar.clear()
        assert (await s.client.post("/studio/live", json={})).status == 401
        answer = await s.client.get("/studio/data", allow_redirects=False)
        assert answer.status == 303

    run(tmp_path, monkeypatch, body)


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: str(t["name"]))
def test_ac14_each_template_has_only_blanks_to_fill(template: dict[str, Any]) -> None:
    made = parse({"bot": 1, "rules": template["rules"]})
    blanks = {"Help desk": 2, "Reminder": 1}.get(template["name"], 0)
    found = problems(made, "x" * 32)
    assert len(found) == blanks, found
    assert all(p.says.startswith(("Type", "Choose")) for p in found)


def test_taking_airtime_never_leaves_a_node_with_none() -> None:
    assert edits.share_short([0.05, 0.05], 0.005, 0.1) == 0.005
    assert edits.share_short([0.03, 0.03, 0.03], 0.01, 0.1) == 0.0  # Not fooled by rounding.
