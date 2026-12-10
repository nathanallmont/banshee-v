"""Files other programs on the host may read (docs/requirements/shared-readers.md).

Only the health file and the echo log, and only for members of one group: the installer makes it,
banshee-v's service joins it, and a reader is added to it by hand. Without the group (or on a
system with no POSIX groups) these files stay banshee-v's alone, like everything else.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

READERS_GROUP = "banshee-v-read"
SHARED_MODE = 0o640


def _group_id(name: str) -> int | None:
    if sys.platform == "win32":  # No POSIX groups.
        return None
    import grp

    try:
        gid: int = grp.getgrnam(name).gr_gid
    except KeyError:
        return None
    return gid


def readers_gid() -> int | None:
    """The readers' group, if it exists and banshee-v is in it; otherwise None."""
    if sys.platform == "win32":
        return None
    gid = _group_id(READERS_GROUP)
    if gid is None or gid not in {os.getgid(), *os.getgroups()}:
        return None
    return gid


def share(path: Path) -> None:
    """Give the readers' group read access to path (mode 640); nothing if there is no group."""
    if sys.platform == "win32":
        return
    gid = readers_gid()
    if gid is None:
        return
    os.chown(path, -1, gid)
    os.chmod(path, SHARED_MODE)
