"""Guest isolation AC4: move each guest's database into the guests' folder, owned by the guest.

The installer runs this as root, with banshee-v stopped:
`python -m banshee_v.guest_move /etc/banshee-v/banshee-v.toml`. With `--needed` it only says,
by its exit code (0 yes, 1 no), whether anything would move. A folder already there is never
touched. The guest's config needs no move: banshee-v hands it over at each start.
"""

from __future__ import annotations

import os
import shutil
import sys
import tomllib
from pathlib import Path

import yaml  # type: ignore[import-untyped]

from banshee_v.isolation import GUEST_USER, GUESTS_DIR


def moves(settings: Path, guests: Path | None = None) -> list[tuple[Path, Path]]:
    """(old folder, new folder) for each guest whose database is still in the old place."""
    guests = GUESTS_DIR if guests is None else guests
    roles = tomllib.loads(settings.read_text("utf-8")).get("roles", [])
    found = []
    for role in roles:
        config = role.get("config_file")
        if not config or not Path(config).is_file():
            continue
        try:
            data = yaml.safe_load(Path(config).read_text("utf-8")) or {}
        except yaml.YAMLError:
            continue
        old = (data.get("storage") or {}).get("storage_dir")
        new = guests / role["name"]
        if old and Path(old).is_dir() and Path(old) != new and not new.exists():
            found.append((Path(old), new))
    return found


def _chown_tree(top: Path, uid: int, gid: int) -> None:
    chown = getattr(os, "lchown", None)
    if chown is None:
        return
    chown(top, uid, gid)
    for folder, dirs, files in os.walk(top):
        for name in [*dirs, *files]:
            chown(os.path.join(folder, name), uid, gid)


def move(old: Path, new: Path, uid: int, gid: int) -> None:
    shutil.move(str(old), str(new))
    _chown_tree(new, uid, gid)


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
