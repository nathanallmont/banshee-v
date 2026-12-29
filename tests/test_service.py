"""Slice 3b-1: the service starts roles, feeds the watchdog only when healthy, stops cleanly."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from banshee_v.data_link import DataLink
from banshee_v.envelope import TEST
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


class AmplifierRadio(ServiceRadio):
    """A modem with openHop's V4.3 receive-amplifier control."""

    def __init__(self, *, control: bool = True, sticks: bool = True) -> None:
        super().__init__()
        self.control = control
        self.sticks = sticks
        self.rx_gain = False
        self.set_while_listening: list[bool] = []

    def get_rf_caps(self) -> int:
        return 0xB if self.control else 0

    def supports_fem_rx_gain(self) -> bool:
        return self.control

    def set_fem_rx_gain(self, enabled: bool) -> bool:
        self.set_while_listening.append(self.rx_callback is not None)
        if self.sticks:
            self.rx_gain = enabled
        return True

    def get_fem_state(self) -> dict[str, bool | None]:
        return {"rx_gain": self.rx_gain, "tx_gain": None}


def amplifier_settings(tmp_path: Path, line: str) -> Settings:
    text = GOOD.replace("tx_power_dbm = 10\n", f"tx_power_dbm = 10\n{line}")
    text = text.replace('bind = "192.0.2.1"\n', "")
    path = tmp_path / "s.toml"
    path.write_text(text, encoding="utf-8")
    return load_settings(path)


def start_and_stop(settings: Settings, radio: ServiceRadio) -> None:
    async def body() -> None:
        stop = asyncio.Event()
        notes: list[str] = []
        task = asyncio.create_task(
            run_service(settings, radio_factory=lambda _: radio, stop=stop, notify=notes.append)
        )
        for _ in range(200):
            await asyncio.sleep(0.01)
            if "READY=1" in notes or task.done():
                break
        stop.set()
        await task

    asyncio.run(body())


def test_item_74_the_receive_amplifier_is_set_at_every_start_once_the_modem_listens(
    tmp_path: Path,
) -> None:
    radio = AmplifierRadio()
    start_and_stop(amplifier_settings(tmp_path, "receive_amplifier = true\n"), radio)
    assert radio.rx_gain is True
    assert radio.set_while_listening == [True]


def test_item_74_without_the_setting_the_amplifier_is_left_alone(tmp_path: Path) -> None:
    radio = AmplifierRadio()
    start_and_stop(settings_for(tmp_path), radio)
    assert radio.set_while_listening == []


def test_item_74_a_modem_without_amplifier_control_stops_the_start(tmp_path: Path) -> None:
    radio = AmplifierRadio(control=False)
    with pytest.raises(RuntimeError, match="receive amplifier"):
        start_and_stop(amplifier_settings(tmp_path, "receive_amplifier = true\n"), radio)
    assert radio.cleaned


def test_item_74_an_amplifier_that_does_not_take_the_setting_stops_the_start(
    tmp_path: Path,
) -> None:
    radio = AmplifierRadio(sticks=False)
    with pytest.raises(RuntimeError, match="receive amplifier"):
        start_and_stop(amplifier_settings(tmp_path, "receive_amplifier = true\n"), radio)


def test_item_74_the_amplifier_setting_must_be_true_or_false(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="receive_amplifier"):
        amplifier_settings(tmp_path, 'receive_amplifier = "on"\n')


def test_item_74_openhops_usb_modem_has_the_amplifier_calls_banshee_v_uses() -> None:
    from openhop_core.hardware.usb_radio import USBLoRaRadio

    for name in ("get_rf_caps", "supports_fem_rx_gain", "set_fem_rx_gain", "get_fem_state"):
        assert callable(getattr(USBLoRaRadio, name, None)), name


def test_a_saved_radio_change_restarts_the_radio_and_keeps_running(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from banshee_v import service
    from banshee_v.control import Control

    made: list[Any] = []

    class Recorded(Control):
        def __init__(self, *args: Any) -> None:
            super().__init__(*args)
            made.append(self)

    monkeypatch.setattr(service, "Control", Recorded)
    radios: list[ServiceRadio] = []

    def factory(settings: Settings) -> ServiceRadio:
        radios.append(ServiceRadio())
        return radios[-1]

    async def body() -> None:
        stop = asyncio.Event()
        settings = settings_for(tmp_path)
        task = asyncio.create_task(
            run_service(
                settings, radio_factory=factory, stop=stop, settings_path=tmp_path / "s.toml"
            )
        )
        for _ in range(100):
            await asyncio.sleep(0.01)
            if made and made[0]._manager is not None:
                break
        control = made[0]

        def power(raw: dict[str, Any]) -> None:
            raw["radio"]["tx_power_dbm"] = 5

        await control.change(control.version(), power)
        for _ in range(200):
            await asyncio.sleep(0.01)
            if len(radios) == 2 and control._manager is not None and not control.restart.is_set():
                break
        assert len(radios) == 2 and radios[0].cleaned and radios[1].began
        assert control.settings.tx_power_dbm == 5
        assert control._manager.running("companion")
        stop.set()
        await task
        assert radios[1].cleaned

    asyncio.run(body())


def test_a_new_role_gets_its_key_made_on_the_host(tmp_path: Path) -> None:
    from banshee_v.build import build_roles
    from banshee_v.edits import add_role
    from banshee_v.settings import check_settings

    settings = settings_for(tmp_path)
    file_text = (tmp_path / "s.toml").read_text(encoding="utf-8")
    raw = tomllib.loads(file_text)
    add_role(settings, "companion", "third", "Third", 5009, 0.01)(raw)
    grown = check_settings(raw, tmp_path)
    assert not grown.roles[-1].key_file.exists()
    build_roles(grown)
    assert grown.roles[-1].key_file.exists()


def test_the_service_hands_data_one_role_sends_to_the_others_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 20 AC13, through the service's own wiring."""
    links: list[DataLink] = []
    attach = DataLink.attach

    def attached(link: DataLink, *args: Any, **more: Any) -> None:
        attach(link, *args, **more)
        links.append(link)

    monkeypatch.setattr(DataLink, "attach", attached)
    got: list[bytes] = []
    stop = asyncio.Event()

    async def body() -> None:
        ready = asyncio.Event()
        task = asyncio.create_task(
            run_service(
                settings_for(tmp_path),
                radio_factory=lambda _: ServiceRadio(),
                stop=stop,
                notify=lambda note: ready.set() if note == "READY=1" else None,
            )
        )
        await asyncio.wait_for(ready.wait(), 10)
        links[0].on_message(lambda _, message, __: got.append(message.data), "second".__eq__)
        assert (await links[0].to_channel("companion", TEST, b"hi")).accepted
        stop.set()
        await task

    asyncio.run(body())
    assert got == [b"hi"]
