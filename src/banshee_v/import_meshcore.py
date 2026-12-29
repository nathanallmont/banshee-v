"""Moves a MeshCore radio's identity, contacts, channels and settings into a companion role, once.

Reads a radio backup (version 2 JSON) from standard input, so the backup never lands on
this machine's disk. Writes the role's key file and state file; refuses if either exists. The
admin screen exports a role in the same form (AC6) and imports one into a new companion (AC7).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from banshee_v.companion_state import write_state
from banshee_v.keys import MESHCORE_KEY_BYTES, RESERVED_FIRST_BYTES, write_key_file
from banshee_v.settings import RoleSettings, load_settings

BACKUP_VERSION = 2
UNKNOWN_PATH = 0xFF
I32 = 2**31


def _hex(value: Any, size: int) -> bool:
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{size * 2}}}", value) is not None


def _int(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _check(backup: Any) -> None:
    """Checks the whole backup first, so a damaged one changes nothing."""
    ok = (
        isinstance(backup, dict)
        and backup.get("version") == BACKUP_VERSION
        and _hex(backup.get("privateKey"), MESHCORE_KEY_BYTES)
        and _hex(backup.get("publicKey"), 32)
        and isinstance(backup.get("name"), str)
        and bool(backup["name"])
        and _int(backup.get("location", {}).get("lat"), -90_000_000, 90_000_000)
        and _int(backup.get("location", {}).get("lon"), -180_000_000, 180_000_000)
        and all(
            _int(backup.get("other", {}).get(k), 0, 255)
            for k in ("manualAddContacts", "telemetry", "advertLocPolicy", "multiAcks")
        )
        and isinstance(backup.get("channels"), list)
        and all(
            isinstance(c, dict)
            and _int(c.get("index"), 0, 255)
            and isinstance(c.get("name"), str)
            and bool(c["name"])
            and (_hex(c.get("secret"), 16) or _hex(c.get("secret"), 32))
            for c in backup["channels"]
        )
        and isinstance(backup.get("contacts"), list)
        and all(
            isinstance(c, dict)
            and _hex(c.get("publicKey"), 32)
            and all(_int(c.get(k), 0, 255) for k in ("type", "flags", "outPathLen"))
            and _hex(c.get("outPath"), 64)
            and isinstance(c.get("name"), str)
            and _int(c.get("lastAdvert"), 0, 2**32 - 1)
            and all(_int(c.get(k), -I32, I32 - 1) for k in ("lat", "lon"))
            for c in backup["contacts"]
        )
    )
    if not ok:
        raise ValueError("the backup is damaged, incomplete or not version 2")


def companion_state(backup: dict[str, Any]) -> dict[str, Any]:
    """The backup in the companion state file's form, as openHop's add-contact command reads it."""
    from openhop_core.protocol.packet_utils import PathUtils

    other, location = backup["other"], backup["location"]
    telemetry = other["telemetry"]
    contacts = []
    now = int(time.time())
    for c in backup["contacts"]:
        length = c["outPathLen"]
        known = length != UNKNOWN_PATH
        path = bytes.fromhex(c["outPath"])[: PathUtils.get_path_byte_len(length) if known else 0]
        contacts.append(
            {
                "public_key": c["publicKey"],
                "name": c["name"],
                "adv_type": c["type"],
                "flags": c["flags"],
                "out_path_len": length if known else -1,
                "out_path": path.hex(),
                "last_advert_timestamp": c["lastAdvert"],
                "lastmod": now,
                "gps_lat": c["lat"] / 1e6,
                "gps_lon": c["lon"] / 1e6,
            }
        )
    return {
        "prefs": {
            "node_name": backup["name"],
            "latitude": location["lat"] / 1e6,
            "longitude": location["lon"] / 1e6,
            "advert_loc_policy": other["advertLocPolicy"],
            "multi_acks": other["multiAcks"],
            "telemetry_mode_base": telemetry & 0x03,
            "telemetry_mode_location": (telemetry >> 2) & 0x03,
            "telemetry_mode_environment": (telemetry >> 4) & 0x03,
            "manual_add_contacts": other["manualAddContacts"],
        },
        "contacts": contacts,
        "channels": [
            {"index": c["index"], "name": c["name"], "secret": c["secret"]}
            for c in backup["channels"]
        ],
    }


def _short(secret: str) -> str:
    """A channel's key as MeshCore's 16 bytes: openHop fills one set in the app up to 32."""
    return secret[:32] if not secret[32:].strip("0") else secret


def export_backup(key: bytes, state: dict[str, Any]) -> dict[str, Any]:
    """A role's identity and companion state as a version 2 backup: the inverse of the import."""
    from openhop_core.protocol.identity import LocalIdentity

    from banshee_v.keys import meshcore_private_key

    prefs = state["prefs"]
    telemetry = (
        (prefs.get("telemetry_mode_base", 0) & 0x03)
        | (prefs.get("telemetry_mode_location", 0) & 0x03) << 2
        | (prefs.get("telemetry_mode_environment", 0) & 0x03) << 4
    )
    contacts = []
    for c in state["contacts"]:
        length = c.get("out_path_len", -1)
        path = bytes.fromhex(c.get("out_path", ""))
        contacts.append(
            {
                "publicKey": c["public_key"],
                "type": c.get("adv_type", 0),
                "flags": c.get("flags", 0),
                "outPathLen": UNKNOWN_PATH if length < 0 else length,
                "outPath": path.ljust(64, bytes(1))[:64].hex(),
                "name": c.get("name", ""),
                "lastAdvert": c.get("last_advert_timestamp", 0),
                "lat": round(c.get("gps_lat", 0.0) * 1e6),
                "lon": round(c.get("gps_lon", 0.0) * 1e6),
            }
        )
    backup = {
        "version": BACKUP_VERSION,
        "privateKey": meshcore_private_key(key).hex(),
        "publicKey": LocalIdentity(key).get_public_key().hex(),
        "name": prefs.get("node_name", ""),
        "location": {
            "lat": round(prefs.get("latitude", 0.0) * 1e6),
            "lon": round(prefs.get("longitude", 0.0) * 1e6),
        },
        "other": {
            "manualAddContacts": prefs.get("manual_add_contacts", 0),
            "telemetry": telemetry,
            "advertLocPolicy": prefs.get("advert_loc_policy", 0),
            "multiAcks": prefs.get("multi_acks", 0),
        },
        # A channel deleted in the app is left with no name.
        "channels": [{**c, "secret": _short(c["secret"])} for c in state["channels"] if c["name"]],
        "contacts": contacts,
    }
    _check(backup)
    return backup


def import_backup(role: RoleSettings, backup: Any) -> dict[str, Any]:
    """Checks everything, then writes the key and state files; the summary holds no secret."""
    from openhop_core.protocol.identity import LocalIdentity

    if role.kind != "companion" or role.state_file is None:
        raise ValueError(f"role {role.name} is not a companion")
    _check(backup)
    key = bytes.fromhex(backup["privateKey"])
    public = LocalIdentity(key).get_public_key()
    if public.hex() != backup["publicKey"]:
        raise ValueError("the backup's private key does not give its public key")
    if public[0] in RESERVED_FIRST_BYTES:
        raise ValueError("the backup's public key starts with a byte MeshCore refuses")
    for path in (role.key_file, role.state_file):
        if path.exists():
            raise FileExistsError(f"{path} already exists; nothing was written")
    state = companion_state(backup)
    write_key_file(role.key_file, key)
    try:
        write_state(role.state_file, state, exclusive=True)
    except BaseException:
        role.key_file.unlink()  # Both or neither.
        raise
    return {
        "role": role.name,
        "publicKeyStart": public.hex()[:8],
        "contacts": len(state["contacts"]),
        "channels": len(state["channels"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--role", required=True)
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.settings)
        role = next((r for r in settings.roles if r.name == args.role), None)
        if role is None:
            raise ValueError(f"no role named {args.role}")
        # The backup is UTF-8 JSON whatever the locale says (the Pi's en_GB is Latin-1).
        backup = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        summary = import_backup(role, backup)
    except (OSError, ValueError) as err:  # UnicodeDecodeError is a ValueError
        print(f"import failed: {err}", file=sys.stderr)
        return 1
    print(f"import done: {json.dumps(summary)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
