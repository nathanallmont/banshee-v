"""Item 29: message text stays out of the log, and warnings reach the journal as warnings."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from banshee_v import logs
from banshee_v.logs import JournalFormatter
from test_app_role import FRIEND, Host, advert_of, run


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> Iterator[io.StringIO]:
    """The log as set_up makes it, with the test runner's own handlers out of the way."""
    out = io.StringIO()
    root = logging.getLogger()
    kept = root.handlers[:], root.level
    monkeypatch.setattr(sys, "stderr", out)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    root.handlers[:] = []
    logs.set_up()
    yield out
    root.handlers[:] = kept[0]
    root.setLevel(kept[1])
    for name in logs.PER_PACKET:
        logging.getLogger(name).setLevel(logging.NOTSET)


def test_ac1_ac5_no_message_text_and_no_line_per_packet(
    tmp_path: Path, written: io.StringIO
) -> None:
    async def body(h: Host) -> None:
        from openhop_core.protocol.packet_builder import PacketBuilder

        await h.meet()
        await h.call("POST", "/v1/channels", {"name": "#test"})
        ws = await h.events("messages", "channel:#test")
        logging.getLogger("banshee_v").info("from here")
        h.text("bot", "SECRETIN")
        assert (await ws.receive_json(timeout=5))["text"] == "SECRETIN"
        await h.call("POST", "/v1/messages", {"to": "Friend", "text": "SECRETOUT"})
        bot = h.apps["bot"]._companion
        assert bot is not None
        index = bot.channels.find_by_name("#test")
        channel = bot.channels.get(index)
        packet = PacketBuilder.create_group_datagram(
            "#test",
            FRIEND,
            "SECRETCHANNEL",
            "Friend",
            [{"name": "#test", "secret": channel.secret.hex()}],
        )
        h.radio.hear(packet.write_to())
        assert "SECRETCHANNEL" in (await ws.receive_json(timeout=5))["text"]
        await h.call("POST", "/v1/messages", {"channel": "#test", "text": "SECRETSENT"})
        h.radio.hear(advert_of(FRIEND, "Friend", int(time.time()) + 5))
        await asyncio.sleep(0.4)
        logging.getLogger("banshee_v").info("to here")

    run(tmp_path, body)
    assert "SECRET" not in written.getvalue()
    between = written.getvalue().split("from here\n")[1].split("msg=to here")[0]
    assert between == "level=INFO logger=banshee_v "


def test_ac5_openhops_warnings_are_kept(written: io.StringIO) -> None:
    logging.getLogger("Dispatcher").warning("radio gone")
    assert written.getvalue() == "level=WARNING logger=Dispatcher msg=radio gone\n"


@pytest.mark.parametrize(
    ("level", "mark"),
    [("DEBUG", 7), ("INFO", 6), ("WARNING", 4), ("ERROR", 3), ("CRITICAL", 2)],
)
def test_ac2_each_line_carries_its_level(level: str, mark: int) -> None:
    number = getattr(logging, level)
    record = logging.LogRecord("x", number, "", 0, "one\ntwo", None, None)
    lines = JournalFormatter(logs.FORMAT).format(record).splitlines()
    assert lines == [f"<{mark}>level={level} logger=x msg=one", f"<{mark}>two"]


def test_ac2_a_traceback_is_marked_whole() -> None:
    try:
        raise RuntimeError("gone\nfor good")
    except RuntimeError:
        record = logging.LogRecord("x", logging.ERROR, "", 0, "bad", None, sys.exc_info())
    lines = JournalFormatter(logs.FORMAT).format(record).splitlines()
    assert len(lines) > 4 and all(line.startswith("<3>") for line in lines)


CRASH = """
import os, sys
if sys.argv[1] == "journal":
    held = os.fstat(2)
    os.environ["JOURNAL_STREAM"] = f"{held.st_dev}:{held.st_ino}"
from banshee_v import logs
logs.set_up()
raise ValueError("bad settings")
"""


@pytest.mark.parametrize("where", ["journal", "terminal"])
def test_ac2_an_error_that_ends_the_service_is_one_too(where: str) -> None:
    source = str(Path(logs.__file__).parent.parent)
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", CRASH, where],
        env={**os.environ, "PYTHONPATH": source, "JOURNAL_STREAM": "1:1"},
        capture_output=True,
        text=True,
        check=False,
    )
    lines = done.stderr.splitlines()
    assert done.returncode == 1 and lines[-1].endswith("ValueError: bad settings")
    assert all(line.startswith("<2>") == (where == "journal") for line in lines)
