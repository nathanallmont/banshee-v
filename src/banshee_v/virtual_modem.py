"""A virtual openHop modem: a guest openHop process uses it as its radio, through the switch."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import struct
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from banshee_v.airtime import MAX_PAYLOAD_BYTES, LoraSettings, time_on_air_s
from banshee_v.classes import CHAT
from banshee_v.switch import LOCAL_RSSI_DBM, LOCAL_SNR_DB, VirtualRadio

log = logging.getLogger(__name__)

# A repeater's airtime in any minute, by its virtual modem: openhop_repeater's own figure for what
# it relays here, and as much again and more for the linked site's (item 34 AC10).
LOCAL_MINUTE_S = 3.6
VISITING_MINUTE_S = 6.0
# AC12: the console's word for why the radio did not send one of the linked site's.
NOT_SENT = {
    "over_budget": "airtime",
    "never_fits": "airtime",
    "queue_full": "too_many",
    "skipped": "not_needed",
}

SYNC = 0xAA
MAX_FRAME_PAYLOAD = 287
CONFIG = struct.Struct("<IIBBbHB")
STATUS = struct.Struct("<IIIIhhhbB")
# Commands (openHop modem protocol); replies share the request's number where noted.
AUTH, AUTH_OK = 0x50, 0x51
PING = 0xFF  # The reply, PONG, is also 0xFF.
SET_CONFIG, GET_CONFIG, CONFIG_RESP = 0x10, 0x11, 0x12
TX_REQUEST, TX_DONE, TX_FAIL = 0x01, 0x02, 0x03
RX_PACKET = 0x04
STATUS_REQ, STATUS_RESP = 0x20, 0x21
NOISE_REQ, NOISE_RESP = 0x22, 0x23
CAD_REQUEST, CAD_RESP = 0x30, 0x32
RX_START, RX_STARTED = 0x31, 0x33
SET_CAD_PARAMS, CAD_PARAMS_RESP = 0x34, 0x35
GET_RF_CAPS, RF_CAPS_RESP = 0x14, 0x15
RF_CONTROLS = frozenset({0x16, 0x17, 0x19, 0x1A, 0x1C, 0x1D})
GET_VERSION, VERSION_RESP = 0x70, 0x71
ERROR = 0xFE
ERR_INVALID_CMD, ERR_INVALID_CONFIG, ERR_UNAUTHORIZED, ERR_UNSUPPORTED = 0x02, 0x06, 0x09, 0x0F
# Reported when no reading exists; the real modem's noise floor is not shared with guests.
NOISE_UNKNOWN_X10 = -1200
VERSION = b"banshee-v"


def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE, as the openHop modem protocol uses."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def frame(cmd: int, payload: bytes = b"") -> bytes:
    header = struct.pack("<BH", cmd, len(payload))
    return bytes([SYNC]) + header + payload + struct.pack("<H", crc16(header + payload))


@dataclass(frozen=True)
class ModemConfig:
    """What the real radio is set to; guests must ask for exactly this."""

    lora: LoraSettings
    frequency_hz: int
    tx_power_dbm: int
    sync_word: int

    def packed(self) -> bytes:
        return CONFIG.pack(
            self.frequency_hz,
            int(self.lora.bandwidth_hz),
            self.lora.spreading_factor,
            self.lora.coding_rate,
            self.tx_power_dbm,
            self.sync_word,
            self.lora.preamble_symbols,
        )

    def matches(self, payload: bytes) -> bool:
        if len(payload) < CONFIG.size:
            return False
        freq, bw, sf, cr, _power, sync, preamble = CONFIG.unpack_from(payload)
        lora = self.lora
        return (freq, bw, sf, cr, sync, preamble) == (
            self.frequency_hz,
            int(lora.bandwidth_hz),
            lora.spreading_factor,
            lora.coding_rate,
            self.sync_word,
            lora.preamble_symbols,
        )


class _Minute:
    """At most so much airtime in any minute."""

    def __init__(self, limit_s: float, clock: Callable[[], float]) -> None:
        self._limit_s, self._clock = limit_s, clock
        self._sent: deque[tuple[float, float]] = deque()

    def fits(self, airtime_s: float) -> bool:
        while self._sent and self._sent[0][0] <= self._clock() - 60:
            self._sent.popleft()
        return sum(s for _, s in self._sent) + airtime_s <= self._limit_s

    def note(self, airtime_s: float) -> None:
        self._sent.append((self._clock(), airtime_s))


@dataclass
class _Link:
    """One connection to the modem port; it serves the guest only once it gives the token."""

    writer: asyncio.StreamWriter
    authed: bool = False
    configured: bool = False


class VirtualModem:
    """Serves one guest on 127.0.0.1; a connection that gives the token replaces the old one
    (console security AC1), so nothing else on the host can knock the guest off."""

    def __init__(
        self,
        radio: VirtualRadio,
        config: ModemConfig,
        *,
        token: str,
        port: int,
        tx_filter: Callable[[bytes], bool] | None = None,
        wanted: Callable[[bytes], bool] | None = None,
        carry: Callable[[bytes], bool] | None = None,
        visiting: Callable[[bytes], bool] | None = None,
        not_sent: Callable[[str], None] | None = None,
        minute_s: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not token:
            raise ValueError("a virtual modem needs a token")
        self._radio = radio
        self._config = config
        self._token = token.encode()
        self._port = port
        self._tx_filter = tx_filter
        self._wanted = wanted  # Item 18: relays not worth sending are skipped, not refused.
        self._carry = carry  # Item 34: True for one that crossed to the other site instead.
        self._visiting = visiting  # And for one that came from there.
        self._not_sent = not_sent  # Told why, when such a one is not sent.
        self._local = None if minute_s is None else _Minute(minute_s, clock)
        self._theirs = _Minute(VISITING_MINUTE_S, clock)
        self._server: asyncio.Server | None = None
        self._active: _Link | None = None
        self._open: set[asyncio.StreamWriter] = set()  # Every connection, signed in or not.
        self._stopped = False
        self._started = time.monotonic()
        self.refused = 0
        self.address: tuple[str, int] = ("127.0.0.1", port)

    @property
    def ready(self) -> bool:
        """True once a guest has signed in and asked for the right radio settings."""
        return self._active is not None and self._active.configured

    async def start(self) -> None:
        self._radio.set_rx_callback(self._on_rx)
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self._port)

    async def stop(self) -> None:
        self._radio.set_rx_callback(None)
        self._stopped = True
        if self._server is not None:
            self._server.close()
            # The server waits for every connection to end: one nobody closes would hold it up.
            for writer in list(self._open):
                writer.transport.abort()
            await self._server.wait_closed()
        self._server, self._active = None, None

    def _on_rx(self, data: bytes, rssi: int | None = None, snr: float | None = None) -> None:
        active = self._active
        if active is None or not active.configured:
            return
        r = rssi if rssi is not None else 0
        s = round((snr if snr is not None else 0.0) * 10)
        active.writer.write(frame(RX_PACKET, struct.pack("<hhh", r, s, r) + data))

    def hear(self, packet: bytes) -> None:
        """Item 34: one from the other site's repeater, as if this guest had heard it."""
        self._on_rx(packet, LOCAL_RSSI_DBM, LOCAL_SNR_DB)

    def _crossed(self, packet: bytes) -> bool:
        try:
            return self._carry is not None and self._carry(packet)
        except Exception:
            log.exception("passing a packet to the site link failed; sending it by radio")
            return False

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._stopped:  # It came in just as the modem stopped.
            writer.transport.abort()
            return
        self._open.add(writer)
        link = _Link(writer)
        buffer = bytearray()
        try:
            while chunk := await reader.read(4096):
                buffer += chunk
                for cmd, payload in _parse(buffer):
                    reply = await self._handle(link, cmd, payload)
                    if reply is not None:
                        writer.write(reply)
                        await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            if self._active is link:
                self._active = None
            self._open.discard(writer)
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    async def _handle(self, link: _Link, cmd: int, payload: bytes) -> bytes | None:
        if cmd == AUTH:
            link.authed = hmac.compare_digest(payload, self._token)
            if not link.authed:
                log.warning("guest on port %d gave a wrong token", self._port)
                return frame(ERROR, bytes([ERR_UNAUTHORIZED]))
            if self._active is not None and self._active is not link:
                self._active.writer.close()  # The guest reconnected: the old link goes.
            self._active = link
            return frame(AUTH_OK)
        if not link.authed:
            return frame(ERROR, bytes([ERR_UNAUTHORIZED]))
        if cmd == PING:
            return frame(PING)
        if cmd == SET_CONFIG:
            link.configured = self._config.matches(payload)
            if not link.configured:
                log.warning("guest on port %d asked for other radio settings", self._port)
                return frame(ERROR, bytes([ERR_INVALID_CONFIG]))
            return frame(CONFIG_RESP, self._config.packed())
        if cmd == GET_CONFIG:
            return frame(CONFIG_RESP, self._config.packed())
        if not link.configured:
            return frame(ERROR, bytes([ERR_INVALID_CONFIG]))
        return await self._handle_running(cmd, payload)

    async def _handle_running(self, cmd: int, payload: bytes) -> bytes | None:
        if cmd == TX_REQUEST:
            return await self._transmit(payload)
        if cmd == CAD_REQUEST:
            return frame(CAD_RESP, b"\x00")  # The real modem listens before it talks.
        if cmd == RX_START:
            return frame(RX_STARTED)
        if cmd == STATUS_REQ:
            return frame(STATUS_RESP, self._status())
        if cmd == NOISE_REQ:
            return frame(NOISE_RESP, struct.pack("<h", NOISE_UNKNOWN_X10))
        if cmd == SET_CAD_PARAMS:
            return frame(CAD_PARAMS_RESP, payload[:4])
        if cmd == GET_RF_CAPS:
            return frame(RF_CAPS_RESP, struct.pack("<I", 0))
        if cmd == GET_VERSION:
            return frame(VERSION_RESP, VERSION)
        if cmd in RF_CONTROLS:
            return frame(ERROR, bytes([ERR_UNSUPPORTED]))
        return frame(ERROR, bytes([ERR_INVALID_CMD]))

    async def _transmit(self, packet: bytes) -> bytes:
        if not 1 <= len(packet) <= MAX_PAYLOAD_BYTES:
            return frame(TX_FAIL)
        airtime_us = round(time_on_air_s(self._config.lora, len(packet)) * 1_000_000)
        # Before the send rule: our own nodes' packets are not relayed here, but may cross.
        if self._crossed(packet):
            return frame(TX_DONE, struct.pack("<I", airtime_us))
        visiting = self._visiting is not None and self._visiting(packet)
        if self._tx_filter is not None and not self._tx_filter(packet):
            self.refused += 1
            self._say(visiting, "heard")
            log.warning("guest on port %d: packet refused by its send rule", self._port)
            return frame(TX_FAIL)
        if self._wanted is not None and not self._wanted(packet):
            self._say(visiting, "not_needed")
            return frame(TX_FAIL)
        minute, airtime_s = self._theirs if visiting else self._local, airtime_us / 1_000_000
        if minute is not None and not minute.fits(airtime_s):
            log.info("a repeater's packet dropped: its airtime for this minute is used")
            self._say(visiting, "airtime")
            return frame(TX_FAIL)
        klass = CHAT if visiting else None
        if await self._radio.send(packet, self._wanted, klass, visiting=visiting) is None:
            result = self._radio.last_result
            self._say(visiting, NOT_SENT.get(result.reason if result else "failed", "radio"))
            return frame(TX_FAIL)
        if minute is not None:
            minute.note(airtime_s)
        return frame(TX_DONE, struct.pack("<I", airtime_us))

    def _say(self, visiting: bool, why: str) -> None:
        if visiting and self._not_sent is not None:
            self._not_sent(why)

    def _status(self) -> bytes:
        radio: Any = self._radio
        return STATUS.pack(
            int(time.monotonic() - self._started),
            radio.packets_in,
            radio.packets_out,
            0,
            radio.get_last_rssi(),
            round(radio.get_last_snr() * 10),
            NOISE_UNKNOWN_X10,
            0,
            0,
        )


def _parse(buffer: bytearray) -> list[tuple[int, bytes]]:
    """Take every complete, valid frame off the front of the buffer."""
    frames: list[tuple[int, bytes]] = []
    while True:
        start = buffer.find(SYNC)
        if start < 0:
            buffer.clear()
            return frames
        del buffer[:start]
        if len(buffer) < 6:
            return frames
        cmd, length = struct.unpack_from("<BH", buffer, 1)
        if length > MAX_FRAME_PAYLOAD:
            del buffer[:1]
            continue
        end = 4 + length + 2
        if len(buffer) < end:
            return frames
        body = bytes(buffer[1 : 4 + length])
        (crc,) = struct.unpack_from("<H", buffer, 4 + length)
        if crc == crc16(body):
            frames.append((cmd, bytes(buffer[4 : 4 + length])))
            del buffer[:end]
        else:
            del buffer[:1]
