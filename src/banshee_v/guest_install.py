"""Item 5: move room servers and repeaters from the hand-made room-venv to guest-venv.

The installer runs this as root: `python -m banshee_v.guest_install /etc/banshee-v/banshee-v.toml`.
Only the exact old folder path in the settings changes; the file is otherwise left as it is, and
the first copy before the move is kept beside it.
"""

from __future__ import annotations

import os
import re
import sys
import tomllib
from pathlib import Path

from banshee_v.files import write_atomic

OLD = "/opt/banshee-v/room-venv"
NEW = "/opt/banshee-v/guest-venv"
BACKUP_SUFFIX = ".before-guest-venv"
# The old folder followed by a slash: room-venv-2 and the like are someone else's.
_OLD_PATH = re.compile(re.escape(OLD) + r"(?=/)")


def _chown(path: Path, uid: int, gid: int) -> None:
    chown = getattr(os, "chown", None)
    if chown is not None:
        chown(path, uid, gid)


def move_settings(path: Path) -> bool:
    """Point guest commands at guest-venv; True if the settings changed."""
    before = path.read_text("utf-8")
    after = _OLD_PATH.sub(NEW, before)
    if after == before:
        return False
    try:
        tomllib.loads(after)
    except tomllib.TOMLDecodeError as err:
        raise ValueError(f"{path} is not valid TOML ({err}); nothing changed") from None
    stat = path.stat()
    mode = stat.st_mode & 0o777
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not backup.exists():
        write_atomic(backup, before, mode=mode)
        _chown(backup, stat.st_uid, stat.st_gid)
    write_atomic(path, after, mode=mode)
    _chown(path, stat.st_uid, stat.st_gid)
    return True


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = Path(args[0]) if args else Path("/etc/banshee-v/banshee-v.toml")
    if not path.exists():
        print(f"{path} not found: nothing to move")
        return 0
    if move_settings(path):
        print(f"guest roles now run from {NEW}; the previous settings are {path}{BACKUP_SUFFIX}")
    else:
        print(f"{path}: nothing to move")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
