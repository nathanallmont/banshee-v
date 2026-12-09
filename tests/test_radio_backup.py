"""Item 7: back up, verify and restore a MeshCore companion radio from banshee-v itself."""

from __future__ import annotations

import asyncio
import json
import socket
import struct
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from banshee_v import radio_backup
from banshee_v.companion_state import PersistentCompanion, PersistentFrameServer
from banshee_v.import_meshcore import import_backup
from banshee_v.radio_backup import Radio, RadioError, main, network_address, read_backup
from fake_radio import FakeRadio
from test_companion_state import backup as sample_backup
from test_companion_state import companion_role, state_path


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture
def companion(tmp_path: Path) -> Iterator[int]:
    """An openHop companion filled from a real-shaped backup, served on 127.0.0.1: its port."""
    from openhop_core.protocol.identity import LocalIdentity

    role = companion_role(tmp_path)
    import_backup(role, sample_backup())
    key = role.key_file.read_bytes()
    port = free_port()
    loop = asyncio.new_event_loop()
    ready, stop = threading.Event(), asyncio.Event()

    async def serve() -> None:
        made = PersistentCompanion(
            FakeRadio(),
            LocalIdentity(key),
            node_name="node",
            state_file=state_path(tmp_path),
            radio_config={
                "frequency": 869618000,
                "bandwidth": 62500,
                "spreading_factor": 8,
                "coding_rate": 8,
                "tx_power": 10,
            },
        )
        server = PersistentFrameServer(made, "c3", port=port, bind_address="127.0.0.1")
        await made.start()
        await server.start()
        ready.set()
        await stop.wait()
        await server.stop()
        await made.stop()

    thread = threading.Thread(target=loop.run_until_complete, args=(serve(),))
    thread.start()
    assert ready.wait(10)
    yield port
    loop.call_soon_threadsafe(stop.set)
    thread.join(10)
    loop.close()


def test_a_backup_over_the_network_holds_everything_and_verifies(
    tmp_path: Path, companion: int, capsys: Any
) -> None:
    target = f"127.0.0.1:{companion}"
    file = tmp_path / "out" / "radio.backup.json"
    file.parent.mkdir()
    assert main(["backup", target, str(file)]) == 0
    said = capsys.readouterr().out
    assert said.startswith("backup done: ")
    assert '"contacts": 2' in said and '"channels": 1' in said
    expected = sample_backup()
    assert expected["privateKey"] not in said  # Never a secret on screen.

    made = json.loads(file.read_text(encoding="utf-8"))
    for field in ("version", "privateKey", "publicKey", "name", "location", "other"):
        assert made[field] == expected[field], field
    assert made["channels"] == expected["channels"]
    assert {c["name"] for c in made["contacts"]} == {"Noble-6-Repeater", "Forerunner"}
    assert made["radio"] == {"freq": 869618, "bw": 62500, "sf": 8, "cr": 8, "txPower": 10}
    assert made["firmware"]["version"] > 0

    assert main(["verify", target, str(file)]) == 0
    assert "verify done" in capsys.readouterr().out
    # The backup fills a new companion, as banshee-v-import-meshcore would.
    assert import_backup(companion_role(tmp_path / "again"), made)["contacts"] == 2


def test_a_backup_never_replaces_a_file_and_restore_never_goes_over_the_network(
    tmp_path: Path, capsys: Any
) -> None:
    file = tmp_path / "radio.backup.json"
    file.write_text("{}", encoding="utf-8")
    assert main(["backup", "127.0.0.1:5000", str(file)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert main(["restore", "127.0.0.1:5000", str(file)]) == 1
    assert "radio on USB" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("target", "address"),
    [
        ("COM3", None),
        ("/dev/ttyACM0", None),
        ("/dev/cu.usbmodem1101", None),
        ("127.0.0.1:5000", ("127.0.0.1", 5000)),
        ("[::1]:5000", ("::1", 5000)),
    ],
)
def test_a_target_is_a_serial_port_or_a_network_address(
    target: str, address: tuple[str, int] | None
) -> None:
    assert network_address(target) == address


def write_backup(tmp_path: Path, **changes: Any) -> Path:
    data = {**sample_backup(), **changes}
    path = tmp_path / "radio.backup.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_a_damaged_or_too_strong_backup_is_refused_before_anything_is_sent(
    tmp_path: Path,
) -> None:
    strong = {"freq": 869618, "bw": 62500, "sf": 8, "cr": 8, "txPower": 22}
    with pytest.raises(ValueError, match="above 10"):
        read_backup(write_backup(tmp_path, radio=strong))
    with pytest.raises(ValueError, match="damaged"):
        read_backup(write_backup(tmp_path, radio={"freq": 869618}))
    (tmp_path / "radio.backup.json").write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be read"):
        read_backup(tmp_path / "radio.backup.json")


class ScriptedRadio:
    """A radio on USB that answers each command with OK (or ERR for one) and records them."""

    def __init__(self, refuse: int | None = None) -> None:
        self.frames: list[bytes] = []
        self._out = b""
        self._refuse = refuse

    def write(self, data: bytes) -> None:
        assert data[:1] == b"<"
        (size,) = struct.unpack_from("<H", data, 1)
        frame = data[3 : 3 + size]
        self.frames.append(frame)
        answer = bytes([1, 2]) if frame[0] == self._refuse else bytes([0])
        # A push first, as a real radio may send one at any time; it is skipped.
        self._out += b">" + struct.pack("<H", 2) + bytes([0x83, 0])
        self._out += b">" + struct.pack("<H", len(answer)) + answer

    def read(self, size: int) -> bytes:
        data, self._out = self._out[:size], self._out[size:]
        return data

    def close(self) -> None:
        pass


def test_restore_sends_the_whole_backup_then_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_backup(tmp_path)
    monkeypatch.setattr(radio_backup, "verify", lambda radio, p: {"verified": str(p)})
    stream = ScriptedRadio()
    assert radio_backup.restore(Radio(stream), path, save_wait_s=0) == {"verified": str(path)}
    sent = sample_backup()
    codes = [f[0] for f in stream.frames]
    assert codes == [24, 11, 12, 8, 14, 38, 32, 9, 9]
    assert stream.frames[0][1:] == bytes.fromhex(sent["privateKey"])
    assert stream.frames[1][1:] == struct.pack("<II", 869618, 62500) + bytes([8, 8])
    assert stream.frames[3][1:] == b"Banshee"
    assert stream.frames[6][1:2] == bytes([0]) and stream.frames[6][2:8] == b"Public"
    assert stream.frames[7][1:33] == bytes.fromhex("21" * 32)


def test_a_refused_step_is_named_and_stops_the_restore(tmp_path: Path) -> None:
    stream = ScriptedRadio(refuse=12)
    with pytest.raises(RadioError, match="set power"):
        radio_backup.restore(Radio(stream), write_backup(tmp_path), save_wait_s=0)
    assert [f[0] for f in stream.frames] == [24, 11, 12]


def test_a_radio_that_will_not_export_its_key_says_so(tmp_path: Path, capsys: Any) -> None:
    class NoExport(ScriptedRadio):
        def write(self, data: bytes) -> None:
            super().write(data)
            if data[3] == 23:
                self._out = b">" + struct.pack("<H", 1) + bytes([15])

    def scripted_info(radio: Radio) -> dict[str, Any]:
        return {"version": 9, "maxChannels": 0, "buildDate": "x", "model": "y"}

    def scripted_state(radio: Radio, channels: int) -> dict[str, Any]:
        return {k: v for k, v in sample_backup().items() if k not in ("privateKey", "version")}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(radio_backup, "device_info", scripted_info)
        patch.setattr(radio_backup, "read_radio", scripted_state)
        file = tmp_path / "b.json"
        assert main(["backup", "COM3", str(file)], opener=lambda _: NoExport()) == 1
    assert "key export switched off" in capsys.readouterr().err
    assert not file.exists()
