"""The one way banshee-v replaces a file: write a temporary copy, flush it to disk, swap it in."""

from __future__ import annotations

import os
from pathlib import Path

from banshee_v import readers


def write_atomic(
    path: Path,
    text: str,
    *,
    mode: int = 0o600,
    fsync: bool = True,
    shared: bool = False,
) -> None:
    """Replace path in one step, so a reader sees the old file or the new, never half of one.

    With shared, the readers' group may read it (readers.share), set before the swap.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    fd = os.open(temporary, flags, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        if shared:
            readers.share(temporary)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
