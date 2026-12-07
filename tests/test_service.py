"""Slice 3b-1: the service starts roles, feeds the watchdog only when healthy, stops cleanly."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

from banshee_v.service import build_radio, run_service, sd_notify, write_health
from banshee_v.settings import Settings, load_settings
from fake_radio import FakeRadio
from test_settings_keys import GOOD


class ServiceRadio(FakeRadio):
    def __init__(self) -> None:
        super().__init__()
        self.began = False
        self.cleaned = False
        self.healthy = True

    def begin(self) -> bool:
        self.began = True
        return True

    def check_radio_health(self) -> bool:
        return self.healthy

    def cleanup(self) -> None:
        self.cleaned = True


def settings_for(tmp_path: Path, interval: str = "0.05") -> Settings:
    text = GOOD.replace("health_interval_s = 30", f"health_interval_s = {interval}")
    text = text.replace('bind = "192.0.2.1"\n', "")
    path = tmp_path / "s.toml"
    path.write_text(text, encoding="utf-8")
    return load_settings(path)


def test_the_service_starts_roles_feeds_the_watchdog_and_stops_cleanly(tmp_path: Path) -> None:
    radio = ServiceRadio()
    notes: list[str] = []
    stop = asyncio.Event()

    async def body() -> None:
        task = asyncio.create_task(
            run_service(
                settings_for(tmp_path),
                radio_factory=lambda _: radio,
                stop=stop,
                notify=notes.append,
            )
        )
        for _ in range(200):
            await asyncio.sleep(0.01)
            if notes.count("WATCHDOG=1") >= 2:
                break
        health = json.loads((tmp_path / "run" / "health.json").read_text(encoding="utf-8"))
        assert health["modem"] == "ok"
        assert set(health["roles"]) == {"companion", "second"}
        assert health["roles"]["companion"]["state"] == "running"
        radio.healthy = False
        await asyncio.sleep(0.2)
        fed_while_sick = notes.count("WATCHDOG=1")
        await asyncio.sleep(0.2)
        assert notes.count("WATCHDOG=1") == fed_while_sick
        stop.set()
        await task

    asyncio.run(body())
    assert radio.began and radio.cleaned
    assert notes[0] == "READY=1"
    assert notes[-1] == "STOPPING=1"
    assert radio.rx_callback is None
    if sys.platform != "win32":
        assert (tmp_path / "keys" / "companion.key").stat().st_mode & 0o077 == 0


def test_a_modem_that_will_not_start_stops_the_service(tmp_path: Path) -> None:
    radio = ServiceRadio()
    radio.begin = lambda: False  # type: ignore[method-assign]

    async def body() -> None:
        with pytest.raises(RuntimeError, match="modem"):
            await run_service(
                settings_for(tmp_path),
                radio_factory=lambda _: radio,
                stop=asyncio.Event(),
                notify=lambda _: None,
            )

    asyncio.run(body())


def test_roles_sharing_a_first_key_byte_stop_the_start(tmp_path: Path) -> None:
    keys = tmp_path / "keys"
    keys.mkdir()
    for name in ("companion", "second"):
        path = keys / f"{name}.key"
        path.write_bytes(bytes(32))
        os.chmod(path, 0o600)

    async def body() -> None:
        with pytest.raises(ValueError, match="first byte"):
            await run_service(
                settings_for(tmp_path),
                radio_factory=lambda _: ServiceRadio(),
                stop=asyncio.Event(),
                notify=lambda _: None,
            )

    asyncio.run(body())


def test_health_is_written_atomically(tmp_path: Path) -> None:
    path = tmp_path / "run" / "health.json"
    write_health(path, {"a": 1})
    write_health(path, {"a": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 2}
    assert [p.name for p in path.parent.iterdir()] == ["health.json"]


def test_build_radio_uses_the_settings_exactly(tmp_path: Path) -> None:
    radio: Any = build_radio(settings_for(tmp_path))
    assert type(radio).__name__ == "USBLoRaRadio"
    assert radio.port == "/dev/ttyACM0"
    assert radio.frequency == 869_618_000
    assert radio.tx_power == 10
    assert (radio.spreading_factor, radio.bandwidth, radio.coding_rate) == (8, 62_500, 8)
    assert radio.preamble_length == 16


def test_sd_notify_is_silent_without_systemd(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    sd_notify("READY=1")


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX") or sys.platform == "win32", reason="POSIX only")
def test_sd_notify_sends_to_systemd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = str(tmp_path / "notify")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:  # type: ignore[attr-defined,unused-ignore]
        server.bind(path)
        monkeypatch.setenv("NOTIFY_SOCKET", path)
        sd_notify("WATCHDOG=1")
        assert server.recv(64) == b"WATCHDOG=1"
