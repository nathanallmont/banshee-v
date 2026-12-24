"""Item 29 (docs/requirements/trusted-logs.md): what banshee-v's log holds, and at what level.

Under systemd each line starts with its level as the journal reads it, so `journalctl -p warning`
finds warnings and errors, tracebacks whole. openHop's Dispatcher writes several lines for every
packet, the text of messages among them, all as information: only its warnings and worse are kept.
"""

from __future__ import annotations

import logging
import os
import sys
from types import TracebackType

FORMAT = "level=%(levelname)s logger=%(name)s msg=%(message)s"
# openHop loggers that write about each packet, or what is in it.
PER_PACKET = ("Dispatcher",)

log = logging.getLogger(__name__)


def _priority(level: int) -> int:
    """The journal's number for a level."""
    if level >= logging.CRITICAL:
        return 2
    if level >= logging.ERROR:
        return 3
    if level >= logging.WARNING:
        return 4
    return 6 if level >= logging.INFO else 7


class JournalFormatter(logging.Formatter):
    """Every line of an entry carries its level; the journal takes the mark off."""

    def format(self, record: logging.LogRecord) -> str:
        mark = f"<{_priority(record.levelno)}>"
        return "\n".join(mark + line for line in super().format(record).split("\n"))


def _under_systemd() -> bool:
    """Whether stderr goes to the journal, which systemd names by device and inode."""
    try:
        held = os.fstat(sys.stderr.fileno())
    except (OSError, ValueError, AttributeError):
        return False
    return os.environ.get("JOURNAL_STREAM") == f"{held.st_dev}:{held.st_ino}"


def _uncaught(kind: type[BaseException], error: BaseException, trace: TracebackType | None) -> None:
    if issubclass(kind, KeyboardInterrupt):
        sys.__excepthook__(kind, error, trace)
        return
    log.critical("banshee-v stopped", exc_info=(kind, error, trace))


def set_up() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter((JournalFormatter if _under_systemd() else logging.Formatter)(FORMAT))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    for name in PER_PACKET:
        logging.getLogger(name).setLevel(logging.WARNING)
    sys.excepthook = _uncaught
