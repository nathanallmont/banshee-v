"""Backs up, verifies and restores a MeshCore companion radio; never transmits (backlog item 7).

A backup holds the radio's identity, settings, channels and contacts in the version 2 form that
`banshee-v-import-meshcore` reads, written to a new file only its owner can read. It reads a
radio on USB, or a companion over the network (one of banshee-v's, on 127.0.0.1:<port>).
Restore writes a backup onto a MeshCore radio on USB, such as a freshly flashed one, then checks
it; over the network it is refused, as it would retune the radio banshee-v shares.

    banshee-v-radio-backup backup|verify|restore <serial port | host:port> <backup file>
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import struct
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from banshee_v.import_meshcore import BACKUP_VERSION, check_backup
from banshee_v.presets import MAX_TX_POWER_DBM

TIMEOUT_S = 10.0
# MeshCore writes contact changes to flash 5 s after the last one; restore waits longer.
CONTACT_SAVE_WAIT_S = 7.0
APP_VERSION = 3
TO_RADIO, FROM_RADIO = b"<", b">"
PUSH = 0x80  # Codes from here up are pushes the radio sends unasked; a backup skips them.
NAME_BYTES = 32

CMD_APP_START, CMD_GET_CONTACTS, CMD_SET_ADVERT_NAME, CMD_ADD_UPDATE_CONTACT = 1, 4, 8, 9
CMD_SET_RADIO_PARAMS, CMD_SET_TX_POWER, CMD_SET_ADVERT_LATLON = 11, 12, 14
CMD_DEVICE_QUERY, CMD_EXPORT_PRIVATE_KEY, CMD_IMPORT_PRIVATE_KEY = 22, 23, 24
CMD_GET_CHANNEL, CMD_SET_CHANNEL, CMD_SET_OTHER_PARAMS = 31, 32, 38
RESP_OK, RESP_ERR, RESP_CONTACTS_START, RESP_CONTACT, RESP_END_OF_CONTACTS = 0, 1, 2, 3, 4
RESP_SELF_INFO, RESP_DEVICE_INFO, RESP_PRIVATE_KEY, RESP_DISABLED = 5, 13, 14, 15
RESP_CHANNEL_INFO = 18


class Stream(Protocol):
    def write(self, data: bytes) -> Any: ...
    def read(self, size: int) -> bytes: ...
    def close(self) -> None: ...


class SocketStream:
    """A TCP connection read like a serial port: read(n) waits for n bytes or the timeout."""

    def __init__(self, host: str, port: int, timeout_s: float) -> None:
        self._sock = socket.create_connection((host, port), timeout=timeout_s)

    def write(self, data: bytes) -> None:
        self._sock.sendall(data)

    def read(self, size: int) -> bytes:
        chunks = b""
        try:
            while len(chunks) < size:
                chunk = self._sock.recv(size - len(chunks))
                if not chunk:
                    break
                chunks += chunk
        except TimeoutError:
            pass
        return chunks

    def close(self) -> None:
        self._sock.close()


class RadioError(Exception):
    """The radio did not answer, refused, or answered something else."""


class Radio:
    """MeshCore's companion protocol over a stream: one command, then its answer."""

    def __init__(self, stream: Stream, timeout_s: float = TIMEOUT_S) -> None:
        self._stream = stream
        self._timeout_s = timeout_s

    def _read(self, size: int, what: str) -> bytes:
        data = self._stream.read(size)
        if len(data) < size:
            raise RadioError(f"no answer from the radio ({what})")
        return data

    def receive(self, what: str) -> bytes:
        """The next answer, skipping pushes and any stray bytes."""
        deadline = time.monotonic() + self._timeout_s
        while time.monotonic() < deadline:
            if self._read(1, what) != FROM_RADIO:
                continue
            (size,) = struct.unpack("<H", self._read(2, what))
            frame = self._read(size, what) if size else b""
            if frame and frame[0] < PUSH:
                return frame
        raise RadioError(f"no answer from the radio ({what})")

    def ask(self, frame: bytes, what: str) -> bytes:
        self._stream.write(TO_RADIO + struct.pack("<H", len(frame)) + frame)
        return self.receive(what)

    def expect(self, frame: bytes, code: int, what: str) -> bytes:
        answer = self.ask(frame, what)
        if answer[0] == RESP_DISABLED:
            raise RadioError(f"the radio has {what} switched off in its firmware")
        if answer[0] != code:
            raise RadioError(f"the radio refused: {what}")
        return answer[1:]

    def ok(self, frame: bytes, what: str) -> None:
        self.expect(frame, RESP_OK, what)


def _text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")


def _name(text: str) -> bytes:
    return text.encode("utf-8")[:NAME_BYTES].ljust(NAME_BYTES, b"\0")


def device_info(radio: Radio) -> dict[str, Any]:
    info = radio.expect(bytes([CMD_DEVICE_QUERY, APP_VERSION]), RESP_DEVICE_INFO, "read firmware")
    return {
        "version": info[0],
        "maxChannels": info[2] if len(info) > 2 else 0,
        "buildDate": _text(info[7:19]),
        "model": _text(info[19:59]),
    }


def read_radio(radio: Radio, max_channels: int) -> dict[str, Any]:
    """Everything the radio reports except its secret key, in the backup's form."""
    me = radio.expect(
        bytes([CMD_APP_START, APP_VERSION]) + bytes(6) + b"banshee-v",
        RESP_SELF_INFO,
        "read radio settings",
    )
    lat, lon = struct.unpack_from("<ii", me, 35)
    freq, bandwidth = struct.unpack_from("<II", me, 47)
    state: dict[str, Any] = {
        "name": _text(me[57:]),
        "publicKey": me[3:35].hex(),
        "radio": {
            "freq": freq,
            "bw": bandwidth,
            "sf": me[55],
            "cr": me[56],
            "txPower": struct.unpack_from("<b", me, 1)[0],
        },
        "location": {"lat": lat, "lon": lon},
        "other": {
            "manualAddContacts": me[46],
            "telemetry": me[45],
            "advertLocPolicy": me[44],
            "multiAcks": me[43],
        },
        "channels": [],
        "contacts": [],
    }
    for index in range(max_channels):
        answer = radio.ask(bytes([CMD_GET_CHANNEL, index]), "read channels")
        if answer[0] == RESP_ERR:
            break
        if answer[0] != RESP_CHANNEL_INFO:
            raise RadioError("the radio refused: read channels")
        name = _text(answer[2:34])
        if name:
            state["channels"].append(
                {"index": answer[1], "name": name, "secret": answer[34:50].hex()}
            )
    radio.expect(bytes([CMD_GET_CONTACTS]), RESP_CONTACTS_START, "read contacts")
    while True:
        answer = radio.receive("read contacts")
        if answer[0] == RESP_END_OF_CONTACTS:
            break
        if answer[0] != RESP_CONTACT:
            raise RadioError("the radio refused: read contacts")
        c = answer[1:]
        last, c_lat, c_lon = struct.unpack_from("<Iii", c, 131)
        state["contacts"].append(
            {
                "publicKey": c[0:32].hex(),
                "type": c[32],
                "flags": c[33],
                "outPathLen": c[34],
                "outPath": c[35:99].hex(),
                "name": _text(c[99:131]),
                "lastAdvert": last,
                "lat": c_lat,
                "lon": c_lon,
            }
        )
    return state


def summary(state: dict[str, Any]) -> dict[str, Any]:
    """What a run reports: never a secret."""
    return {
        "name": state["name"],
        "publicKeyStart": state["publicKey"][:8],
        "contacts": len(state["contacts"]),
        "channels": len(state["channels"]),
    }


def backup(radio: Radio, path: Path) -> dict[str, Any]:
    """Reads the radio and writes a new backup file only its owner can read."""
    info = device_info(radio)
    state = read_radio(radio, info["maxChannels"])
    key = radio.expect(bytes([CMD_EXPORT_PRIVATE_KEY]), RESP_PRIVATE_KEY, "key export")
    made = {
        "version": BACKUP_VERSION,
        "takenAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "firmware": {
            "version": info["version"],
            "buildDate": info["buildDate"],
            "model": info["model"],
        },
        "privateKey": key[:64].hex(),
        **state,
    }
    check_backup(made)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(made, indent=2, ensure_ascii=False) + "\n")
    return {**summary(state), "firmware": info["buildDate"]}


def read_backup(path: Path) -> dict[str, Any]:
    """The whole backup checked before anything is sent to a radio."""
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"the backup {path} cannot be read") from None
    check_backup(data)
    settings = data.get("radio")
    if not isinstance(settings, dict) or not all(
        isinstance(settings.get(k), int) for k in ("freq", "bw", "sf", "cr", "txPower")
    ):
        raise ValueError("the backup is damaged, incomplete or not version 2")
    if settings["txPower"] > MAX_TX_POWER_DBM:
        raise ValueError(
            f"the backup's power setting {settings['txPower']} is above {MAX_TX_POWER_DBM}"
        )
    result: dict[str, Any] = data
    return result


def differences(saved: dict[str, Any], now: dict[str, Any]) -> list[str]:
    """What differs, by name only (never values); contacts the radio learnt since are fine."""
    keys = {c["publicKey"] for c in now["contacts"]}
    missing = sum(1 for c in saved["contacts"] if c["publicKey"] not in keys)
    # The radio keeps its location as a double: a value may come back a millionth lower.
    near = all(abs(now["location"][k] - saved["location"][k]) <= 1 for k in ("lat", "lon"))
    found = [
        ("identity", now["publicKey"] != saved["publicKey"]),
        ("name", now["name"] != saved["name"]),
        ("radio settings", now["radio"] != saved["radio"]),
        ("location", not near),
        ("other settings", now["other"] != saved["other"]),
        ("channels", now["channels"] != saved["channels"]),
        (f"{missing} contacts missing", missing > 0),
    ]
    return [name for name, differs in found if differs]


def verify(radio: Radio, path: Path) -> dict[str, Any]:
    """Checks a radio against a backup, for after a restore or a power cycle."""
    saved = read_backup(path)
    now = read_radio(radio, device_info(radio)["maxChannels"])
    found = differences(saved, now)
    if found:
        raise RadioError(f"the radio does not match the backup: {', '.join(found)}")
    return summary(now)


def restore(radio: Radio, path: Path, save_wait_s: float = CONTACT_SAVE_WAIT_S) -> dict[str, Any]:
    """Puts a backup onto a radio on USB, lets it save to flash, then checks it matches."""
    b = read_backup(path)
    r, o, at = b["radio"], b["other"], b["location"]
    radio.ok(bytes([CMD_IMPORT_PRIVATE_KEY]) + bytes.fromhex(b["privateKey"]), "key import")
    radio.ok(
        bytes([CMD_SET_RADIO_PARAMS])
        + struct.pack("<II", r["freq"], r["bw"])
        + bytes([r["sf"], r["cr"]]),
        "set radio settings",
    )
    radio.ok(bytes([CMD_SET_TX_POWER]) + struct.pack("<b", r["txPower"]), "set power")
    radio.ok(bytes([CMD_SET_ADVERT_NAME]) + b["name"].encode("utf-8"), "set name")
    radio.ok(
        bytes([CMD_SET_ADVERT_LATLON]) + struct.pack("<ii", at["lat"], at["lon"]), "set location"
    )
    radio.ok(
        bytes(
            [
                CMD_SET_OTHER_PARAMS,
                o["manualAddContacts"],
                o["telemetry"],
                o["advertLocPolicy"],
                o["multiAcks"],
            ]
        ),
        "set other settings",
    )
    for c in b["channels"]:
        radio.ok(
            bytes([CMD_SET_CHANNEL, c["index"]]) + _name(c["name"]) + bytes.fromhex(c["secret"]),
            "set channel",
        )
    for c in b["contacts"]:
        radio.ok(
            bytes([CMD_ADD_UPDATE_CONTACT])
            + bytes.fromhex(c["publicKey"])
            + bytes([c["type"], c["flags"], c["outPathLen"]])
            + bytes.fromhex(c["outPath"])
            + _name(c["name"])
            + struct.pack("<Iii", c["lastAdvert"], c["lat"], c["lon"]),
            "add contact",
        )
    time.sleep(save_wait_s)
    return verify(radio, path)


def network_address(target: str) -> tuple[str, int] | None:
    """host:port for a companion over the network; None for a serial port (COM3, /dev/ttyACM0)."""
    host, sep, port = target.rpartition(":")
    if not sep or not host or not port.isdigit() or host.upper().startswith("COM"):
        return None
    return host.strip("[]"), int(port)


def open_stream(target: str, timeout_s: float = TIMEOUT_S) -> Stream:
    address = network_address(target)
    if address is not None:
        return SocketStream(*address, timeout_s)
    import serial  # type: ignore[import-untyped]

    stream: Stream = serial.Serial(target, 115200, timeout=timeout_s)
    return stream


ACTIONS: dict[str, Callable[[Radio, Path], dict[str, Any]]] = {
    "backup": backup,
    "verify": verify,
    "restore": restore,
}


def main(argv: list[str] | None = None, opener: Callable[[str], Stream] = open_stream) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=sorted(ACTIONS))
    parser.add_argument("target", help="serial port (COM3, /dev/ttyACM0) or host:port")
    parser.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    if args.action == "restore" and network_address(args.target) is not None:
        print(
            "restore failed: restore is for a radio on USB; it would retune the radio "
            "banshee-v shares (use banshee-v-import-meshcore to fill a companion)",
            file=sys.stderr,
        )
        return 1
    if args.action == "backup" and args.file.exists():
        print(f"backup failed: {args.file} already exists", file=sys.stderr)
        return 1
    try:
        stream = opener(args.target)
    except (OSError, ValueError) as err:
        print(f"{args.action} failed: cannot open {args.target}: {err}", file=sys.stderr)
        return 1
    try:
        result = ACTIONS[args.action](Radio(stream), args.file)
    except (OSError, ValueError, RadioError) as err:
        print(f"{args.action} failed: {err}", file=sys.stderr)
        return 1
    finally:
        stream.close()
    print(f"{args.action} done: {json.dumps(result, ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
