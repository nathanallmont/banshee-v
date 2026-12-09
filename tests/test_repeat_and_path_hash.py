"""AC16: Repeat Mode never moves a companion off the mesh. AC17: a preset's path hash size."""

from __future__ import annotations

import asyncio
import json
import struct
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from banshee_v.build import path_hash_mode
from banshee_v.companion_state import (
    PersistentCompanion,
    PersistentFrameServer,
    read_state,
    write_state,
)
from banshee_v.edits import edit_radio
from banshee_v.presets import PRESETS, load
from banshee_v.roles import CompanionRole
from banshee_v.settings import load_settings
from fake_radio import FakeRadio
from test_advert import AdvertRole
from test_control import started
from test_settings_keys import GOOD, write
from test_web_manage import post, run

RADIO = {
    "frequency": 869618000,
    "bandwidth": 62500,
    "spreading_factor": 8,
    "coding_rate": 8,
    "tx_power": 10,
}


def companion(tmp_path: Path, **kwargs: Any) -> PersistentCompanion:
    from openhop_core.protocol.identity import LocalIdentity

    return PersistentCompanion(
        FakeRadio(),
        LocalIdentity(),
        node_name="n",
        state_file=tmp_path / "c.json",
        radio_config=RADIO,
        **kwargs,
    )


def test_ac16_the_apps_repeat_mode_save_is_acknowledged_and_changes_nothing(
    tmp_path: Path,
) -> None:
    async def body() -> None:
        made = companion(tmp_path)
        server = PersistentFrameServer(made, "aa", port=0)
        answers: list[str] = []
        server._write_ok = lambda: answers.append("ok")
        server._write_err = lambda code: answers.append(f"err {code}")
        # What the MeshCore app sends for Repeat Mode: 869.495 MHz, BW 250, SF 11, CR 5, repeat on.
        frame = struct.pack("<II", 869495, 250000) + bytes([11, 5, 1])
        await server._cmd_set_radio_params(frame)
        assert answers == ["ok"]  # The app's save goes on to the name and position.
        prefs = made.prefs
        assert (prefs.frequency_hz, prefs.bandwidth_hz, prefs.spreading_factor) == (
            869618000,
            62500,
            8,
        )
        assert prefs.client_repeat == 0
        assert made.supports_client_repeat() is False
        made.set_client_repeat(1)
        assert prefs.client_repeat == 0

    asyncio.run(body())


def test_ac16_a_saved_repeat_setting_never_comes_back(tmp_path: Path) -> None:
    write_state(
        tmp_path / "c.json",
        {"prefs": {"client_repeat": 1}, "contacts": [], "channels": []},
    )

    async def body() -> None:
        assert companion(tmp_path).prefs.client_repeat == 0

    asyncio.run(body())


def entry(network: Any) -> dict[str, Any]:
    made = {
        "title": "Test",
        "frequency": "869.618",
        "bandwidth": "62.5",
        "spreading_factor": "8",
        "coding_rate": "8",
    }
    if network is not None:
        made["network_settings"] = network
    return made


@pytest.mark.parametrize(
    ("network", "size"),
    [(None, None), ({}, None), ({"path_hash_size": 1}, 1), ({"path_hash_size": 3}, 3)],
)
def test_ac17_a_presets_path_hash_size_is_read(network: Any, size: int | None) -> None:
    assert load(json.dumps({"entries": [entry(network)]}))["test"].path_hash_size == size


@pytest.mark.parametrize(
    "network", [{"path_hash_size": 0}, {"path_hash_size": 4}, {"path_hash_size": "2"}, [], 2]
)
def test_ac17_a_size_outside_1_to_3_leaves_the_preset_out(network: Any) -> None:
    assert load(json.dumps({"entries": [entry(network)]})) == {}


def test_ac17_the_bundled_list_carries_meshcores_sizes() -> None:
    assert PRESETS["hungary"].path_hash_size == 2
    assert PRESETS["canada"].path_hash_size == 3
    assert PRESETS["eu-uk-narrow"].path_hash_size is None


def test_ac17_a_new_companion_starts_with_the_presets_size_and_a_saved_one_keeps_its_own(
    tmp_path: Path,
) -> None:
    settings = load_settings(write(tmp_path, GOOD))
    assert path_hash_mode(replace(settings, preset="canada")) == 2
    assert path_hash_mode(replace(settings, preset="eu-uk-narrow")) is None
    assert path_hash_mode(replace(settings, preset="custom")) is None

    async def body() -> None:
        assert companion(tmp_path, path_hash_mode=2).prefs.path_hash_mode == 2
        assert companion(tmp_path).prefs.path_hash_mode == 0
        write_state(
            tmp_path / "c.json",
            {"prefs": {"path_hash_mode": 1}, "contacts": [], "channels": []},
        )
        assert companion(tmp_path, path_hash_mode=2).prefs.path_hash_mode == 1

    asyncio.run(body())


def test_ac17_the_role_card_shows_a_running_companions_size() -> None:
    role = CompanionRole(
        seed=bytes(32),
        node_name="n",
        bind="127.0.0.1",
        port=5000,
        state_file=Path("c.json"),
        radio_config=RADIO,
    )
    assert role.path_hash_size() is None  # Stopped.
    role._companion = SimpleNamespace(prefs=SimpleNamespace(path_hash_mode=2))
    assert role.path_hash_size() == 3


class PathRole(AdvertRole):
    """A running companion stand-in with a path hash size."""

    def __init__(self, size: int) -> None:
        super().__init__()
        self.size = size

    def path_hash_size(self) -> int:
        return self.size

    def set_prefs(self, prefs: dict[str, Any]) -> bool:
        self.size = prefs["path_hash_mode"] + 1
        return True


def state_mode(path: Path) -> int:
    state = read_state(path)
    assert state is not None
    return int(state["prefs"]["path_hash_mode"])


def preset(key: str) -> Any:
    return edit_radio(preset=key, custom=None, tx_power_dbm=10, receive_amplifier=False)


def test_ac17_saving_a_preset_sets_every_companion_not_already_at_its_size(
    tmp_path: Path,
) -> None:
    async def body() -> None:
        control, manager, _, _ = await started(tmp_path)
        second = control.settings.roles[1].state_file
        assert second is not None
        second.parent.mkdir(parents=True, exist_ok=True)
        write_state(second, {"prefs": {"path_hash_mode": 0}, "contacts": [], "channels": []})
        running = PathRole(size=1)
        manager._roles["companion"] = running

        said = await control.change_radio(control.version(), preset("hungary"), 2)
        assert said == (
            "Saved. The radio restarts with the new settings."
            " Path hash size 2 bytes per hop on companion, second."
        )
        assert running.size == 2  # Changed in place.
        assert state_mode(second) == 1  # A stopped companion: its file.

        said = await control.change_radio(control.version(), preset("hungary"), 2)
        assert "Path hash" not in said  # Already at the size: nothing changed.
        await manager.stop_all()

    asyncio.run(body())


def test_ac17_custom_settings_keep_each_companions_size(tmp_path: Path) -> None:
    async def body() -> None:
        control, manager, _, _ = await started(tmp_path)
        second = control.settings.roles[1].state_file
        assert second is not None
        second.parent.mkdir(parents=True, exist_ok=True)
        write_state(second, {"prefs": {"path_hash_mode": 2}, "contacts": [], "channels": []})
        said = await control.change_radio(control.version(), preset("eu-uk-narrow"), None)
        assert "Path hash" not in said
        assert state_mode(second) == 2
        await manager.stop_all()

    asyncio.run(body())


def test_ac17_the_radio_form_passes_the_presets_size(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        second = control.settings.roles[1].state_file
        second.parent.mkdir(parents=True, exist_ok=True)
        write_state(second, {"prefs": {"path_hash_mode": 0}, "contacts": [], "channels": []})
        radio = {"preset": "canada", "receive_amplifier": "off", "tx_power_dbm": "8"}
        status, reply = await post(client, "/radio", {**form, **radio})
        assert status == 200
        assert "Path hash size 3 bytes per hop on second." in reply["message"]
        assert state_mode(second) == 2

    run(tmp_path, body)
