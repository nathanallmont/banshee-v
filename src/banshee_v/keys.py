"""One private key file per role: created once with mode 600, never overwritten, never logged.

A file holds a 32-byte seed (banshee-v's own) or MeshCore's 64-byte key (imported from a radio).
"""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
import sys
from collections.abc import Callable
from pathlib import Path

SEED_BYTES = 32
MESHCORE_KEY_BYTES = 64
# MeshCore refuses public keys that start with these bytes.
RESERVED_FIRST_BYTES = frozenset({0x00, 0xFF})


def meshcore_private_key(seed: bytes) -> bytes:
    """MeshCore's 64-byte form of an Ed25519 seed: clamped scalar, then SHA-512's upper half."""
    if len(seed) == MESHCORE_KEY_BYTES:
        return seed
    digest = hashlib.sha512(seed).digest()
    scalar = bytearray(digest[:32])
    scalar[0] &= 248
    scalar[31] &= 63
    scalar[31] |= 64
    return bytes(scalar) + digest[32:]


def load_or_create_seed(
    path: Path, acceptable: Callable[[bytes], bool] = lambda seed: True
) -> bytes:
    """Read the role's 32-byte seed, creating one the caller accepts on first use."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        seed = secrets.token_bytes(SEED_BYTES)
        while not acceptable(seed):
            seed = secrets.token_bytes(SEED_BYTES)
        # O_EXCL: never replace a key that appeared meanwhile.
        write_key_file(path, seed)
        return seed
    if sys.platform != "win32" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError(f"key file {path} must be readable by its owner only (mode 600)")
    seed = path.read_bytes()
    if len(seed) not in (SEED_BYTES, MESHCORE_KEY_BYTES):
        raise ValueError(
            f"key file {path} must hold {SEED_BYTES} bytes, "
            f"or {MESHCORE_KEY_BYTES} for a MeshCore key"
        )
    return seed


def write_key_file(path: Path, key: bytes) -> None:
    """Create a key file, owner-only; O_EXCL never replaces a key that exists."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key)
        handle.flush()
        os.fsync(handle.fileno())


def load_or_create_token(path: Path) -> str:
    """A random shared secret for one virtual modem, kept like a key."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        token = secrets.token_urlsafe(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token)
        return token
    if sys.platform != "win32" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError(f"token file {path} must be readable by its owner only (mode 600)")
    token = path.read_text(encoding="utf-8").strip()
    if len(token) < 32:
        raise ValueError(f"token file {path} is too short")
    return token
