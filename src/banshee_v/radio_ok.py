"""Tells a watching service "the radio is OK" once a minute, so its silence can send an email.

The service is outside, as a computer that is off can't say so. The link is a secret of its
owner's: it is never logged, and only https is used.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiohttp

log = logging.getLogger(__name__)

EVERY_S = 60.0
TIMEOUT_S = 20.0


async def _call(link: str) -> int:
    """An empty POST; the answer's status. A redirect is not followed."""
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_S)
    async with (
        aiohttp.ClientSession(timeout=timeout) as http,
        http.post(link, allow_redirects=False) as answer,
    ):
        return answer.status


class RadioOk:
    def __init__(
        self,
        file: Path,
        *,
        modem: Callable[[], str],
        call: Callable[[str], Awaitable[int]] = _call,
    ) -> None:
        self._file, self._modem, self._call = file, modem, call
        self._trouble: str | None = None

    async def run(self) -> None:
        """Until cancelled."""
        while True:
            await self.tell()
            await asyncio.sleep(EVERY_S)

    async def tell(self) -> None:
        """One call if the radio works; a failure is logged once and never raised."""
        if self._modem() != "ok":
            return
        try:
            link = (await asyncio.to_thread(self._file.read_text, encoding="utf-8")).strip()
        except FileNotFoundError:
            self._trouble = None
            return
        except (OSError, UnicodeDecodeError) as err:
            self._note(f"its link can't be read ({type(err).__name__})")
            return
        if not link.startswith("https://"):
            self._note("its link must start with https://")
            return
        try:
            status = await self._call(link)
        except Exception as err:  # Its text may hold the link.
            self._note(f"no answer ({type(err).__name__})")
            return
        self._note(None if 200 <= status < 300 else f"it answered {status}")

    def _note(self, trouble: str | None) -> None:
        if trouble is not None and trouble != self._trouble:
            log.warning("the radio-off email's service was not told the radio is OK: %s", trouble)
        elif trouble is None and self._trouble is not None:
            log.info("the radio-off email's service is told again")
        self._trouble = trouble
