"""The meshcore.js library works with banshee-v's companion."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
from pathlib import Path

import pytest
from openhop_core.protocol.constants import ADVERT_FLAG_IS_CHAT_NODE
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet_builder import PacketBuilder

from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget
from banshee_v.import_meshcore import import_backup
from banshee_v.keys import load_or_create_seed
from banshee_v.marker import MARK
from banshee_v.roles import CompanionRole, RoleManager
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_companion_state import backup, companion_role, state_path

CLIENT = Path(__file__).parent / "meshcore_js"
READY = shutil.which("node") is not None and (CLIENT / "node_modules").is_dir()
# CI sets this so a missing Node or library fails the job instead of skipping.
REQUIRED = os.environ.get("BANSHEE_REQUIRE_MESHCORE_JS") == "1"
pytestmark = pytest.mark.skipif(
    not READY and not REQUIRED, reason="needs Node and `npm ci` in tests/integration/meshcore_js"
)
RADIO = {"frequency": 869618000, "bandwidth": 62500, "spreading_factor": 8, "coding_rate": 8}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def test_meshcore_js_reads_node_info_contacts_channels_messages_adverts_and_packet_logs(
    tmp_path: Path,
) -> None:
    role = companion_role(tmp_path)
    import_backup(role, backup())
    port = free_port()
    # Item 12 (AC3): the heard advert carries the banshee-v marker and a location.
    stranger = LocalIdentity()
    visitor = PacketBuilder.create_advert(
        stranger, "Visitor", 51.5, -0.12, feature2=MARK, flags=ADVERT_FLAG_IS_CHAT_NODE
    ).write_to()

    async def body() -> dict[str, object]:
        radio = FakeRadio()
        lora = LoraSettings(
            spreading_factor=8, bandwidth_hz=62500, coding_rate=8, preamble_symbols=16
        )
        budget = AirtimeBudget(total_fraction=0.10, window_s=3600.0, shares={"c": 0.04})
        switch = RadioSwitch(radio, budget, lora)
        companion = CompanionRole(
            seed=load_or_create_seed(role.key_file),
            node_name="node",
            bind="127.0.0.1",
            port=port,
            state_file=state_path(tmp_path),
            radio_config={**RADIO, "tx_power": 10},
        )
        manager = RoleManager(switch, {"c": companion}, stale_after_s=600)
        await switch.start()
        await manager.start("c")
        for _ in range(100):
            if companion.listening:
                break
            await asyncio.sleep(0.02)
        client = await asyncio.create_subprocess_exec(
            "node",
            str(CLIENT / "client.mjs"),
            str(port),
            cwd=CLIENT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            assert client.stdout is not None
            first = await asyncio.wait_for(client.stdout.readline(), 30)
            assert first.strip() == b"ready", first
            radio.hear(visitor, rssi=-83, snr=-8.25)
            line = await asyncio.wait_for(client.stdout.readline(), 30)
            code = await asyncio.wait_for(client.wait(), 10)
            assert client.stderr is not None
            errors = (await client.stderr.read()).decode()
            assert code == 0, errors
            assert radio.sent == [], "the client only reads; nothing goes on air"
            result: dict[str, object] = json.loads(line)
            return result
        finally:
            if client.returncode is None:
                client.kill()
            await manager.stop_all()
            await switch.stop()

    seen = asyncio.run(body())
    assert seen["name"] == "Banshee"
    assert seen["publicKey"] == backup()["publicKey"]
    assert seen["radio"] == {"freq": 869618, "bw": 62500, "sf": 8, "cr": 8, "txPower": 10}
    assert seen["contactsBefore"] == ["Noble-6-Repeater", "Forerunner"]
    assert seen["channels"] == ["Public"]
    assert seen["push"] in {"advert", "new advert"}
    assert "Visitor" in seen["contactsAfter"]  # type: ignore[operator]
    assert seen["visitor"] == {
        "type": 1,  # A chat node.
        "lat": 51_500_000,
        "lon": -120_000,
        "publicKey": stranger.get_public_key().hex(),
    }
    # The raw packet with its signal, as MeshCore's firmware sends it.
    assert seen["rxLog"] == {"snr": -8.25, "rssi": -83, "bytes": len(visitor)}
