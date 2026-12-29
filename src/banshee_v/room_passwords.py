"""A room server's or repeater's admin and guest passwords. The guest's own config owns them once
it exists (the MeshCore app may change them there); this private file beside the key holds the
ones set on the admin screen until the next start applies them, and a copy of the config's after.
Never shown back or logged (item 79)."""

from __future__ import annotations

import json
from pathlib import Path

from banshee_v.files import write_atomic

KINDS = ("admin_password", "guest_password")
PENDING = "pending"


def path_for(key_file: Path, name: str) -> Path:
    return key_file.with_name(f"{name}.passwords.json")


def _load(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text("utf-8"))
    return data if isinstance(data, dict) else {}


def read(path: Path) -> dict[str, str]:
    """The saved passwords; none if the file is missing."""
    data = _load(path)
    return {kind: str(data[kind]) for kind in KINDS if kind in data}


def pending(path: Path) -> dict[str, str]:
    """Passwords set on the admin screen and not yet applied to the guest's config."""
    data = _load(path)
    waiting = data.get(PENDING, [])
    kinds = waiting if isinstance(waiting, list) else []
    return {kind: str(data[kind]) for kind in KINDS if kind in kinds and kind in data}


def quoted(text: str) -> str:
    """Escaped to sit inside a config's double quotes, whatever it holds."""
    return json.dumps(text, ensure_ascii=False)[1:-1]


def for_config(path: Path) -> dict[str, str]:
    """The saved passwords, escaped for the config."""
    return {k: quoted(v) for k, v in read(path).items()}


def save(path: Path, admin: str | None, guest: str | None) -> None:
    """Change either password, to be applied at the next start; None keeps the saved one."""
    data = _load(path)
    waiting = data.get(PENDING, [])
    kinds = set(waiting) if isinstance(waiting, list) else set()
    for kind, value in zip(KINDS, (admin, guest), strict=True):
        if value is not None:
            data[kind] = value
            kinds.add(kind)
    data[PENDING] = sorted(kinds)
    write_atomic(path, json.dumps(data) + "\n")


def mirror(path: Path, values: dict[str, str]) -> None:
    """Keep a copy of the passwords the guest's config now holds; nothing is left pending."""
    write_atomic(path, json.dumps({k: values[k] for k in KINDS if k in values}) + "\n")
