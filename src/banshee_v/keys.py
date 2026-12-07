"""One private seed file per role: created once with mode 600, never overwritten, never logged."""

from __future__ import annotations

import os
import secrets
import stat
import sys
from pathlib import Path

SEED_BYTES = 32


def load_or_create_seed(path: Path) -> bytes:
    """Read the role's 32-byte seed, creating it on first use."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        seed = secrets.token_bytes(SEED_BYTES)
        # O_EXCL: never replace a key that appeared meanwhile.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(seed)
            handle.flush()
            os.fsync(handle.fileno())
        return seed
    if sys.platform != "win32" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError(f"key file {path} must be readable by its owner only (mode 600)")
    seed = path.read_bytes()
    if len(seed) != SEED_BYTES:
        raise ValueError(f"key file {path} must hold exactly {SEED_BYTES} bytes")
    return seed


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
