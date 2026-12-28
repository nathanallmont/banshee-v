"""openHop's network radio, with a lost line noticed (docs/requirements/many-radios.md, L1 to L9).

openHop's own says it is well whatever its line does, waits up to 30 seconds between tries to
connect again, and holds a send until it has. A silent line looks the same as a quiet channel, so
this one asks the modem for a sign of life and ends a line that gives none.
"""

from __future__ import annotations

import logging
import socket
import struct
import sys
import threading
import time
from typing import Any

from openhop_core.hardware.protocol_constants import CMD_PING
from openhop_core.hardware.tcp_radio import TCPLoRaRadio, build_frame

log = logging.getLogger(__name__)

# A quiet line is asked for a sign of life this often.
ASK_EVERY_S = 3.0
# Lost after this long without a word, and the longest packet's airtime: a modem may not answer
# while it sends.
SILENT_S = 8.0
RETRY_S = (1.0, 2.0, 5.0)  # The last one from then on.
# Closing drops what is still unsent, so a packet cannot go out late when the network mends (L4).
DROP_UNSENT = struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0)


class _OncePerLoss(logging.Filter):
    """Keeps back openHop's lines about each try to connect again, but remembers the last (L8)."""

    def __init__(self) -> None:
        super().__init__()
        self.trying: dict[int, str] = {}  # Each thread that is trying, and why it last failed.

    def filter(self, record: logging.LogRecord) -> bool:
        thread = threading.get_ident()
        if thread not in self.trying:
            return True
        if record.levelno >= logging.ERROR:
            self.trying[thread] = record.getMessage()
        return False


_TRIES = _OncePerLoss()
logging.getLogger("TCPLoRaRadio").addFilter(_TRIES)


class NetworkRadio(TCPLoRaRadio):  # type: ignore[misc]  # openHop has no types.
    def __init__(
        self,
        *args: Any,
        longest_packet_s: float,
        ask_every_s: float = ASK_EVERY_S,
        silent_s: float = SILENT_S,
        retry_s: tuple[float, ...] = RETRY_S,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._ask_every_s = ask_every_s
        self._lost_after_s = silent_s + longest_packet_s
        self._retry_s = retry_s
        self._word_at = time.monotonic()

    @property
    def connected(self) -> bool:
        """Whether the modem is there, as far as can be told; asked by the switch and service."""
        return self._sock is not None and not self._rf_reconnecting

    def begin(self) -> bool:
        started = bool(super().begin())
        threading.Thread(target=self._watch, daemon=True, name="network-radio-watch").start()
        return started

    async def send(self, data: bytes) -> dict[str, Any] | None:
        if not self.connected:
            return None
        sent: dict[str, Any] | None = await super().send(data)
        return sent

    def check_radio_health(self) -> bool:
        worker = self._rx_thread
        if worker is not None and worker.is_alive() and not self.connected:
            return False
        return bool(super().check_radio_health())

    # What openHop calls inside.

    def _read_frame_sync(self, timeout: float = 2.0) -> tuple[int, bytes] | None:
        got: tuple[int, bytes] | None = super()._read_frame_sync(timeout)
        if got is not None:
            self._word_at = time.monotonic()
        elif self._closed_by_modem():  # openHop would ask again without a pause for 3 seconds.
            raise ConnectionError("the modem closed the connection")
        return got

    def _closed_by_modem(self) -> bool:
        sock = self._sock
        if sock is None:
            return True
        try:
            sock.settimeout(0.001)
            return bool(sock.recv(1, socket.MSG_PEEK) == b"")
        except TimeoutError:
            return False
        except OSError:
            return True

    def _dispatch_frame(self, cmd: int, payload: bytes) -> None:
        self._word_at = time.monotonic()
        super()._dispatch_frame(cmd, payload)

    async def _rf_wait_clean_async(self, timeout: float) -> bool:
        """A command waits for replies still due, but not for a lost line to come back (L4)."""
        return self.connected and bool(await super()._rf_wait_clean_async(timeout))

    def _close_sock(self) -> None:
        self._drop_unsent()
        super()._close_sock()

    def _reconnect_attempts_with_backoff(self) -> bool:
        lost_at, tries, me = time.monotonic(), 0, threading.get_ident()
        log.warning("the network radio is not connected; trying until it is")
        try:
            while not self._stop_event.wait(self._retry_s[min(tries, len(self._retry_s) - 1)]):
                _TRIES.trying[me] = "no answer"
                back = self._reopen_socket()
                why = _TRIES.trying.pop(me)
                if back and self._stop_event.is_set():
                    self._close_sock()
                    return False
                if back:
                    gone_s = time.monotonic() - lost_at
                    log.warning("the network radio is connected again, after %.0f s", gone_s)
                    return True
                if tries == 0:
                    log.warning("the network radio could not be reached: %s", why)
                tries += 1
            return False
        finally:
            _TRIES.trying.pop(me, None)

    # The sign of life.

    def _watch(self) -> None:
        asked_at = 0.0
        while not self._stop_event.wait(min(1.0, self._ask_every_s)):
            if not self.connected:
                continue
            now = time.monotonic()
            quiet_s = now - self._word_at
            if quiet_s > self._lost_after_s:
                log.warning("the network radio has not answered for %.0f s", quiet_s)
                self._end_line()
            elif quiet_s >= self._ask_every_s and now - asked_at >= self._ask_every_s:
                asked_at = now
                try:
                    self._sock_write(build_frame(CMD_PING))
                except (OSError, AttributeError):  # Closed just now, or no longer taking any.
                    self._end_line()

    def _drop_unsent(self) -> None:
        sock = self._sock
        if sock is not None:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, DROP_UNSENT)
            except OSError:
                log.debug("the line was closed already")

    def _end_line(self) -> None:
        """The reading thread sees the end, closes the line and connects again: only it may."""
        self._drop_unsent()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                log.debug("the line was closed already")
