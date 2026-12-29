"""Guest isolation AC4: move each guest's database into the guests' folder, owned by the guest.

The installer runs this as root, with banshee-v stopped:
`python -m banshee_v.guest_move /etc/banshee-v/banshee-v.toml`. With `--needed` it only says,
by its exit code (0 yes, 1 no), whether anything would move. A folder already there is never
touched. The guest's config needs no move: banshee-v hands it over at each start.

The settings and configs belong to less trusted users, so root moves only real folders directly
inside banshee-v's own, and follows no links.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

import yaml  # type: ignore[import-untyped]

from banshee_v.isolation import GUEST_USER, GUESTS_DIR
from banshee_v.settings import check_role_name

STATE_DIR = Path("/var/lib/banshee-v")


def _storage(config: Path) -> Path | None:
    """The folder a guest's config keeps its database in, if it names one."""
    try:
        data = yaml.safe_load(config.read_text("utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError):
        return None
    storage = data.get("storage") if isinstance(data, dict) else None
    folder = storage.get("storage_dir") if isinstance(storage, dict) else None
    return Path(folder) if isinstance(folder, str) and folder else None


def moves(
    settings: Path, guests: Path | None = None, state: Path | None = None
) -> list[tuple[Path, Path]]:
    """(old folder, new folder) for each guest whose database is still in the old place."""
    guests = GUESTS_DIR if guests is None else guests
    state = STATE_DIR if state is None else state
    roles = tomllib.loads(settings.read_text("utf-8")).get("roles", [])
    found = []
    for role in roles:
        if not role.get("config_file"):
            continue
        config = settings.parent / role["config_file"]  # As banshee-v reads a relative one.
        if not config.is_file():
            continue
        try:
            new = guests / check_role_name(role.get("name", ""))
        except ValueError:
            continue
        old = _storage(config)
        if old is None or old == new or not old.is_dir() or os.path.lexists(new):
            continue
        if old.parent != state or old.name == ".." or old.is_symlink():
            print(f"{old} is not a folder directly in {state}: left where it is", file=sys.stderr)
            continue
        found.append((old, new))
    return found


def _owner(info: os.stat_result) -> int:
    return info.st_uid


def _give(top: Path, uid: int, gid: int) -> None:
    """Give a folder, and all in it that its owner owns, to another user."""
    if sys.platform == "win32":  # No POSIX owners.
        return
    at = os.open(top, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        owner = os.fstat(at).st_uid
        for _, dirs, files, folder in os.fwalk(".", dir_fd=at):
            for name in [*dirs, *files]:
                # A hard link to someone else's file stays theirs.
                if _owner(os.stat(name, dir_fd=folder, follow_symlinks=False)) == owner:
                    os.chown(name, uid, gid, dir_fd=folder, follow_symlinks=False)
        os.fchown(at, uid, gid)
    finally:
        os.close(at)


def move(old: Path, new: Path, uid: int, gid: int) -> None:
    """Given away first, so a move that is cut short is simply done again."""
    _give(old, uid, gid)
    os.rename(old, new)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    needed = "--needed" in args
    paths = [a for a in args if not a.startswith("--")]
    settings = Path(paths[0]) if paths else Path("/etc/banshee-v/banshee-v.toml")
    if not settings.exists():
        return 1 if needed else 0
    found = moves(settings)
    if needed:
        return 0 if found else 1
    import pwd

    user = getattr(pwd, "getpwnam")(GUEST_USER)  # noqa: B009 (POSIX only)
    for old, new in found:
        move(old, new, user.pw_uid, user.pw_gid)
        print(f"moved {old} to {new}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
