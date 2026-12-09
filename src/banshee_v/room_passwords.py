"""A room server's admin and guest passwords: set on the admin screen, kept in a private file
beside its key, filled into its config at every start, never shown back or logged (item 79)."""

from __future__ import annotations

import json
from pathlib import Path

from banshee_v.files import write_atomic

MAX_LENGTH = 15  # MeshCore keeps a room password in 16 bytes, one for the end.
KINDS = ("admin_password", "guest_password")


def path_for(key_file: Path, name: str) -> Path:
    return key_file.with_name(f"{name}.passwords.json")


def check(password: str, what: str) -> str:
    """A password MeshCore can hold and the config can quote; ValueError naming the field."""
    if not 1 <= len(password) <= MAX_LENGTH:
        raise ValueError(f"{what} must be 1 to {MAX_LENGTH} characters")
    if not all(ch.isascii() and ch.isprintable() and ch not in "\"\\'" for ch in password):
        raise ValueError(f"{what} may use letters, digits and symbols, but not quotes or \\")
    return password


def read(path: Path) -> dict[str, str]:
    """The saved passwords; none if the file is missing."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text("utf-8"))
    return {kind: check(str(data[kind]), kind) for kind in KINDS if kind in data}


def save(path: Path, admin: str | None, guest: str | None) -> None:
    """Change either password; None keeps the saved one."""
    saved = read(path)
    for kind, value in zip(KINDS, (admin, guest), strict=True):
        if value is not None:
            saved[kind] = check(value, kind.replace("_", " "))
    write_atomic(path, json.dumps(saved) + "\n")
