"""The settings file as the admin screen changes it (AC4, AC10, AC11).

Every save is checked by the same rules as a start, written atomically (mode 600) with the
previous version kept beside it, and refused if the file changed since it was read.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from banshee_v.files import write_atomic
from banshee_v.settings import Settings, check_settings

Raw = dict[str, Any]
# Tables written first, in this order; anything else follows.
ORDER = ("radio", "modem", "service", "airtime", "health", "admin")


class SettingsConflictError(Exception):
    """The file changed since it was read: the screen must reload before saving."""


class SettingsDamagedError(Exception):
    """The file cannot be read; the screen writes nothing until it is fixed by hand."""


def version_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("settings cannot hold an infinite or missing number")
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list) and all(not isinstance(v, dict | list) for v in value):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    raise ValueError(f"settings cannot hold a {type(value).__name__}")


def _scalars(table: Mapping[str, Any]) -> str:
    return "".join(f"{key} = {_value(value)}\n" for key, value in table.items())


def dump(data: Mapping[str, Any]) -> str:
    """TOML for banshee-v's settings shape: tables of values and one array of role tables."""
    keys = [k for k in ORDER if k in data] + [k for k in data if k not in ORDER and k != "roles"]
    parts = ["# banshee-v settings. Saved by the admin screen; the previous copy is kept.\n"]
    for key in keys:
        table = data[key]
        if not isinstance(table, dict):
            raise ValueError(f"{key} must be a table")
        parts.append(f"\n[{key}]\n{_scalars(table)}")
    for role in data.get("roles", []):
        if not isinstance(role, dict):
            raise ValueError("each role must be a table")
        parts.append(f"\n[[roles]]\n{_scalars(role)}")
    return "".join(parts)


class SettingsFile:
    """The one writer of the settings file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.previous = path.with_name(path.name + ".previous")

    def read(self) -> tuple[Raw, str]:
        """The file as data, with its version for the conflict check."""
        _, raw, version = self._load()
        return raw, version

    def _load(self) -> tuple[str, Raw, str]:
        try:
            data = self.path.read_bytes()
            text = data.decode("utf-8")
            return text, tomllib.loads(text), version_of(data)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
            raise SettingsDamagedError(f"the settings file cannot be read: {err}") from None

    def change(
        self,
        version: str,
        edit: Callable[[Raw], None],
        vet: Callable[[Settings], None] | None = None,
    ) -> Settings:
        """Apply one edit, check it (and vet it), and save; nothing changes on any refusal."""
        before, raw, current = self._load()
        if version != current:
            raise SettingsConflictError("the settings changed in another window; reload first")
        changed = copy.deepcopy(raw)
        edit(changed)
        text = dump(changed)
        settings = check_settings(tomllib.loads(text), self.path.parent)
        if vet is not None:
            vet(settings)
        write_atomic(self.previous, before)
        write_atomic(self.path, text)
        return settings
