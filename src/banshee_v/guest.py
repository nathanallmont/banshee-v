"""Guest roles: an unmodified openHop process on its own virtual modem (ADR 0002)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from banshee_v import isolation
from banshee_v.files import on_disk, write_atomic
from banshee_v.send_rules import SKIP_WINDOW_S
from banshee_v.switch import TxResult, VirtualRadio
from banshee_v.virtual_modem import ModemConfig, VirtualModem

if TYPE_CHECKING:
    from banshee_v.link_sends import Link

log = logging.getLogger(__name__)
STOP_GRACE_S = 10.0
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def guest_env() -> dict[str, str]:
    """The host's environment with Python's UTF-8 mode on, so a guest reads its UTF-8 config
    (names such as Banshee-RS💬) whatever the host's locale."""
    return {**os.environ, "PYTHONUTF8": "1"}


def fill(text: str, values: dict[str, str]) -> str:
    """The text with its known {{name}} placeholders filled; one inside a value stays as it is."""
    return _PLACEHOLDER.sub(lambda found: values.get(found[1], found[0]), text)


def render_config(template: Path, out: Path, values: dict[str, str]) -> None:
    """Fill {{name}} placeholders and write the guest's config, readable by its owner only."""
    text = template.read_text(encoding="utf-8")
    if "{{" in fill(text, dict.fromkeys(values, "")):
        raise ValueError(f"{template} has a placeholder banshee-v does not fill")
    write_atomic(out, fill(text, values))


class GuestRole:
    """Starts the virtual modem, then the guest (its own systemd unit where the installer set
    that up, otherwise a child process); the role ends if the guest ends."""

    def __init__(
        self,
        *,
        command: Sequence[str],
        config: ModemConfig,
        token: str,
        port: int,
        tx_filter: Callable[[bytes], bool] | None,
        wanted: Callable[[bytes], bool] | None = None,
        prepare: Callable[[], None] | None = None,
        advert: Callable[[VirtualRadio | None, bool], Awaitable[TxResult | None]] | None = None,
        unit: str | None = None,
        router_key: bytes | None = None,
        link: Link | None = None,
        minute_s: float | None = None,
    ) -> None:
        self._command = list(command)
        self._config = config
        self._token = token
        self._port = port
        self._tx_filter = tx_filter
        self._wanted = wanted
        self._prepare = prepare
        self._advert = advert
        self._unit = unit  # Guest isolation AC1: the role's name, run as its own systemd unit.
        self.router_key = router_key  # Item 34: a repeater's public key; None for a room.
        self._link = link
        self._minute_s = minute_s  # Item 34 AC10: the airtime a repeater has each minute.
        self._radio: VirtualRadio | None = None
        self.modem: VirtualModem | None = None

    @property
    def adverts(self) -> bool:
        return self._advert is not None

    def relays_skipped(self, window_s: float = SKIP_WINDOW_S) -> dict[str, Any] | None:
        """Item 18 AC8: a repeater's relays skipped, by reason; None for a room."""
        skipped = getattr(self._wanted, "skipped", None)
        return None if skipped is None else dict(skipped(window_s))

    async def advert(self, flood: bool) -> TxResult | None:
        """banshee-v holds the guest's identity, so it signs and sends the advert itself."""
        if self._advert is None:
            return None
        return await self._advert(self._radio, flood)

    @property
    def routing(self) -> bool:
        """Item 34: whether this is a repeater that can pass packets on now."""
        return self.router_key is not None and self.modem is not None and self.modem.ready

    def hear_by_link(self, packet: bytes) -> None:
        if self.modem is None:
            return
        heard = getattr(self._wanted, "heard", None)
        if heard is not None:
            heard.heard(packet)  # AC7: so a repeater here that passes it on first is noticed.
        self.modem.hear(packet)

    def _carry(self, packet: bytes) -> bool:
        return (
            self._link is not None
            and self.router_key is not None
            and self._link.carry(self.router_key, packet)
        )

    async def run(self, radio: VirtualRadio) -> None:
        if self._prepare is not None:
            await on_disk(self._prepare)
        repeats = self._link is not None and self.router_key is not None
        modem = VirtualModem(
            radio,
            self._config,
            token=self._token,
            port=self._port,
            tx_filter=self._tx_filter,
            wanted=self._wanted,
            carry=self._carry if repeats else None,
            visiting=self._link.visiting if repeats and self._link is not None else None,
            not_sent=self._link.not_sent if repeats and self._link is not None else None,
            minute_s=self._minute_s,
        )
        await modem.start()
        self.modem, self._radio = modem, radio
        if self._unit is not None:
            try:
                await isolation.run_unit(self._unit)
            finally:
                await modem.stop()
                self.modem = self._radio = None
            return
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.create_subprocess_exec(*self._command, env=guest_env())
            code = await process.wait()
            raise RuntimeError(f"guest process ended with code {code}")
        finally:
            if process is not None and process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), STOP_GRACE_S)
                except TimeoutError:
                    log.error("guest did not stop in %s s; killed", STOP_GRACE_S)
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
            await modem.stop()
            self.modem = self._radio = None
