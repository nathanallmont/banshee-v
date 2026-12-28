"""One whole banshee-v program for test_two_programs.py: its radio is a socket to the test.

Beside its settings it keeps state.json, what its link says of itself, and it does what the files
code.txt (join with this code), share.txt (on or off) and announce.txt (a node's key) say.
It ends when the test hangs up.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import struct
import sys
from pathlib import Path
from typing import Any

from banshee_v import service, site_link
from banshee_v.settings import load_settings


def framed(data: bytes) -> bytes:
    return struct.pack(">H", len(data)) + data


async def one_frame(reader: asyncio.StreamReader) -> bytes:
    (size,) = struct.unpack(">H", await reader.readexactly(2))
    return await reader.readexactly(size)


class SocketRadio:
    def __init__(self, cell: str, port: int, gone: asyncio.Event) -> None:
        self.cell, self.port, self.gone = cell, port, gone
        self.callback: Any = None
        self.hearing: asyncio.Task[None] | None = None

    def begin(self) -> bool:
        return True

    def set_rx_callback(self, callback: Any) -> None:
        self.callback = callback
        if callback is not None and self.hearing is None:
            self.hearing = asyncio.create_task(self.hear())

    def get_last_rssi(self) -> int:
        return -80

    def get_last_snr(self) -> float:
        return 8.0

    async def hear(self) -> None:
        try:
            reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
            self.writer.write(framed(self.cell.encode()))
            while True:
                data = await one_frame(reader)
                if self.callback is not None:
                    self.callback(data)
        except (OSError, asyncio.IncompleteReadError):
            self.gone.set()

    async def send(self, data: bytes) -> dict[str, Any]:
        self.writer.write(framed(data))
        await asyncio.sleep(0.05)
        return {}


async def follow(folder: Path, link: site_link.SiteLink, link_port: int, offers: bool) -> None:
    done = ""
    if offers and link.snapshot()["state"] == "off":
        code = await link.offer("127.0.0.1", link_port)
        (folder / "offer.txt").write_text(code, "utf-8")
    while True:
        given, share = folder / "code.txt", folder / "share.txt"
        if given.exists() and link.snapshot()["state"] == "off":
            link.join(given.read_text("utf-8"))
        if share.exists() and (wish := share.read_text("utf-8")) and wish != done:
            link.share(wish == "on")
            done = wish
        if (pick := folder / "announce.txt").exists():
            link.announce(pick.read_text("utf-8"), True)
            pick.unlink()
        (folder / "state.new").write_text(json.dumps(link.snapshot()), "utf-8")
        with contextlib.suppress(PermissionError):  # Windows, while the test reads it.
            (folder / "state.new").replace(folder / "state.json")
        await asyncio.sleep(0.2)


async def main(folder: Path, cell: str, hub: int, link_port: int) -> None:
    logging.basicConfig(level=logging.DEBUG)
    site_link.TICK_S = 0.5
    links: list[site_link.SiteLink] = []

    class Kept(site_link.SiteLink):
        def __init__(self, *args: Any, **more: Any) -> None:
            super().__init__(*args, **more)
            links.append(self)

    vars(service)["SiteLink"] = Kept
    gone = asyncio.Event()

    async def when_made() -> None:
        while not links:
            await asyncio.sleep(0.05)
        await asyncio.sleep(1)
        await follow(folder, links[0], link_port, offers=cell == "a")

    following = asyncio.create_task(when_made())
    settings = folder / "s.toml"
    await service.run_service(
        load_settings(settings),
        stop=gone,
        settings_path=settings,
        radio_factory=lambda _settings: SocketRadio(cell, hub, gone),
    )
    following.cancel()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])))
