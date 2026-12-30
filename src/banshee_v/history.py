"""Item 24: 30 days of each role's and this computer's figures, a minute apart, and the alerts.

One SQLite file. Every call here may wait for the disk, so banshee-v makes them on its disk
thread (files.on_disk), never where the radio runs.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Sequence
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Any, Literal

from banshee_v.alerts import KEPT, Alert

log = logging.getLogger(__name__)

KEEP_MINUTES = 30 * 24 * 60
TABLES = """
CREATE TABLE IF NOT EXISTS roles (
    minute INTEGER, role TEXT, heard INTEGER, sent INTEGER, airtime_s REAL, refused INTEGER,
    state TEXT, PRIMARY KEY (role, minute)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS host (
    minute INTEGER PRIMARY KEY, cpu REAL, memory REAL, temperature REAL, disk_free REAL,
    slowed INTEGER
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY, rule TEXT, subject TEXT, text TEXT, started REAL, cleared REAL,
    count INTEGER
);
CREATE TABLE IF NOT EXISTS marks (name TEXT PRIMARY KEY, value TEXT);
"""


@dataclass(frozen=True)
class RoleMinute:
    minute: int  # Since 1970, UTC.
    role: str
    heard: int
    sent: int
    airtime_s: float
    refused: int
    state: str


@dataclass(frozen=True)
class HostMinute:
    minute: int
    cpu: float | None
    memory: float | None
    temperature: float | None
    disk_free: float | None
    slowed: bool | None  # Low power, or slowed down.


class History:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._db: sqlite3.Connection | None = None
        # How the banshee-v before this one ended; None if there was none.
        self.last_stop: Literal["clean", "sudden"] | None = None

    def open(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self._db = self._connect()
        except sqlite3.OperationalError:
            raise  # Refused or locked, not damaged.
        except sqlite3.DatabaseError as err:
            aside = self._path.with_name(self._path.name + ".damaged")
            log.error("the history is damaged (%s); kept as %s, and a new one started", err, aside)
            os.replace(self._path, aside)
            for left in ("-wal", "-shm"):
                self._path.with_name(self._path.name + left).unlink(missing_ok=True)
            self._db = self._connect()
        mark = self._db.execute("SELECT value FROM marks WHERE name = 'stop'").fetchone()
        self.last_stop = None if mark is None else mark[0]
        self._mark("sudden")  # Until it ends well.

    def _connect(self) -> sqlite3.Connection:
        if not self._path.exists():
            os.close(os.open(self._path, os.O_WRONLY | os.O_CREAT, 0o600))
        db = sqlite3.connect(self._path)
        try:
            # Few flushes to the card: at checkpoints, not at each save.
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = NORMAL")
            db.executescript(TABLES)
        except BaseException:
            db.close()
            raise
        return db

    @property
    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            raise sqlite3.OperationalError("the history is not open")
        return self._db

    def _mark(self, stop: str) -> None:
        with self._open as db:
            db.execute("INSERT OR REPLACE INTO marks VALUES ('stop', ?)", (stop,))

    def close(self, *, clean: bool) -> None:
        if self._db is None:
            return
        try:
            if clean:
                self._mark("clean")
        finally:
            self._db.close()
            self._db = None

    def save(
        self,
        roles: Sequence[RoleMinute],
        host: Sequence[HostMinute],
        alerts: Sequence[Alert],
        minute: int,
    ) -> None:
        """All of it or none; what is over 30 days old by this minute goes."""
        oldest = minute - KEEP_MINUTES
        with self._open as db:
            db.executemany(
                "INSERT OR REPLACE INTO roles VALUES (?, ?, ?, ?, ?, ?, ?)", map(astuple, roles)
            )
            db.executemany(
                "INSERT OR REPLACE INTO host VALUES (?, ?, ?, ?, ?, ?)", map(astuple, host)
            )
            db.executemany(
                "INSERT OR REPLACE INTO alerts VALUES (?, ?, ?, ?, ?, ?, ?)", map(astuple, alerts)
            )
            # Role by role, as the table is in that order: no search through the rest of it.
            for (role,) in db.execute("SELECT DISTINCT role FROM roles").fetchall():
                db.execute("DELETE FROM roles WHERE role = ? AND minute < ?", (role, oldest))
            db.execute("DELETE FROM host WHERE minute < ?", (oldest,))
            db.execute("DELETE FROM alerts WHERE cleared < ?", (oldest * 60,))

    def alerts(self) -> list[Alert]:
        """The newest, oldest of them first, with any still on."""
        rows = self._open.execute(
            "SELECT * FROM alerts WHERE cleared IS NULL"
            " OR id IN (SELECT id FROM alerts ORDER BY id DESC LIMIT ?) ORDER BY id",
            (KEPT,),
        )
        return [Alert(*row) for row in rows]

    def role_series(self, role: str, start: int, end: int, step: int) -> dict[str, list[Any]]:
        """Totals for each step of minutes from start; None where nothing was kept."""
        rows = self._open.execute(
            "SELECT (minute - ?) / ?, SUM(heard), SUM(sent), SUM(airtime_s), SUM(refused),"
            " MAX(state IN ('stopped', 'crashed')) FROM roles"
            " WHERE role = ? AND minute >= ? AND minute < ? GROUP BY 1",
            (start, step, role, start, end),
        )
        return _series(("heard", "sent", "airtime_s", "refused", "down"), rows, start, end, step)

    def host_series(self, start: int, end: int, step: int) -> dict[str, list[Any]]:
        """Average load and memory, the most heat and the least room in each step."""
        rows = self._open.execute(
            "SELECT (minute - ?) / ?, AVG(cpu), AVG(memory), MAX(temperature), MIN(disk_free),"
            " MAX(slowed) FROM host WHERE minute >= ? AND minute < ? GROUP BY 1",
            (start, step, start, end),
        )
        names = ("cpu", "memory", "temperature", "disk_free", "down")
        return _series(names, rows, start, end, step)


def _series(
    names: Sequence[str], rows: Any, start: int, end: int, step: int
) -> dict[str, list[Any]]:
    found: dict[str, list[Any]] = {name: [None] * ((end - start) // step) for name in names}
    for at, *values in rows:
        for name, value in zip(names, values, strict=True):
            if value is not None:
                kept = bool(value) if name == "down" else value
                found[name][at] = round(kept, 2) if isinstance(kept, float) else kept
    return found
