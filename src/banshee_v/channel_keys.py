"""Item 26 AC9: the operator's private data channels, each a name and a 16-byte key.

Kept in one file beside the role keys, readable by banshee-v only. A key is shown only to the
signed-in admin who gives the password again, and is never logged.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from pathlib import Path

from banshee_v.carriers import CHANNEL_KEY_BYTES, PUBLIC_KEY
from banshee_v.files import write_atomic
from banshee_v.settings import Settings

log = logging.getLogger(__name__)

MAX_CHANNELS = 16
MAX_NAME = 32
_HEX_KEY = re.compile(rf"[0-9a-fA-F]{{{CHANNEL_KEY_BYTES * 2}}}")


def file_for(settings: Settings) -> Path:
    return settings.roles[0].key_file.with_name("data-channels.json")


class ChannelKeys:
    """The channels this install can read: the public one, and the private ones held here."""

    def __init__(self, file: Path) -> None:
        self._file = file
        self._keys: dict[str, bytes] = {}
        self._damaged = False
        if not file.exists():
            return
        try:
            saved = json.loads(file.read_text("utf-8"))
            if not isinstance(saved, dict) or not all(
                isinstance(key, str) and _HEX_KEY.fullmatch(key) for key in saved.values()
            ):
                raise ValueError("not names and keys")
            self._keys = {name: bytes.fromhex(key) for name, key in saved.items()}
        except (OSError, ValueError):
            # Not started afresh: the keys in it may still be saved by hand.
            self._damaged = True
            log.error("data channels file %s cannot be read; private channels are off", file)

    def names(self) -> list[str]:
        return list(self._keys)

    def key(self, name: str) -> bytes:
        return self._keys[name]

    def all_keys(self) -> list[bytes]:
        return [PUBLIC_KEY, *self._keys.values()]

    def add(self, name: str, key_hex: str = "") -> None:
        """Add a channel with a new random key, or with one another operator shared."""
        name, key_hex = name.strip(), key_hex.strip()
        if not 1 <= len(name) <= MAX_NAME or not name.isprintable():
            raise ValueError(f"the name must be 1 to {MAX_NAME} printable characters")
        if "," in name:  # An app's channels are listed with commas between them.
            raise ValueError("the name must not have a comma")
        if name.casefold() == "public":
            raise ValueError("the public channel has that name")
        if name.casefold() in (held.casefold() for held in self._keys):
            raise ValueError("a channel already has that name")
        if len(self._keys) >= MAX_CHANNELS:
            raise ValueError(f"there may be at most {MAX_CHANNELS} private channels")
        if key_hex and not _HEX_KEY.fullmatch(key_hex):
            raise ValueError(f"the key must be {CHANNEL_KEY_BYTES * 2} hex characters")
        key = bytes.fromhex(key_hex) if key_hex else secrets.token_bytes(CHANNEL_KEY_BYTES)
        if key == PUBLIC_KEY:
            raise ValueError("that is the public channel's key")
        if not any(key):
            raise ValueError("the key must not be all zeros")
        if key in self._keys.values():
            raise ValueError("another channel has the same key")
        self._save({**self._keys, name: key})

    def remove(self, name: str) -> None:
        self._keys[name]
        self._save({held: key for held, key in self._keys.items() if held != name})

    def _save(self, keys: dict[str, bytes]) -> None:
        """Written first, held after, so a failed write changes nothing."""
        if self._damaged:
            raise ValueError(f"{self._file.name} cannot be read; fix it by hand")
        text = json.dumps({name: key.hex() for name, key in keys.items()}, ensure_ascii=False)
        write_atomic(self._file, text + "\n")
        self._keys = keys
