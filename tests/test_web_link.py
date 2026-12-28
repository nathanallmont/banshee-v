"""Item 22 part 1: the Site link panel (AC1, AC10)."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from banshee_v import site_link
from banshee_v.site_link import SiteLink, read_code
from banshee_v.web.keys import CONSOLE
from test_app_role import until
from test_cells import advert
from test_site_link import link_port
from test_web_console import PASSWORD
from test_web_manage import post, run

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")


def linked(client: Any, folder: Path) -> SiteLink:
    folder.mkdir()
    link = SiteLink(folder, software="1.0")
    client.server.app[CONSOLE].link = link
    return link


def test_a_code_needs_the_password_and_is_shown_once(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        assert (await post_status(client, "/link/code", form)) == 404
        link = linked(client, tmp_path / "x")
        page = await (await client.get("/")).text()
        assert 'action="/link/code"' in page and 'action="/link/join"' in page
        port = link_port()
        ask = {**form, "address": " my.site.example ", "port": str(port), "password": "wrong"}
        status, reply = await post(client, "/link/code", ask)
        assert status == 400 and "password" in reply["message"]
        assert link.snapshot()["state"] == "off"
        ask["password"] = PASSWORD
        taken = {**ask, "port": str(control.settings.roles[0].port)}
        for bad in ({**ask, "address": "a b"}, {**ask, "port": "80"}, taken):
            status, reply = await post(client, "/link/code", bad)
            assert status == 400 and reply["message"].startswith("No code made: ")
        status, reply = await post(client, "/link/code", ask)
        assert status == 200 and read_code(reply["key"])[:2] == ("my.site.example", port)
        shown = json.dumps(client.server.app[CONSOLE].snapshot())
        assert link.snapshot()["state"] == "waiting" and reply["key"] not in shown
        status, again = await post(client, "/link/code", ask)  # The first is then no use.
        assert status == 200 and again["key"] != reply["key"]
        status, reply = await post(client, "/link/end", form)
        assert (status, reply["message"]) == (200, "Link ended.")
        assert link.snapshot()["state"] == "off"

    run(tmp_path, body)


async def post_status(client: Any, path: str, form: dict[str, str]) -> int:
    return int((await client.post(path, data=form)).status)


def test_joining_with_a_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(site_link, "TICK_S", 0.05)

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        link = linked(client, tmp_path / "x")
        status, reply = await post(client, "/link/join", {**form, "code": "nonsense"})
        assert status == 400 and "not a link code" in reply["message"]
        (tmp_path / "y").mkdir()
        other = SiteLink(tmp_path / "y", software="1.0")
        running = [asyncio.create_task(one.run()) for one in (link, other)]
        code = await other.offer("127.0.0.1", link_port())
        assert (await post(client, "/link/join", {**form, "code": code}))[0] == 200
        await until(lambda: link.snapshot()["state"] == other.snapshot()["state"] == "up")
        status, reply = await post(client, "/link/join", {**form, "code": code})
        assert status == 400 and "linked already" in reply["message"]
        assert await post_status(client, "/link/end", {}) == 403
        assert (await post(client, "/link/end", form))[0] == 200
        await until(lambda: other.snapshot()["state"] == "off")
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    run(tmp_path, body)


def test_item_34_sharing_who_is_heard_is_the_owners_choice(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        link = linked(client, tmp_path / "x")
        assert (await post(client, "/link/share", {**form, "share": "on"}))[0] == 400
        link.join(site_link.make_code("x.example", 8444, b"f" * 32, b"s" * 32))
        for share, now in (("on", True), ("off", False)):
            assert (await post(client, "/link/share", {**form, "share": share}))[0] == 200
            assert link.snapshot()["shares"] is now
        page = await (await client.get("/")).text()  # Item 34 AC12: filled in by console.js.
        for part in ("over", "came", "kept", "refused", "here", "there"):
            assert f'data-f="area-{part}"' in page
        assert link.snapshot()["areas"]["there"] == {"count": 0, "nodes": []}
        key = advert("person", 100)[:32].hex()
        status, reply = await post(client, "/link/announce", {**form, "key": key})
        assert status == 400 and "not listed" in reply["message"]
        link._heard_there.note(advert("person", 100))
        for path, picked in (("/link/announce", True), ("/link/announce/stop", False)):
            assert await post_status(client, path, {"key": key}) == 403
            assert (await post(client, path, {**form, "key": key}))[0] == 200
            assert link.snapshot()["areas"]["there"]["nodes"][0]["picked"] is picked

    run(tmp_path, body)
