"""A radio running MeshCore's own modem software, over USB (docs/requirements/meshcore-modem.md).

openHop's driver does the talking. This checks that the radio took its settings, asks it whether
the channel is quiet before a send, waits as long as the modem itself may, and tells the switch
when it is unplugged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

from openhop_core.hardware import kiss_modem_wrapper as kiss

from banshee_v.airtime import MAX_PAYLOAD_BYTES, LoraSettings, time_on_air_s

log = logging.getLogger(__name__)

RETRY_S = 5.0  # The longest wait between tries to connect again.
SETTLE_S = 0.75  # After the port is opened, before the modem is asked anything.
# MeshCore's modem waits this many of its longest packets for a quiet channel, and gives a send
# this many times its own airtime (KISS_TX_TIMEOUT_FACTOR).
PATIENCE = 1.5
MARGIN_S = 1.0
# Take a quiet channel at once: banshee-v has already spread its sends out (item 25).
SEND_WHEN_QUIET = 255
AIRTIME_TOLERANCE = 1.01


class MeshCoreModem(kiss.KissModemWrapper):  # type: ignore[misc]  # openHop has no types.
    def __init__(
        self,
        port: str,
        *,
        lora: LoraSettings,
        frequency_hz: int,
        tx_power_dbm: int,
        settle_s: float = SETTLE_S,
        retry_s: float = RETRY_S,
        tries: int = 3,
    ) -> None:
        self._lora = lora
        self._why = ""  # Why the radio cannot be used, in words for the log.
        self._last_reading: tuple[int | None, float | None] = (None, None)
        super().__init__(
            port,
            radio_config={
                "frequency": frequency_hz,
                "bandwidth": int(lora.bandwidth_hz),
                "spreading_factor": lora.spreading_factor,
                "coding_rate": lora.coding_rate,
                "power": tx_power_dbm,
                "kiss_persistence": SEND_WHEN_QUIET,
                "reconnect_max_delay_seconds": retry_s,
                "post_connect_settle_seconds": settle_s,
            },
            connect_retries=tries,
            post_open_delay_ms=int(settle_s * 1000),
        )

    @property
    def connected(self) -> bool:
        """Whether the modem is there and set up; asked by the switch and the service."""
        return bool(self.is_connected and not self._degraded)

    def begin(self) -> bool:
        """Connect, or say plainly why not."""
        if self.connect():
            return True
        if not self._why:
            # Some boards answer only once the port says it is ready; others restart when it
            # does, so it is tried second.
            self.disconnect()
            self.usb_reset_on_connect = True
            if self.connect():
                return True
        self.disconnect()
        raise RuntimeError(
            self._why or f"the radio on {self.port} is not running MeshCore's modem software"
        )

    async def send(self, data: bytes) -> dict[str, Any] | None:
        """Sent only when the modem says so (AC5); None on any failure, as the switch expects."""
        if not self.connected:
            return None
        if not await asyncio.to_thread(self.send_frame_and_wait, data, self.wait_s(len(data))):
            return None
        return {"airtime_ms": time_on_air_s(self._lora, len(data)) * 1000}

    def wait_s(self, size: int) -> float:
        """The longest the modem may take over one packet."""
        longest = time_on_air_s(self._lora, MAX_PAYLOAD_BYTES)
        return PATIENCE * (longest + time_on_air_s(self._lora, size)) + MARGIN_S

    async def perform_cad(self, timeout: float = 1.0) -> bool:
        """The switch's channel scan (item 25), by the modem's own busy answer."""
        return await asyncio.to_thread(self._ask_busy, timeout)

    def _ask_busy(self, timeout: float) -> bool:
        with self._response_lock:  # An answer that came too late for the last question.
            late = [r for r in self._response_queue if r[0] == kiss.HW_RESP_CHANNEL_BUSY]
            for reply in late:
                self._response_queue.remove(reply)
        reply = self._send_command(kiss.HW_CMD_IS_CHANNEL_BUSY, timeout=timeout)
        if reply is None or reply[0] != kiss.HW_RESP_CHANNEL_BUSY or not reply[1]:
            raise TimeoutError("the modem did not say whether the channel is busy")
        return bool(reply[1][0])

    # The switch reads a packet's signal after it is given the packet, so it is kept with it.

    def set_rx_callback(self, callback: Callable[[bytes], None] | None) -> None:
        if callback is None:
            super().set_rx_callback(None)
            return

        def heard(data: bytes, rssi: int, snr: float) -> None:
            if self.on_frame_received is not heard:  # Let go of while this one was on its way.
                return
            self._last_reading = (rssi, snr) if rssi != -999 else (None, None)
            callback(data)

        with contextlib.suppress(RuntimeError):  # No loop: then called on a thread of its own.
            self.set_event_loop(asyncio.get_running_loop())
        super().set_rx_callback(heard)

    def get_last_rssi(self) -> int | None:
        return self._last_reading[0]

    def get_last_snr(self) -> float | None:
        return self._last_reading[1]

    # What openHop calls inside, at the start and after each break.

    def _open_serial_and_start_threads(self) -> bool:
        self.tx_buffer.clear()  # Nothing from before a break goes out after it (AC6).
        return bool(super()._open_serial_and_start_threads())

    def _note_open_failure(self, exc: BaseException) -> None:
        self._why = f"cannot open the radio on {self.port}: {exc}"
        super()._note_open_failure(exc)

    def _run_post_connect_handshake(self) -> bool:
        if not super()._run_post_connect_handshake():
            return False
        before, self._why = self._why, self._not_as_asked()
        if self._why and self._why != before:
            log.error("%s", self._why)
        return not self._why

    def _not_as_asked(self) -> str:
        """AC2, AC4: what the radio did not take, or nothing."""
        asked = self.radio_config
        has = {**(self.get_radio_config() or {}), "power": self.get_tx_power()}
        names = {
            "frequency": "frequency",
            "bandwidth": "bandwidth",
            "spreading_factor": "spreading factor",
            "coding_rate": "coding rate",
            "power": "transmit power",
        }
        wrong = [name for key, name in names.items() if has.get(key) != asked[key]]
        if wrong:
            return f"the radio on {self.port} did not take its {', '.join(wrong)}"
        airtime_ms = self.get_airtime(MAX_PAYLOAD_BYTES)
        counted_ms = time_on_air_s(self._lora, MAX_PAYLOAD_BYTES) * 1000
        if airtime_ms is None or airtime_ms > counted_ms * AIRTIME_TOLERANCE:
            return (
                f"the modem software on {self.port} sends for longer than banshee-v counts, "
                "so the airtime limit would not hold"
            )
        return ""
