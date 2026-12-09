"""A room server's admin and guest passwords: set on the admin screen, kept in a private file
beside its key, filled into its config at every start, never shown back or logged (item 79)."""

from __future__ import annotations

import json
from pathlib import Path

from banshee_v.files import write_atomic

KINDS = ("admin_password", "guest_password")


def path_for(key_file: Path, name: str) -> Path:
    return key_file.with_name(f"{name}.passwords.json")


def read(path: Path) -> dict[str, str]:
    """The saved passwords; none if the file is missing."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text("utf-8"))
    return {kind: str(data[kind]) for kind in KINDS if kind in data}


def for_config(path: Path) -> dict[str, str]:
    """The saved passwords escaped to sit inside the config's double quotes, whatever they hold."""
    return {k: json.dumps(v, ensure_ascii=False)[1:-1] for k, v in read(path).items()}


def save(path: Path, admin: str | None, guest: str | None) -> None:
    """Change either password; None keeps the saved one. Any password is accepted."""
    saved = read(path)
    for kind, value in zip(KINDS, (admin, guest), strict=True):
        if value is not None:
            saved[kind] = value
    write_atomic(path, json.dumps(saved) + "\n")
