"""Guest roles: an unmodified openHop process on its own virtual modem (ADR 0002)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Callable, Sequence
from pathlib import Path

from banshee_v.switch import VirtualRadio
from banshee_v.virtual_modem import ModemConfig, VirtualModem

log = logging.getLogger(__name__)
STOP_GRACE_S = 10.0


def render_config(template: Path, out: Path, values: dict[str, str]) -> None:
    """Fill {{name}} placeholders and write the guest's config, readable by its owner only."""
    text = template.read_text(encoding="utf-8")
    for name, value in values.items():
        text = text.replace("{{" + name + "}}", value)
    if "{{" in text:
        raise ValueError(f"{template} has a placeholder banshee-v does not fill")
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = out.with_name(f".{out.name}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, out)


class GuestRole:
    """Starts the virtual modem, then the guest process; the role ends if the process ends."""

    def __init__(
        self,
        *,
        command: Sequence[str],
        config: ModemConfig,
        token: str,
        port: int,
        tx_filter: Callable[[bytes], bool] | None,
        prepare: Callable[[], None] | None = None,
    ) -> None:
        self._command = list(command)
        self._config = config
        self._token = token
        self._port = port
        self._tx_filter = tx_filter
        self._prepare = prepare
        self.modem: VirtualModem | None = None

    async def run(self, radio: VirtualRadio) -> None:
        if self._prepare is not None:
            self._prepare()
        modem = VirtualModem(
            radio, self._config, token=self._token, port=self._port, tx_filter=self._tx_filter
        )
        await modem.start()
        self.modem = modem
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.create_subprocess_exec(*self._command)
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
            self.modem = None
