"""Item 21: the Files panel (AC8, AC10, AC11)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import aiohttp

from banshee_v import carriers
from banshee_v import file_codec as codec
from banshee_v.data_link import _Outgoing
from banshee_v.envelope import FILE
from banshee_v.file_codec import Offer, Piece, Want
from banshee_v.web.keys import CONSOLE
from test_web_manage import post, run

KEY = "00112233445566778899aabbccddeeff"


def upload(csrf: str, name: str, data: bytes, **more: str) -> aiohttp.FormData:
    form = aiohttp.FormData(quote_fields=False)  # As browsers send names.
    for key, value in {"csrf": csrf, "node": "companion", "channel": "Us", **more}.items():
        form.add_field(key, value)
    form.add_field("file", data, filename=name, content_type="text/html")
    return form


def console_of(client: Any) -> Any:
    return client.server.app[CONSOLE]


def hear(console: Any, *parts: codec.Part) -> None:
    for n, part in enumerate(parts):
        (raw,) = carriers.to_channel(FILE, codec.pack(part), n, bytes.fromhex(KEY))
        console.data.heard(raw, -90, 5.0)


def test_a_file_is_offered_saved_and_removed(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        csrf = form["csrf"]
        assert "add a private channel under Data channels first" in await home(client)
        await post(client, "/data/channels/add", {"csrf": csrf, "name": "Us", "key": KEY})
        assert 'action="/files/offer"' in await home(client)
        page = b"<script>alert(1)</script>"
        status, reply = await post(client, "/files/offer", upload(csrf, "../<b>é.html", page))  # type: ignore[arg-type]
        assert status == 200 and "Offered" in reply["message"]
        files = console_of(client).snapshot()["files"]
        (row,) = files["list"]
        assert (row["name"], row["state"], row["mine"]) == ("_b_é.html", "ready", True)
        assert files["allowance_s"]["companion"] > 0
        assert KEY not in json.dumps(files)
        saved = await client.post("/files/save", data={"csrf": csrf, "id": row["id"]})
        assert await saved.read() == page
        assert saved.headers["Content-Type"] == "application/octet-stream"
        assert saved.headers["X-Content-Type-Options"] == "nosniff"
        assert saved.headers["Content-Disposition"] == (
            "attachment; filename=\"_b_.html\"; filename*=UTF-8''_b_%C3%A9.html"
        )
        asked = {"csrf": csrf, "id": row["id"]}
        assert (await post(client, "/files/remove", asked))[0] == 200
        status, reply = await post(client, "/files/save", asked)
        assert status == 409 and reply["message"] == "No such file; it may have expired."

    run(tmp_path, body)


def test_a_heard_file_is_fetched_and_cancelled(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        console, data = console_of(client), bytes(range(200))
        console.data.channels.add("Us", KEY)
        ident = codec.file_id(data)
        hear(console, Offer(ident, 200, "a.bin"))
        (row,) = console.snapshot()["files"]["list"]
        asked = {"csrf": form["csrf"], "id": row["id"]}
        assert (await post(client, "/files/save", asked))[0] == 409
        assert (await post(client, "/files/get", asked))[0] == 200
        assert console.snapshot()["files"]["list"][0]["state"] == "getting"
        await post(client, "/files/cancel", asked)
        assert console.snapshot()["files"]["list"][0]["state"] == "offered"
        await post(client, "/files/get", asked)
        hear(console, *(Piece(ident, n, codec.encode(data, n)) for n in (5, 1)))
        saved = await client.post("/files/save", data=asked)
        assert await saved.read() == data

    run(tmp_path, body)


def test_a_piece_of_our_own_going_out_late_does_not_drop_a_request(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        console, data = console_of(client), bytes(range(200))
        console.data.channels.add("Us", KEY)
        others: list[bytes] = []
        console.data.on_message(lambda _, message, __: others.append(message.data))
        console.offer_file("companion", "Us", "a.bin", data)
        ident = codec.file_id(data)
        hear(console, Want(ident, 2, 0))
        assert console.snapshot()["files"]["list"][0]["to_send"] == 3
        late = codec.pack(Piece(ident, 1, codec.encode(data, 1)))
        (raw,) = carriers.to_channel(FILE, late, 900, bytes.fromhex(KEY))
        console.data._mark_ours("companion", raw, _Outgoing(FILE, [raw], 1))
        console.data.sent("companion", raw)
        assert late in others
        assert console.snapshot()["files"]["list"][0]["to_send"] == 3

    run(tmp_path, body)


def test_what_is_refused(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        csrf, console = form["csrf"], console_of(client)
        console.data.channels.add("Us", KEY)
        for given, why in (
            (upload(csrf, "a", b"x" * 5001), "5,000 bytes"),
            (upload(csrf, "a", b""), "empty"),
            (upload(csrf, "a", b"x", channel="Them"), "no such private"),
            (upload(csrf, "a", b"x", node="nobody"), "not running"),
            ({"csrf": csrf, "node": "companion", "channel": "Us"}, "Choose a file"),
        ):
            status, reply = await post(client, "/files/offer", given)  # type: ignore[arg-type]
            assert status == 400 and why in reply["message"]
        assert console.snapshot()["files"]["list"] == []
        bad = upload("wrong", "a", b"x")
        assert (await client.post("/files/offer", data=bad)).status == 403
        assert (await client.post("/files/save", data={"id": "x"})).status == 403
        assert (await client.post("/files/run", data={"csrf": csrf})).status == 404
        client.session.cookie_jar.clear()
        assert (await client.post("/files/save", data={"csrf": csrf, "id": "x"})).status == 401

    run(tmp_path, body)


def test_no_running_companion(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        console = console_of(client)
        console.data.channels.add("Us", KEY)
        hear(console, Offer(b"12345678", 200, "a.bin"))
        for name in console.file_nodes():
            await console.act(name, "stop")
        row = console.snapshot()["files"]["list"][0]
        status, reply = await post(client, "/files/get", {"csrf": form["csrf"], "id": row["id"]})
        assert status == 409 and "companion that is running" in reply["message"]

    run(tmp_path, body)


async def home(client: Any) -> str:
    text: str = await (await client.get("/")).text()
    return text
