"""Slice 3a: roles managed like VMs, with health per role."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest

from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget
from banshee_v.roles import RoleManager
from banshee_v.switch import RadioSwitch, VirtualRadio
from fake_radio import FakeRadio

LORA = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class EchoRole:
    """Runs until cancelled; sends one packet on start; can be told to crash."""

    def __init__(self) -> None:
        self.crash = asyncio.Event()
        self.started = 0

    async def run(self, radio: VirtualRadio) -> None:
        self.started += 1
        radio.set_rx_callback(lambda data, rssi=None, snr=None: None)
        await radio.send(b"\x01hello")
        await self.crash.wait()
        raise RuntimeError("role bug")


async def settle() -> None:
    """Let every ready task run; fixed sleeps are too coarse on Windows timers."""
    for _ in range(200):
        await asyncio.sleep(0)


def run(test: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(test())


def setup(clock: Clock) -> tuple[FakeRadio, RadioSwitch, RoleManager, dict[str, EchoRole]]:
    radio = FakeRadio()
    budget = AirtimeBudget(
        total_fraction=0.10, window_s=3600.0, shares={"a": 0.04, "b": 0.04}, clock=clock
    )
    switch = RadioSwitch(radio, budget, LORA, clock=clock)
    roles = {"a": EchoRole(), "b": EchoRole()}
    manager = RoleManager(switch, roles, stale_after_s=600, clock=clock)
    return radio, switch, manager, roles


def test_roles_start_stop_and_restart_one_at_a_time() -> None:
    async def body() -> None:
        clock = Clock()
        _, switch, manager, roles = setup(clock)
        await switch.start()
        await manager.start("a")
        await manager.start("a")
        await settle()
        assert manager.health()["a"]["state"] == "running"
        assert manager.health()["b"]["state"] == "stopped"
        assert roles["a"].started == 1
        await manager.restart("a")
        await settle()
        assert roles["a"].started == 2
        await manager.stop("a")
        await manager.stop("a")
        assert manager.health()["a"]["state"] == "stopped"
        await switch.stop()

    run(body)


def test_a_crashed_role_is_marked_and_the_others_carry_on() -> None:
    async def body() -> None:
        clock = Clock()
        radio, switch, manager, roles = setup(clock)
        await switch.start()
        await manager.start_all()
        await settle()
        roles["a"].crash.set()
        await settle()
        health = manager.health()
        assert health["a"]["state"] == "crashed"
        assert health["b"]["state"] == "running"
        radio.hear(b"\x02x")
        # One loopback of a's first packet, then the one heard.
        assert manager.health()["b"]["packets_in"] == 2
        await manager.stop_all()
        await switch.stop()

    run(body)


def test_health_counts_packets_and_airtime_and_flags_stale() -> None:
    async def body() -> None:
        clock = Clock()
        radio, switch, manager, _ = setup(clock)
        await switch.start()
        await manager.start("a")
        await settle()
        radio.hear(b"\x02x")
        health = manager.health()["a"]
        assert health["packets_out"] == 1
        assert health["packets_in"] == 1
        assert health["airtime_s"] > 0
        assert health["stale"] is False
        clock.now += 601
        assert manager.health()["a"]["stale"] is True
        assert manager.health()["b"]["stale"] is False
        await manager.stop_all()
        await switch.stop()

    run(body)


def test_unknown_role_is_refused() -> None:
    async def body() -> None:
        _, _, manager, _ = setup(Clock())
        with pytest.raises(KeyError):
            await manager.start("c")

    run(body)


def test_first_public_key_bytes_must_be_unique() -> None:
    from banshee_v.roles import check_unique_first_bytes

    check_unique_first_bytes({"a": b"\x01" + bytes(31), "b": b"\x02" + bytes(31)})
    with pytest.raises(ValueError, match="first byte"):
        check_unique_first_bytes({"a": b"\x01" + bytes(31), "b": b"\x01" + b"\xff" * 31})


def test_the_companion_role_serves_meshcore_clients_on_localhost_only(tmp_path: Path) -> None:
    import socket

    from banshee_v.roles import CompanionRole

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    async def body() -> None:
        radio = FakeRadio()
        budget = AirtimeBudget(total_fraction=0.10, window_s=3600.0, shares={"c": 0.04})
        switch = RadioSwitch(radio, budget, LORA)
        role = CompanionRole(
            seed=bytes(range(32)),
            node_name="node",
            bind="127.0.0.1",
            port=port,
            state_file=tmp_path / "companion.json",
            radio_config={"frequency": 869618000},
        )
        manager = RoleManager(switch, {"c": role}, stale_after_s=600)
        await switch.start()
        await manager.start("c")
        for _ in range(50):
            await asyncio.sleep(0.02)
            if role.listening:
                break
        assert role.listening == ("127.0.0.1", port)
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
        await writer.wait_closed()
        assert manager.health()["c"]["state"] == "running"
        await manager.stop_all()
        await switch.stop()

    run(body)


def test_a_saved_location_is_what_the_running_companion_reports(tmp_path: Path) -> None:
    import socket

    from banshee_v.control import location_prefs
    from banshee_v.roles import CompanionRole

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    async def up(role: CompanionRole) -> None:
        for _ in range(100):
            if role.listening:
                return
            await asyncio.sleep(0.02)

    async def body() -> None:
        switch = RadioSwitch(
            FakeRadio(),
            AirtimeBudget(total_fraction=0.10, window_s=3600.0, shares={"c": 0.04}),
            LORA,
        )
        role = CompanionRole(
            seed=bytes(range(32)),
            node_name="node",
            bind="127.0.0.1",
            port=port,
            state_file=tmp_path / "companion.json",
            radio_config={"frequency": 869618000},
        )
        manager = RoleManager(switch, {"c": role}, stale_after_s=600)
        await switch.start()
        await manager.start("c")
        await up(role)
        assert role.location() is None
        assert role.set_prefs(location_prefs((51.5, -0.12)))
        assert role.location() == (51.5, -0.12)
        await manager.restart("c")
        await up(role)
        assert role.location() == (51.5, -0.12)  # Kept across a restart.
        assert role.set_prefs(location_prefs(None))
        assert role.location() is None
        await manager.stop_all()
        await switch.stop()

    run(body)
