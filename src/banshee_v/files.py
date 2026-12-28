"""The one way banshee-v replaces a file: write a temporary copy, flush it to disk, swap it in.

A worn or busy SD card can hold one flush up for over a minute. While banshee-v runs, saves go
through the disk thread here, so the radio never waits for the card.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

from banshee_v import readers

log = logging.getLogger(__name__)
P = ParamSpec("P")
T = TypeVar("T")
# One thread, so saves of one file land in the order they were made; a clean exit waits for it.
_DISK = ThreadPoolExecutor(1, thread_name_prefix="disk")


def in_background(save: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> Future[T]:
    """Run a save on the disk thread, after those before it."""
    return _DISK.submit(save, *args, **kwargs)


def log_failure(what: str) -> Callable[[Future[Any]], None]:
    """For a save nobody waits for: add_done_callback(log_failure("..."))."""

    def done(saved: Future[Any]) -> None:
        if not saved.cancelled() and (err := saved.exception()) is not None:
            log.error("%s could not be saved: %s", what, err)

    return done


async def on_disk(save: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Wait for a save without holding up anything else; once begun, a cancel does not undo it."""
    return await asyncio.shield(asyncio.wrap_future(in_background(save, *args, **kwargs)))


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
