"""Checks a release tag before CI publishes it (docs/requirements/release.md AC4, AC5).

Usage: python scripts/release_check.py vX.Y.Z NOTES_FILE

Refuses (exit 1) unless the tag is vX.Y.Z, matches pyproject.toml's version, and
CHANGELOG.md has a non-empty "## X.Y.Z" section; that section is written to NOTES_FILE.
"""

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG = re.compile(r"v(\d+\.\d+\.\d+)")


class NotReleasableError(Exception):
    """The tag must not be released."""


def notes_for(changelog: str, version: str) -> str:
    """The text under '## <version>' (an optional ' (date)' after it), up to the next '## '."""
    heading = re.compile(rf"^## {re.escape(version)}(?: \(.*\))?[ \t]*$", re.MULTILINE)
    found = heading.search(changelog)
    if found is None:
        raise NotReleasableError(f"CHANGELOG.md has no section for {version}")
    rest = changelog[found.end() :]
    following = re.search(r"^## ", rest, re.MULTILINE)
    notes = (rest[: following.start()] if following else rest).strip()
    if not notes:
        raise NotReleasableError(f"CHANGELOG.md's section for {version} is empty")
    return notes


def check(tag: str, root: Path = ROOT) -> str:
    """The release notes for tag, or NotReleasableError."""
    shaped = TAG.fullmatch(tag)
    if shaped is None:
        raise NotReleasableError(f"tag {tag!r} is not vX.Y.Z")
    version = shaped.group(1)
    with (root / "pyproject.toml").open("rb") as file:
        declared = tomllib.load(file)["project"]["version"]
    if declared != version:
        raise NotReleasableError(f"tag {tag} does not match pyproject.toml's version {declared}")
    return notes_for((root / "CHANGELOG.md").read_text(encoding="utf-8"), version)


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    tag, notes_file = args
    try:
        notes = check(tag, root)
    except NotReleasableError as refused:
        print(f"not released: {refused}", file=sys.stderr)
        return 1
    Path(notes_file).write_text(notes + "\n", encoding="utf-8")
    print(f"{tag}: version and changelog agree")
    return 0


if __name__ == "__main__":
    sys.exit(main())
