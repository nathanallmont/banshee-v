"""A stand-in for openHop's USB modem radio: records sends and lets tests inject receptions."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any


class FakeRadio:
    def __init__(self, *, send_s: float = 0.0) -> None:
        self.sent: list[bytes] = []
        self.rx_callback: Callable[[bytes], None] | None = None
        self.last_rssi: Any = -90
        self.last_snr: Any = 7.5
        self.fail_next = False
        self.raise_next = False
        self.send_s = send_s
        self.in_flight = 0
        self.max_in_flight = 0

    async def send(self, data: bytes) -> dict[str, object] | None:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.send_s)
            if self.raise_next:
                self.raise_next = False
                raise OSError("modem gone")
            if self.fail_next:
                self.fail_next = False
                return None
            self.sent.append(data)
            return {"airtime_ms": 1.0}
        finally:
            self.in_flight -= 1

    def set_rx_callback(self, callback: Callable[[bytes], None] | None) -> None:
        self.rx_callback = callback

    def get_last_rssi(self) -> Any:
        return self.last_rssi

    def get_last_snr(self) -> Any:
        return self.last_snr

    def hear(self, data: bytes, rssi: Any = -90, snr: Any = 7.5) -> None:
        """Simulate the modem receiving a frame: set the readings, then call back."""
        self.last_rssi = rssi
        self.last_snr = snr
        assert self.rx_callback is not None
        self.rx_callback(data)
