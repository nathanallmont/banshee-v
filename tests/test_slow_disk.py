"""A memory card that holds a save up must not hold up the radio, and a freeze says where it was."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest

from banshee_v.companion_state import PersistentCompanion, read_state
from banshee_v.files import in_background, on_disk, write_atomic
from banshee_v.marker import MARK, MarkedNodes
from banshee_v.site_link import SiteLink
from fake_radio import FakeRadio
from test_marker import NODE, advert

LINK = {"way": "listen", "address": "h", "port": 5010, "secret": "ab" * 32}


class SlowCard:
    """Every flush waits until the card is let go."""

    def __init__(self) -> None:
        self.go, self.reached = threading.Event(), threading.Event()

    def fsync(self, _fd: int) -> None:
        self.reached.set()
        assert self.go.wait(20)


@pytest.fixture
def card(monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowCard]:
    slow = SlowCard()
    monkeypatch.setattr(os, "fsync", slow.fsync)
    yield slow
    slow.go.set()
    in_background(lambda: None).result(20)


async def reached(card: SlowCard) -> None:
    for _ in range(500):
        if card.reached.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("nothing was saved")


def run(card: SlowCard, body: Callable[[], Coroutine[Any, Any, None]]) -> None:
    """If a save were on the event loop, only this timer could end the wait, and too late."""
    late = threading.Timer(5, card.go.set)
    late.start()
    began = time.monotonic()
    try:
        asyncio.run(body())
    finally:
        late.cancel()
    assert time.monotonic() - began < 5


def companion(folder: Path) -> PersistentCompanion:
    from openhop_core.protocol.identity import LocalIdentity

    return PersistentCompanion(
        FakeRadio(), LocalIdentity(bytes(32)), node_name="node", state_file=folder / "c.json"
    )


def test_a_companions_save_leaves_the_rest_running(tmp_path: Path, card: SlowCard) -> None:
    async def body() -> None:
        one = companion(tmp_path)
        saving = asyncio.create_task(one.keep_saved(0.01))
        one.set_advert_name("Hill")
        await reached(card)
        assert not (tmp_path / "c.json").exists()  # Still held up, and we are here.
        saving.cancel()  # Stopped in the middle of a save: the change is not lost.
        await asyncio.sleep(0.05)
        card.go.set()
        with pytest.raises(asyncio.CancelledError):
            await saving
        state = read_state(tmp_path / "c.json")
        assert state is not None and state["prefs"]["node_name"] == "Hill"

    run(card, body)


def test_a_marked_node_heard_leaves_the_rest_running(tmp_path: Path, card: SlowCard) -> None:
    async def body() -> None:
        marked = MarkedNodes()
        marked.keep_in(tmp_path / "marked.json")
        marked.heard(advert(NODE, MARK), None, None)
        await reached(card)
        assert NODE.get_public_key() in marked
        card.go.set()
        await on_disk(lambda: None)
        assert json.loads((tmp_path / "marked.json").read_text("utf-8"))

    run(card, body)


def test_a_site_link_change_leaves_the_rest_running(tmp_path: Path, card: SlowCard) -> None:
    async def body() -> None:
        link = SiteLink(tmp_path, software="1.0")
        link._save(dict(LINK))
        link.share(True)
        waiting = asyncio.create_task(link.kept())
        await reached(card)
        assert not waiting.done()
        link.end()
        card.go.set()
        await waiting
        await link.kept()
        assert not (tmp_path / "site-link.json").exists()  # In the order they were made.

    run(card, body)


def test_a_refused_site_link_change_is_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def body() -> None:
        link = SiteLink(tmp_path, software="1.0")
        link._save(dict(LINK))
        await link.kept()

        def full(*_: Any, **__: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr("banshee_v.site_link.write_atomic", full)
        link.share(True)
        with pytest.raises(OSError, match="full"):
            await link.kept()
        assert link._saved == LINK
        assert "site link could not be saved: disk full" in caplog.text

    asyncio.run(body())


def test_a_refused_companion_save_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    tries: list[int] = []

    def fails_once(*args: Any, **more: Any) -> None:
        tries.append(1)
        if len(tries) == 1:
            raise OSError("disk full")
        write_atomic(*args, **more)

    monkeypatch.setattr("banshee_v.companion_state.write_atomic", fails_once)

    async def body() -> None:
        one = companion(tmp_path)
        saving = asyncio.create_task(one.keep_saved(0.01))
        one.set_advert_name("Hill")
        for _ in range(500):
            if (tmp_path / "c.json").exists():
                break
            await asyncio.sleep(0.01)
        saving.cancel()
        await asyncio.gather(saving, return_exceptions=True)
        assert (tmp_path / "c.json").exists()
        assert "companion state could not be saved: disk full" in caplog.text

    asyncio.run(body())


def test_a_frozen_banshee_v_says_where_when_it_is_aborted() -> None:
    script = """
import os, sys, threading, time
from banshee_v import service
async def stuck_right_here(*_, **__):
    threading.Timer(0.5, os.abort).start()
    time.sleep(30)
service.load_settings = lambda _path: None
service.run_service = stuck_right_here
sys.argv = ["banshee-v", "--settings", "none.toml"]
service.main()
"""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))},
    )
    assert done.returncode != 0
    assert "stuck_right_here" in done.stderr
