"""Which roles their owner switched off, kept in a file so that a restart leaves them off.

Only the owner's own switch changes it: a role stopped for a restart, or one that crashed, is not
in it and starts again. It is a file of its own, as older versions refuse a setting they don't
know.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection
from pathlib import Path

from banshee_v.files import on_disk, write_atomic

log = logging.getLogger(__name__)


class RolesOff:
    def __init__(self, file: Path | None = None) -> None:
        """Read once, at the start of banshee-v; with no file it is kept in memory only."""
        self._file = file
        self._names: set[str] = set()
        if file is None:
            return
        try:
            names = json.loads(file.read_text(encoding="utf-8"))
            if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
                raise ValueError("not a list of names")
            self._names = set(names)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as err:
            log.error("which roles were off can't be read, so all of them start: %s", err)

    def __contains__(self, name: str) -> bool:
        return name in self._names

    async def note(self, name: str, *, off: bool) -> None:
        """The owner switched a role off or on, or it is new or gone (on)."""
        await self._keep(self._names | {name} if off else self._names - {name})

    async def only(self, names: Collection[str]) -> None:
        """Forget roles that are no longer in the settings."""
        await self._keep(self._names & set(names))

    async def _keep(self, names: set[str]) -> None:
        if names == self._names:
            return
        self._names = names
        if self._file is None:
            return
        try:
            await on_disk(write_atomic, self._file, json.dumps(sorted(names)) + "\n")
        except OSError as err:
            log.error("which roles are off can't be saved, so a restart may undo it: %s", err)
