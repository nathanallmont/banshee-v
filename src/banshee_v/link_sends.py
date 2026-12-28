"""Item 22 part 1 (docs/requirements/backbone.md): a direct message to a node the linked site hosts
goes over the link instead of the radio, and by radio as before if that is not confirmed.

What crosses is MeshCore's own encrypted packet. While one is being handed over, or one that came
over the link is being read, ELSEWHERE is set: whatever openHop sends then cannot reach the radio.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from banshee_v.known_paths import PLAIN, KnownPathSends
from banshee_v.packed_chat import PackedSends
from banshee_v.switch import ELSEWHERE

if TYPE_CHECKING:
    from openhop_core.companion.models import SentResult

log = logging.getLogger(__name__)
TXT, ACK, ADVERT = 2, 3, 4  # MeshCore's payload types.
DIRECT = 2  # MeshCore's route type: with no path, a packet that has arrived.
WAIT_S = 5.0  # The internet and the other end's 0.2 s; then it goes by radio.
# How long after each a program's message to that node counts as an answer.
ANSWERING_S = {TXT: 600.0, ADVERT: 60.0}
MAX_KEPT = 64


class Link(Protocol):
    def hosts(self, key: bytes) -> bool: ...
    def send(self, to: bytes, frm: bytes, kind: int, payload: bytes) -> bool: ...
    def crossed(self, size: int) -> None: ...
    def carry(self, router_key: bytes, packet: bytes) -> bool: ...  # Item 34, for a repeater.
    def visiting(self, packet: bytes) -> bool: ...
    def not_sent(self, why: str) -> None: ...


def packet_of(kind: int, payload: bytes) -> Any:
    from openhop_core.protocol.packet import Packet

    packet = Packet()
    packet.header = kind << 2 | DIRECT
    packet.payload, packet.payload_len = bytearray(payload), len(payload)
    return packet


def read(raw: bytes) -> tuple[int, bytes]:
    """A packet openHop built: its type and payload."""
    from openhop_core.protocol.packet import Packet

    packet = Packet()
    packet.read_from(raw)
    return int(packet.get_payload_type()), bytes(packet.payload[: packet.payload_len])


@dataclass(eq=False)
class _Over:
    """One message on its way over the link."""

    size: int = 0  # The bytes our radio would have sent.
    ack: int | None = None
    over: bool = False  # Confirmed, or gone by radio.
    task: asyncio.Task[None] | None = None


class LinkSends(PackedSends):
    """Goes in front of PackedSends, around its send, and takes in what the link brings."""

    link: Link | None = None
    automatic = False  # A program's node, which may answer by itself.

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._over: OrderedDict[tuple[bytes, int, str], _Over] = OrderedDict()
        self._wrote: OrderedDict[bytes, float] = OrderedDict()  # Until when.
        self._shown: OrderedDict[tuple[Any, ...], bool] = OrderedDict()  # And if by the link.
        self._link_advert: tuple[Any, bytes] | None = None
        self.link_adverts: dict[bytes, bytes] = {}  # The other site's, as given to this node.
        super().__init__(*args, **kwargs)

    # Sending.

    async def send_text_message(
        self,
        pub_key: bytes,
        text: str,
        txt_type: int = PLAIN,
        attempt: int = 1,
        wait_for_ack: bool = True,
        timestamp: int | None = None,
    ) -> SentResult:
        from openhop_core.companion.models import SentResult
        from openhop_core.protocol.packet_builder import PacketBuilder

        key, link = bytes(pub_key), self.link
        if link is not None and txt_type == PLAIN and not wait_for_ack:
            if timestamp is None:
                timestamp = PacketBuilder._get_timestamp()
            before = self._over.get((key, timestamp, text))
            if before is not None:
                self._end(before)  # The phone is trying again itself: by radio now.
            elif link.hosts(key) and self.contacts.get_by_key(key) is not None:
                result = await self._cross(link, key, text, attempt, timestamp)
                if result is not None:
                    return result
            if self._answering(key):
                return SentResult(success=False)
        return await super().send_text_message(
            pub_key, text, txt_type, attempt, wait_for_ack, timestamp
        )

    async def _cross(
        self, link: Link, key: bytes, text: str, attempt: int, timestamp: int
    ) -> SentResult | None:
        """The message over the link; None if it could not be handed over."""
        this = _Over()
        me = bytes(self.get_public_key())

        def way(raw: bytes) -> bool:
            kind, payload = read(raw)
            this.size = len(raw)
            return kind == TXT and link.send(key, me, kind, payload)

        self._over[key, timestamp, text] = this
        while len(self._over) > MAX_KEPT:
            self._end(self._over.popitem(last=False)[1])
        token = ELSEWHERE.set(way)
        try:  # openHop's own send: nothing to compress for, and no path to try.
            result: SentResult = await super(KnownPathSends, self).send_text_message(
                key, text, PLAIN, attempt, False, timestamp
            )
        finally:
            ELSEWHERE.reset(token)
        if this.over:
            return result  # Tried again meanwhile.
        if not result.success:
            self._end(this)
            return None
        this.ack = result.expected_ack
        if this.ack not in self._pending_ack_crcs:  # Confirmed already.
            self._crossed(this)
            return result
        this.task = asyncio.create_task(self._radio_later(this, key, text, attempt, timestamp))
        # A phone's app waits for both before it tries again.
        return replace(result, timeout_ms=int(WAIT_S * 1000) + (result.timeout_ms or 0))

    async def _radio_later(
        self, this: _Over, key: bytes, text: str, attempt: int, timestamp: int
    ) -> None:
        """AC4: the same message by radio, unless it is confirmed first."""
        await asyncio.sleep(WAIT_S)
        this.task = None  # So that ending does not cancel this.
        if this.over:
            return
        self._end(this)
        if this.ack not in self._pending_ack_crcs or self._answering(key):
            return
        log.info("a message over the site link was not confirmed; sending it by radio")
        await super().send_text_message(key, text, PLAIN, attempt, False, timestamp)

    def _answering(self, key: bytes) -> bool:
        """AC8: a program's answer to what came over the link must not go by radio, or the other
        site could make this one transmit."""
        return self.automatic and time.monotonic() < self._wrote.get(key, 0.0)

    async def _try_confirm_send(self, crc: int) -> bool:
        confirmed = bool(await super()._try_confirm_send(crc))
        if confirmed:
            for this in list(self._over.values()):
                if this.ack == crc and not this.over:
                    self._crossed(this)
        return confirmed

    def _crossed(self, this: _Over) -> None:
        self._end(this)
        if self.link is not None:
            self.link.crossed(this.size)

    @staticmethod
    def _end(this: _Over) -> None:
        this.over = True
        if this.task is not None:
            this.task.cancel()
            this.task = None

    async def stop(self) -> None:
        for this in self._over.values():
            self._end(this)
        await super().stop()

    # What the link brings.

    async def heard_by_link(
        self, kind: int, payload: bytes, frm: bytes, confirm: Callable[[bytes], object]
    ) -> None:
        """One packet for this node; its confirmation, and nothing else, goes back the same way."""

        def way(raw: bytes) -> bool:
            sent, body = read(raw)
            if sent == ACK:
                confirm(body)
            return True

        if kind != ACK:
            until = time.monotonic() + ANSWERING_S.get(kind, 0.0)
            self._wrote[frm] = max(until, self._wrote.get(frm, 0.0))
            self._wrote.move_to_end(frm)
            while len(self._wrote) > MAX_KEPT:
                self._wrote.popitem(last=False)
        token = ELSEWHERE.set(way)  # openHop's tasks for this packet start with it set.
        try:
            # Past openHop's record of packets heard: were the confirmation lost, the same message
            # by radio must be confirmed again.
            await self.node.dispatcher._dispatch(packet_of(kind, payload))
        finally:
            ELSEWHERE.reset(token)

    async def _handle_new_message(self, data: dict[str, Any]) -> None:
        """AC4: one that came both ways is shown once, however each was sent."""
        text = data.get("message_text") or data.get("text")
        this = (data.get("contact_pubkey"), data.get("timestamp"), data.get("txt_type"), text)
        by_link = ELSEWHERE.get() is not None
        before = self._shown.get(this)
        if before is not None and (before or by_link):
            return
        self._shown[this] = by_link
        while len(self._shown) > MAX_KEPT:
            self._shown.popitem(last=False)
        await super()._handle_new_message(data)

    async def advert_for_link(self) -> bytes | None:
        """AC7: this node's own signed advert; the same one until what it says changes."""
        prefs = self.prefs
        says = (prefs.node_name, prefs.advert_loc_policy, prefs.latitude, prefs.longitude)
        if self._link_advert is None or self._link_advert[0] != says:
            made: list[bytes] = []

            def way(raw: bytes) -> bool:
                made.append(read(raw)[1])
                return True

            token = ELSEWHERE.set(way)
            try:
                await self.advertise(False)
            finally:
                ELSEWHERE.reset(token)
            if not made:
                return None
            self._link_advert = (says, made[0])
        return self._link_advert[1]
