"""Item 72: a companion keeps a MeshCore radio's identity, contacts, channels and settings."""

from __future__ import annotations

import asyncio
import copy
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from banshee_v.companion_state import PersistentCompanion, read_state, write_state
from banshee_v.import_meshcore import import_backup, main
from banshee_v.keys import load_or_create_seed, meshcore_private_key
from banshee_v.settings import RoleSettings
from fake_radio import FakeRadio


def run(body: Any) -> None:
    asyncio.run(body())


def meshcore_key() -> tuple[bytes, bytes]:
    """A MeshCore-form private key and its public key, as a real radio would export them."""
    from openhop_core.protocol.identity import LocalIdentity

    seed = bytes(range(1, 33))
    key = meshcore_private_key(seed)
    return key, LocalIdentity(key).get_public_key()


def backup() -> dict[str, Any]:
    """High Charity's radio backup, version 2, shaped like Banshee's on 2026-12-07."""
    key, public = meshcore_key()
    return {
        "version": 2,
        "takenAt": "2026-12-07T19:00:00Z",
        "firmware": {"version": 14, "buildDate": "03-Dec-2026", "model": "Heltec V4.3 OLED"},
        "privateKey": key.hex(),
        "name": "Banshee",
        "publicKey": public.hex(),
        "radio": {"freq": 869618, "bw": 62500, "sf": 8, "cr": 8, "txPower": 10},
        "location": {"lat": 51_123_456, "lon": -1_234_567},
        "other": {
            "manualAddContacts": 0,
            "telemetry": 0b100110,
            "advertLocPolicy": 0,
            "multiAcks": 1,
        },
        "channels": [{"index": 0, "name": "Public", "secret": "8b" * 16}],
        "contacts": [
            {
                "publicKey": "21" * 32,
                "type": 2,
                "flags": 1,
                "outPathLen": 3,
                "outPath": "aabbcc" + "00" * 61,
                "name": "Noble-6-Repeater",
                "lastAdvert": 1764870000,
                "lat": 51_000_000,
                "lon": -2_000_000,
            },
            {
                "publicKey": "42" * 32,
                "type": 1,
                "flags": 0,
                "outPathLen": 255,
                "outPath": "00" * 64,
                "name": "Forerunner",
                "lastAdvert": 1764880000,
                "lat": 0,
                "lon": 0,
            },
        ],
    }


def stdin_bytes(raw: bytes) -> io.TextIOWrapper:
    """Standard input as the command sees it: bytes under a text wrapper."""
    return io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")


def state_path(tmp_path: Path) -> Path:
    return tmp_path / "state" / "companion.json"


def companion_role(tmp_path: Path) -> RoleSettings:
    return RoleSettings(
        name="companion",
        kind="companion",
        share=0.04,
        key_file=tmp_path / "keys" / "companion.key",
        port=5000,
        node_name="node",
        state_file=state_path(tmp_path),
    )


def test_a_key_file_may_hold_a_meshcore_64_byte_key(tmp_path: Path) -> None:
    key, _ = meshcore_key()
    path = tmp_path / "k.key"
    path.write_bytes(key)
    path.chmod(0o600)
    assert load_or_create_seed(path) == key
    assert meshcore_private_key(key) == key
    path.write_bytes(key[:33])
    with pytest.raises(ValueError, match="64 for a MeshCore key"):
        load_or_create_seed(path)


def test_import_writes_the_key_and_state_and_shows_no_secret(tmp_path: Path) -> None:
    role = companion_role(tmp_path)
    data = backup()
    summary = import_backup(role, data)
    assert summary == {
        "role": "companion",
        "publicKeyStart": data["publicKey"][:8],
        "contacts": 2,
        "channels": 1,
    }
    assert role.key_file.read_bytes().hex() == data["privateKey"]
    state = read_state(state_path(tmp_path))
    assert state is not None
    assert state["prefs"]["node_name"] == "Banshee"
    assert state["prefs"]["latitude"] == pytest.approx(51.123456)
    assert (
        state["prefs"]["telemetry_mode_base"],
        state["prefs"]["telemetry_mode_location"],
        state["prefs"]["telemetry_mode_environment"],
    ) == (2, 1, 2)
    repeater, forerunner = state["contacts"]
    assert (repeater["out_path_len"], repeater["out_path"]) == (3, "aabbcc")
    assert (forerunner["out_path_len"], forerunner["out_path"]) == (-1, "")
    assert data["privateKey"] not in json.dumps(summary)
    if sys.platform != "win32":
        assert role.key_file.stat().st_mode & 0o077 == 0
        assert state_path(tmp_path).stat().st_mode & 0o077 == 0


def test_import_never_replaces_a_key_or_state_and_writes_nothing_then(tmp_path: Path) -> None:
    role = companion_role(tmp_path)
    state_path(tmp_path).parent.mkdir(parents=True)
    state_path(tmp_path).write_text("older", encoding="utf-8")
    with pytest.raises(FileExistsError):
        import_backup(role, backup())
    assert not role.key_file.exists()
    assert state_path(tmp_path).read_text(encoding="utf-8") == "older"


@pytest.mark.parametrize(
    "damage",
    [
        lambda b: b.update(version=1),
        lambda b: b.update(privateKey="00"),
        lambda b: b["location"].update(lat=91_000_000),
        lambda b: b["contacts"][0].update(outPath="zz"),
        lambda b: b["channels"][0].update(name=""),
        lambda b: b["other"].update(telemetry=256),
        lambda b: b.update(publicKey="ab" * 32),
    ],
)
def test_a_damaged_backup_or_wrong_key_writes_nothing(tmp_path: Path, damage: Any) -> None:
    role = companion_role(tmp_path)
    data = copy.deepcopy(backup())
    damage(data)
    with pytest.raises(ValueError):
        import_backup(role, data)
    assert not role.key_file.exists()
    assert not state_path(tmp_path).exists()


def test_the_import_command_reads_the_backup_from_standard_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_settings_keys import GOOD

    settings = tmp_path / "banshee-v.toml"
    settings.write_text(GOOD, encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", stdin_bytes(json.dumps(backup()).encode("utf-8")))
    assert main(["--settings", str(settings), "--role", "companion"]) == 0
    assert "import done" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", stdin_bytes(json.dumps(backup()).encode("utf-8")))
    assert main(["--settings", str(settings), "--role", "companion"]) == 1
    assert "already exists" in capsys.readouterr().err


def test_item_75_the_import_command_reads_utf8_whatever_the_locale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_settings_keys import GOOD

    settings = tmp_path / "banshee-v.toml"
    settings.write_text(GOOD, encoding="utf-8")
    data = {**backup(), "name": "Banshee⚡"}
    raw = io.BytesIO(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(raw, encoding="latin-1"))
    assert main(["--settings", str(settings), "--role", "companion"]) == 0
    state = json.loads(state_path(tmp_path).read_text(encoding="utf-8"))
    assert state["prefs"]["node_name"] == "Banshee⚡"


def test_a_companion_starts_from_its_state_and_keeps_changes_across_a_restart(
    tmp_path: Path,
) -> None:
    from openhop_core.companion.models import Channel
    from openhop_core.protocol.identity import LocalIdentity

    role = companion_role(tmp_path)
    import_backup(role, backup())
    state_file = state_path(tmp_path)
    key = role.key_file.read_bytes()

    async def body() -> None:
        first = PersistentCompanion(
            FakeRadio(), LocalIdentity(key), node_name="node", state_file=state_file
        )
        assert first.prefs.node_name == "Banshee"
        assert first.prefs.multi_acks == 1
        assert first.contacts.get_count() == 2
        assert first.channels.get(0).name == "Public"
        saving = asyncio.create_task(first.keep_saved(delay_s=0.01))
        first.channels.set(2, Channel("Ops", bytes(16)))
        first.mark_changed()
        await asyncio.sleep(0.1)
        first.set_advert_name("Banshee V")
        saving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await saving

        second = PersistentCompanion(
            FakeRadio(), LocalIdentity(key), node_name="node", state_file=state_file
        )
        assert second.prefs.node_name == "Banshee V"
        assert second.channels.get(2).name == "Ops"
        assert second.contacts.get_count() == 2
        assert second.get_public_key().hex() == backup()["publicKey"]

    run(body)


def test_a_damaged_state_file_stops_the_start(tmp_path: Path) -> None:
    from openhop_core.protocol.identity import LocalIdentity

    path = tmp_path / "companion.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be read"):
        PersistentCompanion(FakeRadio(), LocalIdentity(), node_name="n", state_file=path)
    write_state(path, {"prefs": {}, "contacts": {}, "channels": []})
    with pytest.raises(ValueError, match="no valid contacts"):
        PersistentCompanion(FakeRadio(), LocalIdentity(), node_name="n", state_file=path)


def test_a_companion_reports_banshee_v_radio_settings_and_cannot_retune_them(
    tmp_path: Path,
) -> None:
    from openhop_core.protocol.identity import LocalIdentity

    from banshee_v.service import radio_config
    from banshee_v.settings import load_settings
    from test_settings_keys import GOOD

    path = tmp_path / "banshee-v.toml"
    path.write_text(GOOD, encoding="utf-8")
    config = radio_config(load_settings(path))
    assert config == {
        "frequency": 869618000,
        "bandwidth": 62500,
        "spreading_factor": 8,
        "coding_rate": 8,
        "tx_power": 10,
    }

    async def body() -> None:
        companion = PersistentCompanion(
            FakeRadio(),
            LocalIdentity(),
            node_name="n",
            state_file=tmp_path / "c.json",
            radio_config=config,
        )
        prefs = companion.prefs
        assert (prefs.frequency_hz, prefs.bandwidth_hz, prefs.spreading_factor) == (
            869618000,
            62500,
            8,
        )
        assert (prefs.coding_rate, prefs.tx_power_dbm) == (8, 10)
        assert companion.set_radio_params(915000000, 250000, 10, 5) is False
        assert companion.set_tx_power(22) is False
        assert prefs.frequency_hz == 869618000
        assert prefs.tx_power_dbm == 10

    run(body)
