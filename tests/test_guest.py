"""Slice 3b-2: guests run as their own process on a virtual modem, under a send rule."""

from __future__ import annotations

import asyncio
import stat
import sys
from pathlib import Path

import pytest
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet_builder import PacketBuilder

from banshee_v.budget import AirtimeBudget
from banshee_v.guest import GuestRole, render_config
from banshee_v.roles import RoleManager
from banshee_v.send_rules import room_server_rule
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_virtual_modem import CONFIG, LORA, TOKEN, free_port, wait_for

ROOM = LocalIdentity(bytes(range(32)))
ROOM_KEY = ROOM.get_public_key()
OTHER = LocalIdentity(bytes(range(1, 33)))
SCRIPT = str(Path(__file__).parent / "guest_script.py")


def raw(header: int, payload: bytes) -> bytes:
    return bytes([header, 0x00]) + payload


def test_the_room_rule_allows_only_the_rooms_own_packets() -> None:
    allowed = room_server_rule(ROOM_KEY)
    assert allowed(PacketBuilder.create_self_advert(ROOM, "room").write_to())
    assert not allowed(PacketBuilder.create_self_advert(OTHER, "repeater").write_to())
    src = ROOM_KEY[0]
    other_src = (src + 1) % 256
    assert allowed(raw((0x02 << 2) | 1, bytes([0xAB, src]) + b"post"))
    assert not allowed(raw((0x02 << 2) | 1, bytes([0xAB, other_src]) + b"post"))
    assert allowed(raw((0x01 << 2) | 2, bytes([0xAB, src]) + b"reply"))
    assert allowed(raw((0x03 << 2) | 2, b"\x01\x02\x03\x04"))
    assert not allowed(raw((0x05 << 2) | 1, b"\x11channel-text"))
    assert not allowed(raw((0x00 << 2) | 1, bytes([0xAB, src]) + b"req"))
    assert not allowed(b"")
    assert not allowed(b"\x09")


def test_the_room_rule_needs_a_whole_key() -> None:
    with pytest.raises(ValueError):
        room_server_rule(b"\x01")


def test_config_is_rendered_private_and_complete(tmp_path: Path) -> None:
    template = tmp_path / "t.yaml"
    template.write_text("key: {{identity_key}}\nport: {{port}}\n", encoding="utf-8")
    out = tmp_path / "state" / "guest.yaml"
    render_config(template, out, {"identity_key": "ab", "port": "5055"})
    assert out.read_text(encoding="utf-8") == "key: ab\nport: 5055\n"
    if sys.platform != "win32":
        assert stat.S_IMODE(out.stat().st_mode) == 0o600
    template.write_text("x: {{unknown}}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="placeholder"):
        render_config(template, out, {})


def make(packet: bytes, then: str) -> tuple[FakeRadio, RadioSwitch, RoleManager, GuestRole]:
    radio = FakeRadio()
    budget = AirtimeBudget(total_fraction=0.10, window_s=3600.0, shares={"room": 0.04})
    switch = RadioSwitch(radio, budget, LORA)
    port = free_port()
    role = GuestRole(
        command=[sys.executable, SCRIPT, str(port), TOKEN, packet.hex(), then],
        config=CONFIG,
        token=TOKEN,
        port=port,
        tx_filter=room_server_rule(ROOM_KEY),
    )
    return radio, switch, RoleManager(switch, {"room": role}, stale_after_s=600), role


def test_a_guest_process_sends_through_the_switch_and_stops_with_its_role() -> None:
    advert = PacketBuilder.create_self_advert(ROOM, "room").write_to()

    async def body() -> None:
        radio, switch, manager, role = make(advert, "wait")
        await switch.start()
        await manager.start("room")
        # The fake radio records a send before the switch counts it, so wait for both.
        assert await wait_for(
            lambda: radio.sent == [advert] and manager.health()["room"]["packets_out"] == 1,
            timeout=20,
        )
        await manager.stop("room")
        assert role.modem is None
        await switch.stop()

    asyncio.run(body())


def test_a_guest_breaking_its_send_rule_sends_nothing() -> None:
    foreign = PacketBuilder.create_self_advert(OTHER, "repeater").write_to()

    async def body() -> None:
        radio, switch, manager, role = make(foreign, "wait")
        await switch.start()
        await manager.start("room")
        assert await wait_for(lambda: role.modem is not None and role.modem.refused == 1, 20)
        assert radio.sent == []
        await manager.stop_all()
        await switch.stop()

    asyncio.run(body())


def test_a_guest_that_exits_marks_its_role_crashed() -> None:
    advert = PacketBuilder.create_self_advert(ROOM, "room").write_to()

    async def body() -> None:
        _, switch, manager, _ = make(advert, "exit")
        await switch.start()
        await manager.start("room")
        assert await wait_for(lambda: manager.health()["room"]["state"] == "crashed", 20)
        await manager.stop_all()
        await switch.stop()

    asyncio.run(body())


def test_a_guest_runs_in_utf8_mode_whatever_the_hosts_locale() -> None:
    import sys

    from banshee_v.guest import guest_env

    env = guest_env()
    assert env["PYTHONUTF8"] == "1" and "PATH" in env

    async def body() -> bytes:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import sys, locale; print(sys.flags.utf8_mode, locale.getpreferredencoding(False))",
            env={**env, "LC_ALL": "C", "LANG": "C"},
            stdout=asyncio.subprocess.PIPE,
        )
        out, _ = await child.communicate()
        return out

    assert asyncio.run(body()).split() == [b"1", b"utf-8"]
