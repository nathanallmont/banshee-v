"""Faults a review of the radio, sending and nodes found, each kept from coming back."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from banshee_v import service
from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget
from banshee_v.classes import BULK, URGENT, classify
from banshee_v.control import Control
from banshee_v.echoes import EchoTracker
from banshee_v.listen import ListenRules
from banshee_v.presets import SPREADING_FACTORS
from banshee_v.roles import CompanionRole, RoleManager
from banshee_v.send_rules import room_server_rule
from banshee_v.switch import RadioSwitch, VirtualRadio
from fake_radio import FakeRadio
from test_roles import LORA, settle
from test_service import ServiceRadio, settings_for
from test_virtual_modem import free_port
from test_virtual_modem import setup as modem_setup


def switch_for(radio: FakeRadio, listen: ListenRules | None = None) -> RadioSwitch:
    budget = AirtimeBudget(total_fraction=0.10, window_s=3600.0, shares={"a": 0.04})
    return RadioSwitch(radio, budget, LORA, listen=listen)


async def until(true: Any) -> None:
    for _ in range(500):
        if true():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came true")


def test_a_radio_restart_gives_no_airtime_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[Control] = []
    budgets: list[AirtimeBudget] = []

    class Recorded(Control):
        def __init__(self, *args: Any) -> None:
            super().__init__(*args)
            made.append(self)

    class Budget(AirtimeBudget):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            budgets.append(self)

    monkeypatch.setattr(service, "Control", Recorded)
    monkeypatch.setattr(service, "AirtimeBudget", Budget)

    async def body() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            service.run_service(
                settings_for(tmp_path),
                radio_factory=lambda _: ServiceRadio(),
                stop=stop,
                settings_path=tmp_path / "s.toml",
            )
        )
        await until(lambda: made and made[0]._manager is not None)
        while budgets[0].request("companion", 0.5, klass=URGENT).allowed:
            pass
        used = budgets[0].used_s("companion")
        await made[0].restart_radio()
        await until(lambda: len(budgets) == 2 and made[0]._manager is not None)
        assert budgets[1].used_s("companion") >= used
        assert not budgets[1].request("companion", 0.5, klass=URGENT).allowed
        stop.set()
        await task

    asyncio.run(body())


@pytest.mark.parametrize("asked", [("restart", "restart"), ("stop", "start")])
def test_a_role_changed_twice_at_once_still_hears(asked: tuple[str, ...]) -> None:
    heard: list[bytes] = []

    class SlowToStop:
        async def run(self, radio: VirtualRadio) -> None:
            radio.set_rx_callback(lambda data, rssi=None, snr=None: heard.append(data))
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0.02)

    async def body() -> None:
        radio = FakeRadio()
        switch = switch_for(radio)
        manager = RoleManager(switch, {"a": SlowToStop()}, stale_after_s=600)
        await switch.start()
        await manager.start("a")
        await settle()
        await asyncio.gather(*(getattr(manager, what)("a") for what in asked))
        await settle()
        radio.hear(b"\x01hi")
        assert heard == [b"\x01hi"]
        assert (await manager.send_as("a", b"\x01hi")).sent
        await manager.stop_all()
        await switch.stop()

    asyncio.run(body())


def test_an_idle_connection_does_not_hold_up_a_virtual_modems_stop() -> None:
    async def body() -> None:
        _, switch, modem, port, _ = await modem_setup()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        await until(lambda: modem._open)
        await asyncio.wait_for(modem.stop(), 2)
        with pytest.raises(ConnectionError):
            if await reader.read(1) == b"":
                raise ConnectionError
        writer.close()
        await switch.stop()

    asyncio.run(body())


def test_a_contact_heard_with_no_phone_ever_connected_is_kept(tmp_path: Path) -> None:
    from openhop_core.protocol.identity import LocalIdentity
    from openhop_core.protocol.packet_builder import PacketBuilder

    port = free_port()

    def role() -> CompanionRole:
        return CompanionRole(
            seed=bytes(range(32)),
            node_name="node",
            bind="127.0.0.1",
            port=port,
            state_file=tmp_path / "c.json",
            radio_config={"frequency": 869_618_000},
        )

    async def body() -> None:
        radio = FakeRadio()
        switch = switch_for(radio)
        now = role()
        manager = RoleManager(switch, {"a": now}, stale_after_s=600)
        await switch.start()
        await manager.start("a")
        await until(lambda: now.listening)
        advert = PacketBuilder.create_advert(
            local_identity=LocalIdentity(bytes([9]) * 32),
            name="Friend",
            lat=0.0,
            lon=0.0,
            feature2=0,
            flags=0x81,
            route_type="flood",
        )
        radio.hear(bytes(advert.write_to()))
        await until(lambda: "Friend" in now.nodes_known().values())
        await settle()
        after = role()
        await manager.replace("a", after)
        await until(lambda: after.listening)
        assert "Friend" in after.nodes_known().values()
        await manager.stop_all()
        await switch.stop()

    asyncio.run(body())


@pytest.mark.parametrize("back", [False, True])
def test_a_stopped_roles_waiting_packet_is_not_sent(back: bool) -> None:
    class Channel(FakeRadio):
        busy = True

        async def perform_cad(self, timeout: float = 1.0) -> bool:
            await asyncio.sleep(0)
            return self.busy

    async def body() -> None:
        radio = Channel()
        switch = switch_for(radio, ListenRules(0.05, 0.01, 60))
        port = switch.attach("a")
        await switch.start()
        assert await port.send(b"\x12" + bytes(30)) is not None  # Held for a quiet channel.
        switch.detach("a")
        if back:
            port = switch.attach("a")
        radio.busy = False
        await asyncio.sleep(0.1)
        assert radio.sent == []
        if back:
            await port.send(b"\x12new")
            assert radio.sent == [b"\x12new"]
        await switch.stop()

    asyncio.run(body())


def flood(*path: int) -> bytes:
    from openhop_core.protocol.packet import Packet

    packet = Packet()
    packet.header = 5 << 2 | 1
    packet.payload, packet.payload_len = bytearray(21), 21
    packet.set_path(bytes(path), len(path))
    return bytes(packet.write_to())


def test_only_copies_of_our_own_relay_count_as_it_heard_repeated() -> None:
    echoes = EchoTracker()
    echoes.sent("repeater", flood(0x01, 0xAA))
    echoes.heard(flood(0x01, 0x55), -90, 5.0)  # It had it from the first repeater, not from us.
    echoes.heard(flood(0x01), -90, 5.0)
    assert echoes.snapshot("repeater")["echoed"] == 0
    echoes.heard(flood(0x01, 0xAA, 0x55), -90, 5.0)
    seen = echoes.snapshot("repeater")
    assert (seen["echoed"], [r["hash"] for r in seen["repeaters"]]) == (1, ["55"])


def test_an_extra_confirmation_is_treated_as_a_confirmation() -> None:
    from openhop_core.protocol.packet_builder import PacketBuilder

    extra = bytes(PacketBuilder.create_multi_ack(b"\1\2\3\4", 1).write_to())
    assert classify(extra) == URGENT
    assert room_server_rule(bytes(range(32)))(extra)
    other = bytearray(extra)
    other[extra.index(b"\1\2\3\4") - 1] = 0x12  # A part of something else.
    assert classify(bytes(other)) == BULK
    assert not room_server_rule(bytes(range(32)))(bytes(other))


def test_every_spreading_factor_offered_is_accepted() -> None:
    for sf in SPREADING_FACTORS:
        LoraSettings(sf, 62_500, 8, 16)
