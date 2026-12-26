"""Item 21 AC12 and AC14: apps offer, fetch and receive files, with pieces lost on the way."""

from __future__ import annotations

import asyncio
import base64
import random
from pathlib import Path
from typing import Any

import pytest

from banshee_v import file_share
from banshee_v.file_share import FileShare
from test_app_role import Host, run

DATA = random.Random(21).randbytes(1500)  # noqa: S311 - 10 pieces, 3 spare.


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_share, "OWNER_DELAY_S", 0.0)
    monkeypatch.setattr(file_share, "GAP_TIMES", 0.0)


async def state(ws: Any, wanted: str) -> dict[str, Any]:
    async with asyncio.timeout(20):
        while True:
            event: dict[str, Any] = await ws.receive_json()
            if event["type"] == "file" and event["state"] == wanted:
                return event


def test_an_app_fetches_what_the_screen_offers_with_pieces_lost(tmp_path: Path) -> None:
    async def body(t: Host) -> None:
        t.data.channels.add("Family")
        console, lost = FileShare(t.data), []
        t.data.on_message(console.heard)
        task = asyncio.create_task(console.run())
        app = t.apps["bot"]._files
        assert app is not None
        heard = app._heard_piece

        def lossy(ref: str, file: Any, piece: Any) -> None:
            if piece.number in (0, 4, 7):
                lost.append(piece.number)
            else:
                heard(ref, file, piece)

        app._heard_piece = lossy  # type: ignore[method-assign]
        ws = await t.events("files")
        ref = console.offer("other", "Family", "map.webp", DATA)
        offered = await state(ws, "offered")
        assert (offered["id"], offered["name"], offered["size"]) == (ref, "map.webp", 1500)
        assert (await t.call("GET", f"/v1/files/{ref}"))[0] == 409
        assert (await t.call("POST", f"/v1/files/{ref}/get"))[0] == 200
        await state(ws, "ready")
        status, file = await t.call("GET", f"/v1/files/{ref}")
        assert status == 200 and file["name"] == "map.webp"
        assert base64.b64decode(file["data"]) == DATA and lost == [0, 4, 7]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(tmp_path, body, share=0.05, total=0.2)


def test_an_app_offers_lists_and_removes(tmp_path: Path) -> None:
    async def body(t: Host) -> None:
        t.data.channels.add("Family")
        console = FileShare(t.data)
        t.data.on_message(console.heard)
        offer = {"channel": "Family", "name": "a.txt", "data": base64.b64encode(b"hi").decode()}
        status, answer = await t.call("POST", "/v1/files", offer)
        assert status == 200
        async with asyncio.timeout(10):
            while not console.snapshot():
                await asyncio.sleep(0.01)
        assert console.snapshot()[0]["name"] == "a.txt"
        (file,) = (await t.call("GET", "/v1/files"))[1]["files"]
        assert (file["id"], file["state"], file["mine"]) == (answer["id"], "ready", True)
        assert (await t.call("DELETE", f"/v1/files/{answer['id']}"))[0] == 200
        assert (await t.call("GET", "/v1/files"))[1] == {"files": []}
        assert (await t.call("DELETE", f"/v1/files/{answer['id']}"))[0] == 404

    run(tmp_path, body)


def test_what_an_app_may_not_do(tmp_path: Path) -> None:
    async def body(t: Host) -> None:
        t.data.channels.add("Family")
        t.data.channels.add("Private")
        offer = {"channel": "Family", "name": "a", "data": "aGk="}
        for wrong in (
            {"channel": "Private"},
            {"channel": None},
            {"data": "!"},
            {"data": base64.b64encode(b"x" * 5001).decode()},
            {"name": 5},
        ):
            assert (await t.call("POST", "/v1/files", {**offer, **wrong}))[0] == 400
        assert (await t.call("POST", "/v1/files", offer, app="two"))[0] == 400
        raw = {"kind": "file", "channel": "Family", "data": "aGk="}
        assert (await t.call("POST", "/v1/data", raw))[0] == 400
        ws = await t.events()
        await ws.send_json({"subscribe": ["data:file"]})
        assert (await ws.receive_json())["type"] == "error"
        assert t.radio.sent == []

    run(tmp_path, body)
