"""Dry run: openhop_repeater as the room-server guest on a test radio that never transmits."""

from __future__ import annotations

import asyncio
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

from banshee_v import room_passwords
from banshee_v.budget import AirtimeBudget
from banshee_v.build import build_roles
from banshee_v.roles import RoleManager
from banshee_v.settings import load_settings
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("repeater") is None or sys.platform == "win32",
    reason="needs openhop_repeater on Linux (the integration CI job installs it)",
)
TEMPLATE = Path(__file__).parents[2] / "deploy" / "room-server.example.yaml.template"


def test_the_room_server_guest_connects_and_sends_nothing_unasked(tmp_path: Path) -> None:
    template = TEMPLATE.read_text(encoding="utf-8").replace(
        "/var/lib/banshee-v/room", str(tmp_path / "room-data")
    )
    (tmp_path / "room.yaml.template").write_text(template, encoding="utf-8")
    command = f'["{sys.executable}", "-m", "repeater.main", "--config", "{{{{config_file}}}}"]'
    (tmp_path / "s.toml").write_text(
        f"""
[radio]
spreading_factor = 8
bandwidth_hz = 62500
coding_rate = 8
preamble_symbols = 16
frequency_hz = 869618000
tx_power_dbm = 10
[modem]
kind = "usb"
device = "unused"
[service]
health_file = "health.json"
health_interval_s = 5
[airtime]
total_fraction = 0.10
window_s = 3600
[health]
stale_after_s = 600
[[roles]]
name = "room"
kind = "guest"
share = 0.04
port = 5055
key_file = "keys/room.key"
host_key_file = "keys/room-host.key"
token_file = "keys/room.token"
command = {command}
config_template = "room.yaml.template"
config_file = "state/room.yaml"
send_rule = "room_server"
""",
        encoding="utf-8",
    )
    settings = load_settings(tmp_path / "s.toml")
    roles = build_roles(settings)
    (tmp_path / "keys").mkdir(exist_ok=True)
    room_passwords.save(tmp_path / "keys" / "room.passwords.json", "test-admin", "test-guest")

    async def body() -> None:
        radio = FakeRadio()
        budget = AirtimeBudget(total_fraction=0.10, window_s=3600.0, shares=settings.shares)
        switch = RadioSwitch(radio, budget, settings.lora)
        manager = RoleManager(switch, roles, stale_after_s=600)
        await switch.start()
        await manager.start("room")
        guest = roles["room"]
        for _ in range(600):
            await asyncio.sleep(0.1)
            modem = getattr(guest, "modem", None)
            if modem is not None and modem.ready:
                break
        assert getattr(guest, "modem", None) is not None and guest.modem.ready  # type: ignore[attr-defined]
        await asyncio.sleep(15)
        assert manager.health()["room"]["state"] == "running"
        # No repeater adverts, no early room advert (first is 12 h after start), nothing refused.
        assert radio.sent == []
        assert guest.modem.refused == 0  # type: ignore[attr-defined]
        await manager.stop_all()
        await switch.stop()

    asyncio.run(body())
    # Quiet metrics: the host's network history (sampled from the start, every 10 s) is never kept.
    with sqlite3.connect(tmp_path / "room-data" / "repeater.db") as db:
        assert db.execute("select count(*) from network_usage_batches").fetchone() == (0,)
        assert db.execute("select count(*) from noise_floor").fetchone() == (0,)
