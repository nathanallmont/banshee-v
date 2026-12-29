"""Each role's identity belongs to the user (AC6, AC7): export, import, and backups.

Exports are logged without the key; nothing here is cached or kept. A replaced key file is moved
aside, never deleted, so an import can be undone by hand.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from banshee_v.companion_state import read_state
from banshee_v.edits import add_role, files_kept
from banshee_v.import_meshcore import export_backup, import_backup
from banshee_v.keys import (
    MESHCORE_KEY_BYTES,
    RESERVED_FIRST_BYTES,
    SEED_BYTES,
    meshcore_private_key,
    write_key_file,
)
from banshee_v.settings import RoleSettings, check_settings

if TYPE_CHECKING:
    from banshee_v.control import Control

log = logging.getLogger(__name__)


def _spec(control: Control, name: str) -> RoleSettings:
    spec = next((r for r in control.settings.roles if r.name == name), None)
    if spec is None:
        raise KeyError(name)
    return spec


def _read_key(path: Path) -> bytes:
    key = path.read_bytes()
    if len(key) not in (SEED_BYTES, MESHCORE_KEY_BYTES):
        raise ValueError(f"key file {path.name} is not a key")
    return key


def parse_key(text: str) -> bytes:
    """A private key typed or pasted: MeshCore's 64 bytes, or a 32-byte seed, as hex."""
    from openhop_core.protocol.identity import LocalIdentity

    cleaned = re.sub(r"\s+", "", text).lower()
    if not re.fullmatch(
        f"[0-9a-f]{{{SEED_BYTES * 2}}}|[0-9a-f]{{{MESHCORE_KEY_BYTES * 2}}}", cleaned
    ):
        raise ValueError(f"private key must be {MESHCORE_KEY_BYTES * 2} hex characters")
    key = bytes.fromhex(cleaned)
    if LocalIdentity(key).get_public_key()[0] in RESERVED_FIRST_BYTES:
        raise ValueError("private key gives a public key MeshCore refuses")
    return key


def export_key(control: Control, name: str, remote: str) -> str:
    """The role's private key in MeshCore's 64-byte form, as hex."""
    key = meshcore_private_key(_read_key(_spec(control, name).key_file))
    log.warning("admin exported the private key of %s from %s", name, remote)
    return key.hex()


def export_role_backup(control: Control, name: str, remote: str) -> dict[str, Any]:
    """Identity, contacts, channels and name, live if the companion is running."""
    spec = _spec(control, name)
    if spec.kind != "companion" or spec.state_file is None:
        raise ValueError("a full backup is for companions; export the key instead")
    role = control.role(name)
    state = getattr(role, "state", lambda: None)() or read_state(spec.state_file)
    if state is None:
        state = {"prefs": {"node_name": spec.node_name}, "contacts": [], "channels": []}
    backup = export_backup(_read_key(spec.key_file), state)
    log.warning("admin exported the backup of %s from %s", name, remote)
    return backup


def _unused(name: str) -> Path:
    """The name, numbered if it is taken: a rename would replace what is there."""
    names = itertools.chain([name], (f"{name}-{n}" for n in itertools.count(2)))
    return next(path for path in map(Path, names) if not path.exists())


async def import_key(control: Control, name: str, text: str) -> str:
    """Give a role a new identity; the old key file is moved aside, not deleted."""
    key = parse_key(text)
    spec = _spec(control, name)
    aside = spec.key_file

    def swap(manager_running: bool) -> None:
        nonlocal aside
        aside = _unused(f"{spec.key_file}.replaced-{int(time.time())}")
        spec.key_file.rename(aside)
        try:
            write_key_file(spec.key_file, key)
            control.vet(control.settings)
        except BaseException:
            spec.key_file.unlink(missing_ok=True)
            aside.rename(spec.key_file)
            raise

    await control.rebuild_role(name, swap)
    log.warning("admin imported a private key into %s; the old key is %s", name, aside.name)
    return f"Key imported; {name} restarted. The old key file is kept as {aside.name}."


async def import_companion(
    control: Control, version: str, name: str, port: int, share: float, backup: Any
) -> str:
    """AC7: a new companion filled from a backup (identity, contacts, channels, name)."""
    if not isinstance(backup, dict) or not isinstance(backup.get("name"), str):
        raise ValueError("the backup is damaged, incomplete or not version 2")
    edit = add_role(control.settings, "companion", name, backup["name"], port, share)
    if files_kept(control.settings, name):
        raise ValueError(f"files of an earlier {name} are kept here; give it another name")
    raw, _ = control.file.read()
    trial = copy.deepcopy(raw)
    edit(trial)
    spec = check_settings(trial, control.file.path.parent).roles[-1]
    summary = await asyncio.to_thread(import_backup, spec, backup)
    try:
        message = await control.change(version, edit)
    except BaseException:
        spec.key_file.unlink(missing_ok=True)  # Written just now by the import.
        if spec.state_file is not None:
            spec.state_file.unlink(missing_ok=True)
        raise
    log.info("admin imported a backup into new companion %s", name)
    return f"{message} {summary['contacts']} contacts and {summary['channels']} channels imported."
