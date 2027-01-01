"""A role its owner switched off is still off after a restart; every other role starts."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from banshee_v import roles_off
from banshee_v.roles_off import RolesOff
from banshee_v.service import run_service
from banshee_v.settings import Settings, load_settings
from banshee_v.web.console import Console
from test_control import set_role
from test_service import ServiceRadio
from test_settings_keys import GOOD
from test_web_console import ADMIN, ANY, free_port

Body = Callable[[Console], Awaitable[None]]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    text = GOOD.replace('bind = "192.0.2.1"\n', "").replace(
        "health_interval_s = 30", "health_interval_s = 0.05"
    )
    for port in ("5000", "5001"):
        text = text.replace(f"port = {port}\n", f"port = {free_port()}\n")
    text += ADMIN.replace(ANY, "127.0.0.1").replace("8080", str(free_port()))
    path = tmp_path / "s.toml"
    path.write_text(text + f"https_port = {free_port()}\n", encoding="utf-8")
    return load_settings(path)


def run(settings: Settings, monkeypatch: pytest.MonkeyPatch, body: Body) -> None:
    """banshee-v from start to stop, with the body once its roles are up."""

    async def main() -> None:
        found: list[Console] = []

        async def admin(_: object, console: Console) -> list[object]:
            found.append(console)
            return []

        monkeypatch.setattr("banshee_v.service.start_admin", admin)
        stop = asyncio.Event()
        ready = asyncio.Event()
        task = asyncio.create_task(
            run_service(
                load_settings(settings_path(settings)),
                settings_path=settings_path(settings),
                stop=stop,
                radio_factory=lambda _: ServiceRadio(),
                notify=lambda note: ready.set() if note == "READY=1" else None,
            )
        )
        await asyncio.wait_for(ready.wait(), 20)
        await body(found[0])
        stop.set()
        await task

    asyncio.run(main())


def settings_path(settings: Settings) -> Path:
    assert settings.admin is not None
    return next(settings.admin.admin_file.parent.parent.glob("s.toml"))


def states(console: Console) -> dict[str, str]:
    return {name: role["state"] for name, role in console._manager_now().health().items()}


BOTH = {"companion": "running", "second": "running"}
ONE = BOTH | {"second": "stopped"}


def test_a_role_switched_off_stays_off_after_a_restart_until_switched_on(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def switch_off(console: Console) -> None:
        assert states(console) == BOTH
        await console.act("second", "stop")

    async def still_off_then_on(console: Console) -> None:
        assert states(console) == ONE
        await console.act("second", "start")

    async def on_again(console: Console) -> None:
        assert states(console) == BOTH

    for body in (switch_off, still_off_then_on, on_again):
        run(settings, monkeypatch, body)


def test_a_radio_restart_leaves_it_off_too(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(console: Console) -> None:
        await console.act("second", "stop")
        first = console._manager
        assert console.control is not None
        await console.control.restart_radio()
        for _ in range(200):
            await asyncio.sleep(0.05)
            if console._manager not in (None, first) and states(console)["companion"] == "running":
                break
        assert console._manager is not first and states(console) == ONE

    run(settings, monkeypatch, body)


def test_a_saved_change_to_a_role_that_is_off_leaves_it_off(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def change(console: Console) -> None:
        await console.act("second", "stop")
        control = console.control
        assert control is not None
        await control.change(control.version(), set_role("second", node_name="New"))
        assert states(console) == ONE

    async def still_off(console: Console) -> None:
        assert states(console) == ONE

    run(settings, monkeypatch, change)
    run(settings, monkeypatch, still_off)


def test_a_role_removed_is_forgotten_so_a_new_one_of_that_name_starts(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(console: Console) -> None:
        await console.act("second", "stop")
        control = console.control
        assert control is not None and "second" in console.roles_off
        await control.change(control.version(), lambda raw: raw["roles"].pop())
        assert "second" not in console.roles_off

    run(settings, monkeypatch, body)
    assert settings.roles_off_file is not None
    assert json.loads(settings.roles_off_file.read_text(encoding="utf-8")) == []


def test_a_role_gone_from_the_settings_is_forgotten(tmp_path: Path) -> None:
    file = tmp_path / "roles-off.json"
    file.write_text('["a", "gone"]', encoding="utf-8")
    off = RolesOff(file)
    asyncio.run(off.only(["a", "b"]))
    assert json.loads(file.read_text(encoding="utf-8")) == ["a"]


@pytest.mark.parametrize("text", ["{", '{"a": 1}', "[1]", '"room"'])
def test_a_damaged_file_starts_every_role_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, text: str
) -> None:
    file = tmp_path / "roles-off.json"
    file.write_text(text, encoding="utf-8")
    assert "room" not in RolesOff(file)
    assert "can't be read" in caplog.text


def test_a_disk_that_refuses_still_lets_a_role_be_switched_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*_: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(roles_off, "write_atomic", refuse)
    off = RolesOff(tmp_path / "roles-off.json")
    asyncio.run(off.note("room", off=True))
    assert "room" in off and "can't be saved" in caplog.text
