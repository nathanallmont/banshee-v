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
# The modem drops an answer when two frames already wait for the port, so it is asked again.
ASKS = 3
ANSWER_S = 2.0


class MeshCoreModem(kiss.KissModemWrapper):  # type: ignore[misc]  # openHop has no types.
    usb_reset_on_connect: bool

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
        self._refused = False  # Trying again would not help: it is for the owner to put right.
        self._open_failed = self._answered = False
        self._holds_one = False  # The modem may still have a packet from before.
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

    @property
    def lacks_amplifier(self) -> bool:
        """Whether the board has said that it has no receive amplifier to set."""
        known = self.modem_capabilities
        return known is not None and not known & kiss.HW_CAP_FEM_RX_GAIN

    def begin(self) -> bool:
        """Connect, or start as lost and go on trying; raise only for what the owner must fix."""
        for _ in range(2):  # Without the port's ready signal, then with it.
            self._why, self._refused = "", False
            if self.connect():
                return True
            if self._why:
                break
            self.disconnect()
        if self._refused:
            self.disconnect()
            raise RuntimeError(self._why)
        self._degraded = True
        self._start_reconnect_worker()
        return True

    def check_radio_health(self) -> bool:
        """Lost only after several pings without an answer: a busy modem may drop one."""
        for _ in range(ASKS):
            if not self.connected:
                return False
            reply = self._send_command(kiss.HW_CMD_PING, timeout=ANSWER_S)
            if reply is not None and reply[0] == kiss.HW_RESP_PONG:
                return True
        self._mark_serial_failure("the modem did not answer")
        return False

    async def send(self, data: bytes) -> dict[str, Any] | None:
        """Sent only when the modem says so (AC5); None on any failure, as the switch expects."""
        for _ in range(2):
            if not self.connected:
                return None
            held = self._holds_one
            wait_s = self.wait_s(MAX_PAYLOAD_BYTES if held else len(data))
            sent = await asyncio.to_thread(self.send_frame_and_wait, data, wait_s)
            answered = sent or self._tx_done_result is not None
            self._holds_one = not answered
            if held and answered and self._tx_busy_seen:
                # The modem was still sending one from before: it dropped this one, and what it
                # reported was the other.
                log.info("the modem was busy with an earlier packet; sending again")
                continue
            return {"airtime_ms": time_on_air_s(self._lora, len(data)) * 1000} if sent else None
        return None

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

    def _send_command(
        self, sub_cmd: int, data: bytes = b"", timeout: float = kiss.RESPONSE_TIMEOUT
    ) -> tuple[int, bytes] | None:
        """One lost answer is not a refusal; pings and scans are asked again by who sends them."""
        if sub_cmd in (kiss.HW_CMD_PING, kiss.HW_CMD_IS_CHANNEL_BUSY):
            reply: tuple[int, bytes] | None = super()._send_command(sub_cmd, data, timeout)
            return reply
        if sub_cmd not in self._SETHW_FRESH_REPLY_ONLY:  # Those may wait for a send to end.
            timeout = min(timeout, ANSWER_S)
        for _ in range(ASKS):
            reply = super()._send_command(sub_cmd, data, timeout)
            if reply is not None:
                return reply
            with self._response_lock:  # Else openHop holds all back until the lost one comes.
                self._stale_state_replies.clear()
                self._stale_state_drained.set()
        return None

    def _open_serial_and_start_threads(self) -> bool:
        self.tx_buffer.clear()  # Nothing from before a break goes out after it (AC6).
        self._open_failed = False
        if super()._open_serial_and_start_threads():
            self._answered = True
            return True
        if not (self._open_failed or self._answered or self._is_stopping()):
            # Some boards answer only once the port says it is ready; others restart when it
            # does, so it is tried second, and in turn until the radio has answered once.
            if self.usb_reset_on_connect:
                self._cannot(
                    f"the radio on {self.port} is not running MeshCore's modem software",
                    refused=True,
                )
            self.usb_reset_on_connect = not self.usb_reset_on_connect
        return False

    def _note_open_failure(self, exc: BaseException) -> None:
        self._open_failed = True
        self._why, self._refused = f"cannot open the radio on {self.port}: {exc}", False
        super()._note_open_failure(exc)  # It logs this, and not at every try.

    def _run_post_connect_handshake(self) -> bool:
        self._holds_one = True
        if not super()._run_post_connect_handshake():
            if not self._is_stopping():
                self._cannot(f"the radio on {self.port} could not be given its settings")
            return False
        return self._as_asked()

    def _cannot(self, why: str, *, refused: bool = False) -> bool:
        if why != self._why:  # Said once, not at every try.
            log.error("%s", why)
        self._why, self._refused = why, refused
        return False

    def _as_asked(self) -> bool:
        """AC2, AC4: whether the radio took what it was asked.

        MeshCore's modem gives back the numbers it was sent, whatever its radio did with them.
        Only the airtime comes from the radio itself, so a frequency or power that the radio
        refused cannot be seen from here.
        """
        asked = self.radio_config
        has, power = self.get_radio_config(), self.get_tx_power()
        airtime_ms = self.get_airtime(MAX_PAYLOAD_BYTES)
        if has is None or power is None or airtime_ms is None or self.modem_capabilities is None:
            return self._cannot(f"the radio on {self.port} did not say what its settings are")
        names = {
            "frequency": "frequency",
            "bandwidth": "bandwidth",
            "spreading_factor": "spreading factor",
            "coding_rate": "coding rate",
            "power": "transmit power",
        }
        has = {**has, "power": power}
        wrong = [name for key, name in names.items() if has[key] != asked[key]]
        if wrong:
            return self._cannot(
                f"the radio on {self.port} did not take its {', '.join(wrong)}", refused=True
            )
        counted_ms = time_on_air_s(self._lora, MAX_PAYLOAD_BYTES) * 1000
        if airtime_ms > counted_ms * AIRTIME_TOLERANCE:
            return self._cannot(
                f"the modem software on {self.port} sends for longer than banshee-v counts, "
                "so the airtime limit would not hold",
                refused=True,
            )
        if airtime_ms + 1 < counted_ms / AIRTIME_TOLERANCE:  # It gives whole milliseconds.
            return self._cannot(
                f"the radio on {self.port} did not take its settings: it sends for a shorter "
                "time than they give",
                refused=True,
            )
        amplifier = asked.get("fem_rx_gain")  # Kept by openHop once it has been set.
        is_set = self.applied_hardware_config.get("fem_rx_gain") == amplifier
        if amplifier is not None and not self.lacks_amplifier and not is_set:
            return self._cannot(f"the receive amplifier on {self.port} was not set")
        self._why, self._refused = "", False
        return True
