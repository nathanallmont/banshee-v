"""Item 34 AC13: two whole banshee-v programs, run as the service is, and a radio near each."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from test_two_cells import (
    REPEATER_PYTHON,
    SETTINGS,
    TEMPLATE,
    Air,
    Person,
    make_key,
    pytestmark,
    wait,
)
from whole_site import framed, one_frame

from banshee_v import room_passwords
from test_site_link import link_port

__all__ = ["pytestmark"]
HERE = Path(__file__).parent


class FarRadio:
    """In an area's list of radios, the one of a program at the other end of a socket."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self.writer, self.rx_callback = writer, True

    def hear(self, data: bytes) -> None:
        self.writer.write(framed(data))


class Program:
    def __init__(self, folder: Path, cell: str, hub: int, link: int, airs: dict[str, Air]) -> None:
        self.folder, self.cell, self.airs = folder / cell, cell, airs
        self.radio: FarRadio | None = None
        (self.folder / "keys").mkdir(parents=True)
        template = TEMPLATE.read_text("utf-8").replace(
            "/var/lib/banshee-v/{{name}}", (self.folder / "data").as_posix()
        )
        (self.folder / "relay.yaml.template").write_text(template, "utf-8")
        python = REPEATER_PYTHON or sys.executable
        text = SETTINGS.format(port=link_port(), desk=link_port(), python=python)
        (self.folder / "s.toml").write_text(text, "utf-8")
        for name in ("relay", "relay-host", "desk"):
            make_key(self.folder / "keys" / f"{name}.key")
        passwords = self.folder / "keys" / "relay.passwords.json"
        room_passwords.save(passwords, "test-admin", "test-guest")
        script = str(HERE / "whole_site.py")
        self.command = [sys.executable, script, str(self.folder), cell, str(hub), str(link)]

        paths = [str(HERE.parents[1] / "src"), os.environ.get("PYTHONPATH", "")]
        self.env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, paths))}

    def start(self) -> None:
        (self.folder / "state.json").unlink(missing_ok=True)
        with (self.folder / "log.txt").open("ab") as log:
            self.process = subprocess.Popen(  # noqa: S603
                self.command, stdout=log, stderr=subprocess.STDOUT, env=self.env
            )

    async def stop(self) -> None:
        """Hangs up its radio, on which it stops as the service does and ends its repeater."""
        if self.radio is not None:
            self.radio.writer.close()
        await asyncio.to_thread(self.process.wait, 40)

    def state(self) -> dict[str, Any]:
        try:
            return dict(json.loads((self.folder / "state.json").read_text("utf-8")))
        except (OSError, ValueError):
            return {}

    def log(self) -> str:
        return (self.folder / "log.txt").read_text("utf-8", errors="replace")

    def says(self, name: str, text: str) -> None:
        (self.folder / name).write_text(text, "utf-8")

    async def connected(self, reader: asyncio.StreamReader, radio: FarRadio) -> None:
        self.radio, air = radio, self.airs[self.cell]
        air.radios.append(radio)  # type: ignore[arg-type]
        try:
            while True:
                air.spread(radio, await one_frame(reader))  # type: ignore[arg-type]
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            air.radios.remove(radio)  # type: ignore[arg-type]


def announced(at: Program) -> str | None:
    """When the other area's one announced node was sent there; None if none was."""
    nodes = at.state().get("areas", {}).get("there", {}).get("nodes", [])
    return next((node["announced"] for node in nodes if node["announced"]), None)


def test_ac13_two_programs_join_their_areas_and_one_restarts(tmp_path: Path) -> None:
    async def body() -> None:
        airs = {"a": Air(), "b": Air()}
        programs: dict[str, Program] = {}

        async def called(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            cell = (await one_frame(reader)).decode()
            await programs[cell].connected(reader, FarRadio(writer))

        hub = await asyncio.start_server(called, "127.0.0.1", 0)
        port, link = hub.sockets[0].getsockname()[1], link_port()
        for cell in "ab":
            programs[cell] = Program(tmp_path, cell, port, link, airs)
        a, b = programs["a"], programs["b"]
        bob, alice = (
            Person(tmp_path, "Bob", 0x21, airs["a"]),
            Person(tmp_path, "Alice", 0x32, airs["b"]),
        )

        async def exchange(frm: Person, to: Person, text: str) -> None:
            number = await frm.says(to, text)
            await wait(lambda: number in frm.confirmed, 30)
            assert to.read.count(text) == 1
            await asyncio.sleep(3)

        async def listed(*sites: Program) -> None:
            for person in (bob, alice):
                await person.role._companion.advertise(False)
            await wait(lambda: all(site.state().get("heard_there") for site in sites))

        people = (bob, alice)
        for program in (a, b):
            program.start()
        try:
            await asyncio.gather(*(person.start() for person in people))
            await bob.meets(alice)
            await alice.meets(bob)
            await wait(lambda: (a.folder / "offer.txt").exists())
            b.says("code.txt", (a.folder / "offer.txt").read_text("utf-8"))
            await wait(lambda: a.state().get("state") == b.state().get("state") == "up")
            assert a.state()["carries"] == b.state()["carries"] == "off"  # Until asked for.
            for program in (a, b):
                program.says("share.txt", "on")
            await wait(lambda: a.state().get("carries") == b.state().get("carries") == "on")
            await listed(a, b)
            await exchange(bob, alice, "first")
            await exchange(alice, bob, "and back")
            assert a.state()["areas"]["over"] == b.state()["areas"]["came"] > 0

            a.says("announce.new", alice.key.hex())
            (a.folder / "announce.new").replace(a.folder / "announce.txt")
            await wait(lambda: announced(a) is not None)

            await b.stop()
            assert b.process.returncode == 0
            (b.folder / "code.txt").unlink()
            (b.folder / "share.txt").unlink()  # Its own files have to bring it back.
            await wait(lambda: a.state().get("carries") == "waiting")
            b.start()
            await wait(lambda: a.state().get("carries") == b.state().get("carries") == "on")
            await asyncio.sleep(1.1)
            await listed(a, b)
            await exchange(bob, alice, "after a restart")
        except TimeoutError:
            for program in (a, b):
                print(program.cell, program.state(), program.log()[-3000:])
            raise
        finally:
            await asyncio.gather(*(program.stop() for program in (a, b)), return_exceptions=True)
            for program in (a, b):
                if program.process.poll() is None:
                    program.process.kill()
            hub.close()
            await asyncio.gather(*(person.stop() for person in people), return_exceptions=True)
        for program in (a, b):
            log = program.log()
            assert "after a restart" not in log and "and back" not in log
            assert "Traceback" not in log, log[-3000:]

    asyncio.run(body())
