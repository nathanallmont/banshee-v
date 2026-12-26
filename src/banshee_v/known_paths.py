"""Item 31 (docs/requirements/known-path-first.md): the first message to someone goes along the
route the link map knows, instead of to everyone.

MeshCore learns a path from the answer to a flood. Until then our companions and apps try the
map's route: the path is lent to openHop's send, never stored, so the contact list holds only
paths that have worked. Not confirmed in time, the same message is flooded, as it would have been.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from banshee_v.repeater_checks import signal_levels
from banshee_v.route_map import RouteMap

if TYPE_CHECKING:
    from openhop_core.companion.companion_radio import CompanionRadio as _Base
    from openhop_core.companion.models import SentResult
else:
    _Base = object

log = logging.getLogger(__name__)
HOLD_S = 24 * 3600.0  # AC5: after a failure, how long that person's messages flood as before.
MAX_FAILED = 1000
PLAIN = 0
# MeshCore adds an attempt over 3 to the end of the text, so repeaters do not take the second try
# for a copy of the first; its low two bits, and so its confirmation, stay those of the first.
SECOND_TRY = 0x80
MAX_TEXT_BYTES = 158  # With that attempt in it.


def wait_s(direct_s: float, flood_s: float) -> float:
    """How long to wait for a confirmation. Someone with no path to us floods theirs."""
    return max(direct_s, flood_s)


class KnownPaths:
    """The map's routes, and whose have failed; one for the service."""

    def __init__(
        self,
        routes: RouteMap,
        *,
        held_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._routes = routes
        self.held_s = held_s  # The longest a Bulk packet waits for a quiet channel.
        self._clock = clock
        self._failed: deque[tuple[float, bytes]] = deque(maxlen=MAX_FAILED)

    def route(self, key: bytes, spreading_factor: int) -> bytes | None:
        """AC1, AC2: the path to a node as openHop holds one: a length byte, then the hashes."""
        try:
            if any(failed == key for _, failed in self._recent(HOLD_S)):
                return None
            hops = self._routes.route_to(key.hex(), signal_levels(spreading_factor)["ok"])
            if hops is None:
                return None
            size = len(hops[0]) // 2 if hops else 1
            path = bytes.fromhex("".join(hops))
            if len(hops) > 63 or len(path) > 64 or len(path) != size * len(hops):
                return None
            return bytes([(size - 1) << 6 | len(hops)]) + path
        except Exception:  # AC7: the message goes as it always did.
            log.exception("the route map could not be read")
            return None

    def failed(self, key: bytes) -> None:
        self._failed.append((self._clock(), key))

    def failures(self, window_s: float) -> int:
        return len(self._recent(window_s))

    def _recent(self, window_s: float) -> list[tuple[float, bytes]]:
        cutoff = self._clock() - window_s
        return [entry for entry in self._failed if entry[0] > cutoff]


@dataclass(eq=False)
class _Try:
    """One message on its way along a path not proven yet."""

    path: bytes
    timestamp: int
    ack: int | None = None
    wait_s: float = 0.0
    task: asyncio.Task[None] | None = None


class KnownPathSends(_Base):  # type: ignore[misc]
    """Goes in front of openHop's companion, around its send."""

    paths: KnownPaths | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._tries: dict[bytes, _Try] = {}
        self._lent: tuple[Any, _Try, int, Any] | None = None
        super().__init__(*args, **kwargs)

    async def send_text_message(
        self,
        pub_key: bytes,
        text: str,
        txt_type: int = PLAIN,
        attempt: int = 1,
        wait_for_ack: bool = True,
        timestamp: int | None = None,
    ) -> SentResult:
        from openhop_core.protocol.packet_builder import PacketBuilder

        key = bytes(pub_key)
        under_way = self._tries.get(key)
        if under_way is not None and under_way.timestamp == timestamp:
            self._give_up(key, under_way)  # AC6: the app is trying again itself.
        path = None
        if txt_type == PLAIN and not wait_for_ack and len(text.encode()) <= MAX_TEXT_BYTES:
            path = self._path_for(key)
        if path is None:
            return await super().send_text_message(
                pub_key, text, txt_type, attempt, wait_for_ack, timestamp
            )
        if timestamp is None:
            timestamp = PacketBuilder._get_timestamp()
        this = self._tries[key] = _Try(path, timestamp)
        proxy = self.contacts.get_proxy_by_key(key)
        self._lent = (proxy, this, proxy.out_path_len, proxy.out_path)
        proxy.out_path_len, proxy.out_path = path[0], list(path[1:])
        try:
            # openHop builds the packet before it first waits, so nothing else sees the path.
            result = await super().send_text_message(
                pub_key, text, txt_type, attempt, wait_for_ack, timestamp
            )
        except BaseException:
            self._drop(key, this)
            raise
        finally:
            self._take_back(this)
        if self._tries.get(key) is not this:
            return result  # Tried again meanwhile.
        if not result.success:
            self._drop(key, this)
            return result
        if result.expected_ack not in self._pending_ack_crcs:  # Confirmed already.
            self._drop(key, this)
            await self._learn(key, this)
            return result
        this.ack = result.expected_ack
        this.task = asyncio.create_task(
            self._flood_later(key, this, text, attempt, this.wait_s + self._queued_for_s())
        )
        # A phone's app waits for both before it tries again.
        waits_ms = int(this.wait_s * 1000) + (result.timeout_ms or 0)
        return replace(result, timeout_ms=waits_ms)

    def _path_for(self, key: bytes) -> bytes | None:
        contact = self.contacts.get_by_key(key)
        if self.paths is None or contact is None or contact.out_path_len >= 0:
            return None
        if key in self._tries or self.contacts.get_proxy_by_key(key) is None:
            return None
        return self.paths.route(key, int(self._radio_config.get("spreading_factor", 8)))

    def _apply_path_hash_mode(self, pkt: Any) -> None:
        super()._apply_path_hash_mode(pkt)
        if self._lent is not None:  # The packet is built: the path has done its work.
            proxy, this, *_ = self._lent
            direct_s = self._response_timeout_s(pkt, proxy)
            self._take_back(this)
            this.wait_s = wait_s(direct_s, self._flood_timeout_s(pkt))

    def _flood_timeout_s(self, pkt: Any) -> float:
        from openhop_core.companion.timing import response_timeout_ms

        radio = self._radio_config
        return float(
            response_timeout_ms(
                raw_length=pkt.get_raw_length(),
                is_flood=True,
                out_path_len=-1,
                sf=int(radio.get("spreading_factor", 8)),
                bw_hz=int(radio.get("bandwidth", 62_500)),
                cr=int(radio.get("coding_rate", 8)),
            )
            / 1000
        )

    def _take_back(self, this: _Try) -> None:
        if self._lent is not None and self._lent[1] is this:
            proxy, _, length, path = self._lent
            proxy.out_path_len, proxy.out_path = length, path
            self._lent = None

    def _queued_for_s(self) -> float:
        """How much longer the packet just sent may wait in our queue."""
        return 0.0

    async def _flood_later(
        self, key: bytes, this: _Try, text: str, attempt: int, after_s: float
    ) -> None:
        """AC3: the same message to everyone, unless it is confirmed first."""
        await asyncio.sleep(after_s)
        if self._tries.get(key) is not this:
            return
        this.task = None  # So that giving up does not cancel this.
        if this.ack not in self._pending_ack_crcs:  # Its send was withdrawn.
            self._drop(key, this)
            return
        self._give_up(key, this)
        log.info("a message along a known path was not confirmed; flooding it")
        await super().send_text_message(
            key, text, PLAIN, self._second_try(key, this, attempt), False, this.timestamp
        )

    def _second_try(self, _key: bytes, _this: _Try, attempt: int) -> int:
        return SECOND_TRY | (attempt & 0x7F)

    async def _try_confirm_send(self, crc: int) -> bool:
        confirmed = bool(await super()._try_confirm_send(crc))
        if confirmed:
            for key, this in list(self._tries.items()):
                if this.ack == crc:
                    self._drop(key, this)
                    await self._learn(key, this)
        return confirmed

    async def _learn(self, key: bytes, this: _Try) -> None:
        """AC4: it worked, so it is this contact's path, unless MeshCore has learnt one since."""
        contact = self.contacts.get_by_key(key)
        if contact is not None and contact.out_path_len < 0:
            await self._on_contact_path_updated(key, this.path[0], this.path[1:])

    def _give_up(self, key: bytes, this: _Try) -> None:
        self._drop(key, this)
        if self.paths is not None:
            self.paths.failed(key)

    def _drop(self, key: bytes, this: _Try) -> None:
        if self._tries.get(key) is this:
            del self._tries[key]
        if this.task is not None:
            this.task.cancel()

    async def stop(self) -> None:
        for key, this in list(self._tries.items()):
            self._drop(key, this)
        await super().stop()
