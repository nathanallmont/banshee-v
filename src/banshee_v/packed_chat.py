"""Item 28 (docs/requirements/compressed-chat.md): direct messages between banshee-v chat nodes
go compressed, inside MeshCore's own encryption.

A text type MeshCore does not use carries them; a node that does not know it drops the message. So
one that is not confirmed goes again as plain text. The receiver puts the plain packet back before
openHop reads it: confirming, paths and duplicates are then MeshCore's own.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from banshee_v import known_paths, notes, text_model
from banshee_v.known_paths import PLAIN, KnownPathSends

if TYPE_CHECKING:
    from openhop_core.companion.models import SentResult

log = logging.getLogger(__name__)
PACKED = 62  # The text type: compressed with model 1. MeshCore uses 0 to 3 of 63.
MODEL = notes.MODEL
MAX_TEXT_BYTES = 160  # MeshCore's own limit.
BLOCK = 16  # The cipher's: a message takes whole blocks.
HEAD = 5  # Time and flags, ahead of the text.
CHAT_NODE = 1
HOLD_S = 24 * 3600.0
MAX_MISSES = 3  # In a row, for a node that has read one before.
MAX_NODES = 1000
MAX_KEPT = 64  # Messages remembered, so the phone sending one again is seen.


def pack(text: str) -> bytes | None:
    """The text compressed, or None if the message would take no fewer blocks."""
    plain = text.encode()
    if not plain or b"\0" in plain or len(plain) > MAX_TEXT_BYTES:
        return None
    if _blocks(1) >= _blocks(len(plain)):
        return None
    packed = text_model.squeeze(MODEL, plain)
    return packed if _blocks(len(packed)) < _blocks(len(plain)) else None


def unpack(packed: bytes) -> bytes:
    """The text; zeros the cipher added at the end change nothing. ModelError if it is not one."""
    plain = text_model.expand(MODEL, packed, MAX_TEXT_BYTES)
    if not plain:
        raise text_model.ModelError("no text")
    return plain


def _blocks(text_bytes: int) -> int:
    return -(-(HEAD + text_bytes) // BLOCK)


class PackedPeers:
    """Who can read compressed messages, as far as we know; one for the service, in memory."""

    def __init__(
        self,
        runs_banshee: Callable[[bytes], bool],
        *,
        saved: Callable[[int, int], None] = lambda _before, _after: None,
        read: Callable[[bytes], None] = lambda _key: None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runs_banshee = runs_banshee  # By its advert, or because it is ours.
        self.saved, self.read = saved, read  # Told of each one confirmed, and each one received.
        self._clock = clock
        self._misses: OrderedDict[bytes, int] = OrderedDict()  # Of those that have read one.
        self._held: OrderedDict[bytes, float] = OrderedDict()  # Until when they get plain text.

    def may(self, key: bytes) -> bool:
        return self._runs_banshee(key) and self._held.get(key, 0.0) <= self._clock()

    def proven(self, key: bytes) -> bool:
        return key in self._misses

    def works(self, key: bytes) -> None:
        self._held.pop(key, None)
        self._keep(self._misses, key, 0)

    def missed(self, key: bytes) -> None:
        misses = self._misses.get(key, MAX_MISSES) + 1
        if misses < MAX_MISSES:
            self._misses[key] = misses
            return
        self._misses.pop(key, None)
        self._keep(self._held, key, self._clock() + HOLD_S)

    @staticmethod
    def _keep(where: OrderedDict[bytes, Any], key: bytes, value: Any) -> None:
        where[key] = value
        where.move_to_end(key)
        while len(where) > MAX_NODES:
            where.popitem(last=False)


@dataclass(eq=False)
class _Packed:
    """One message that went compressed."""

    key: bytes
    timestamp: int
    text: str
    body: bytes  # What is encrypted in place of openHop's.
    proxy: Any
    before: int = 0  # The packet's bytes as text, and as sent.
    after: int = 0
    wait_s: float = 0.0
    ack: int | None = None
    over: bool = False  # Confirmed, or gone as plain text.
    task: asyncio.Task[None] | None = None


class PackedSends(KnownPathSends):
    """Goes in front of KnownPathSends, around its send, and around openHop's reading of texts."""

    packed: PackedPeers | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._gone: OrderedDict[tuple[bytes, int], _Packed] = OrderedDict()
        self._building: _Packed | None = None
        self._timing: _Packed | None = None
        super().__init__(*args, **kwargs)
        if self.packed is not None:
            from openhop_core.protocol.constants import PAYLOAD_TYPE_TXT_MSG

            dispatcher = self.node.dispatcher
            reader = _Reader(dispatcher.text_message_handler, self._identity, self.packed)
            dispatcher.register_handler(PAYLOAD_TYPE_TXT_MSG, reader, local_delivery=True)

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
        again = None if timestamp is None else self._gone.get((key, timestamp))
        body = None
        if again is not None:  # AC6: most likely the phone trying again itself.
            under_way = self._tries.get(key)
            if again.text != text:
                pass  # Another message in the same second: that one goes on, this one is plain.
            elif under_way is not None and under_way.timestamp == timestamp:
                self._stop(again)  # Known path first counts it against the path.
            else:
                self._miss(again)
        elif txt_type == PLAIN and not wait_for_ack and 0 <= attempt <= 3:
            body = self._body_for(key, text)
        if body is None:
            return await super().send_text_message(
                pub_key, text, txt_type, attempt, wait_for_ack, timestamp
            )
        if timestamp is None:
            timestamp = PacketBuilder._get_timestamp()
        flags = PACKED << 2 | attempt
        this = _Packed(
            key,
            timestamp,
            text,
            PacketBuilder._pack_timestamp_data(timestamp, flags, body),
            self.contacts.get_proxy_by_key(key),
        )
        self._gone[key, timestamp] = this
        while len(self._gone) > MAX_KEPT:
            self._stop(self._gone.popitem(last=False)[1])
        self._building = self._timing = this
        try:
            # openHop builds the packet before it first waits, so no other send takes this one's.
            result = await super().send_text_message(
                pub_key, text, txt_type, attempt, wait_for_ack, timestamp
            )
        except BaseException:
            self._forget(this)
            raise
        finally:
            if self._building is this:
                self._building = None
            if self._timing is this:
                self._timing = None
        if this.over or not this.after:
            return result
        if not result.success:
            self._forget(this)
            return result
        this.ack = result.expected_ack
        if this.ack not in self._pending_ack_crcs:  # Confirmed already.
            self._worked(this)
            return result
        if key in self._tries and self._tries[key].timestamp == timestamp:
            return result  # Known path first floods it, as plain text, if need be.
        this.task = asyncio.create_task(
            self._plain_later(this, text, attempt, this.wait_s + self._queued_for_s())
        )
        # A phone's app waits for both before it tries again.
        return replace(result, timeout_ms=int(this.wait_s * 1000) + (result.timeout_ms or 0))

    def _body_for(self, key: bytes, text: str) -> bytes | None:
        """The text compressed, if this contact can be sent that now (AC1, AC3, AC5)."""
        peers, contact = self.packed, self.contacts.get_by_key(key)
        if peers is None or contact is None or contact.adv_type != CHAT_NODE:
            return None
        try:
            if not peers.may(key):
                return None
            if not peers.proven(key) and (  # One thing not proven at a time.
                self._path_for(key) is not None
                or key in self._tries
                or any(sent.key == key and not sent.over for sent in self._gone.values())
            ):
                return None
            return pack(text)
        except Exception:  # It goes as it always did.
            log.exception("a message could not be compressed")
            return None

    def _apply_flood_scope(self, pkt: Any) -> None:
        """openHop has just built the packet; the scope's code is worked out from what it holds."""
        this, self._building = self._building, None
        if this is not None:
            from openhop_core.protocol.packet_builder import PacketBuilder

            this.before = pkt.get_raw_length()
            payload, *_ = PacketBuilder._create_encrypted_payload(
                this.proxy, self._identity, this.body
            )
            pkt.payload, pkt.payload_len = bytearray(payload), len(payload)
            this.after = pkt.get_raw_length()
        super()._apply_flood_scope(pkt)

    def _apply_path_hash_mode(self, pkt: Any) -> None:
        this, self._timing = self._timing, None
        if this is not None:
            direct_s = self._response_timeout_s(pkt, this.proxy)
            this.wait_s = known_paths.wait_s(direct_s, self._flood_timeout_s(pkt))
        super()._apply_path_hash_mode(pkt)

    async def _plain_later(self, this: _Packed, text: str, attempt: int, after_s: float) -> None:
        """AC4: the same message as plain text, unless it is confirmed first."""
        await asyncio.sleep(after_s)
        this.task = None  # So that giving up does not cancel this.
        if this.over:
            return
        if this.ack not in self._pending_ack_crcs:  # Its send was withdrawn.
            self._forget(this)
            return
        self._miss(this)
        log.info("a compressed message was not confirmed; sending it as plain text")
        await super().send_text_message(this.key, text, PLAIN, attempt, False, this.timestamp)

    async def _try_confirm_send(self, crc: int) -> bool:
        confirmed = bool(await super()._try_confirm_send(crc))
        if confirmed:
            for this in list(self._gone.values()):
                if this.ack == crc and not this.over:
                    self._worked(this)
        return confirmed

    def _give_up(self, key: bytes, this: Any) -> None:
        """Known path first is about to send its message again, as plain text: the path or the
        compressing may be to blame, so what is known of the other end does not change."""
        sent = self._gone.get((key, this.timestamp))
        if sent is not None:
            self._stop(sent)
        super()._give_up(key, this)

    def _second_try(self, key: bytes, this: Any, attempt: int) -> int:
        """Plain after compressed is no copy to a repeater, and left alone it is shown once."""
        if (key, this.timestamp) in self._gone:
            return attempt
        return super()._second_try(key, this, attempt)

    def _worked(self, this: _Packed) -> None:
        self._stop(this)
        if self.packed is not None:
            self.packed.works(this.key)
            self.packed.saved(this.before, this.after)

    def _miss(self, this: _Packed) -> None:
        if not this.over and self.packed is not None:
            self.packed.missed(this.key)
        self._stop(this)

    def _forget(self, this: _Packed) -> None:
        """It never went, so it says nothing about the other end."""
        self._stop(this)
        if self._gone.get((this.key, this.timestamp)) is this:
            del self._gone[this.key, this.timestamp]

    @staticmethod
    def _stop(this: _Packed) -> None:
        this.over = True
        if this.task is not None:
            this.task.cancel()
            this.task = None

    async def stop(self) -> None:
        for this in self._gone.values():
            self._stop(this)
        await super().stop()


class _Reader:
    """In front of openHop's reading of texts: a compressed one is made plain, all others pass."""

    def __init__(self, inner: Any, identity: Any, peers: PackedPeers) -> None:
        self._inner = inner
        self._identity = identity
        self._me = bytes(identity.get_public_key())
        self._peers = peers

    async def __call__(self, packet: Any) -> Any:
        try:
            found = self._opened(bytes(packet.payload[: packet.payload_len]))
        except text_model.ModelError:
            from openhop_core.node.handlers.result import HandlerResult

            log.info("a compressed message could not be read; dropped")
            return HandlerResult.consumed()  # AC7: ours by its secret, and not confirmed.
        if found is None:
            return await self._inner(packet)
        key, payload = found
        plain = copy.copy(packet)  # The one heard is left as it is.
        plain.payload, plain.payload_len = bytearray(payload), len(payload)
        result = await self._inner(plain)
        packet.decrypted = plain.decrypted
        self._peers.works(key)
        self._peers.read(key)
        return result

    def _opened(self, payload: bytes) -> tuple[bytes, bytes] | None:
        """Who a compressed message is from, and its payload as plain text would have it."""
        from openhop_core.protocol.crypto import CryptoUtils

        if len(payload) < 4 or payload[0] != self._me[0]:
            return None
        for contact in self._inner.contacts.contacts:
            key = self._inner._contact_pubkey_bytes(contact)
            if len(key) != 32 or key[0] != payload[1]:
                continue
            found = self._open(key, payload[2:])
            if found is None:
                continue
            secret, opened = found
            if len(opened) < HEAD or opened[4] >> 2 != PACKED:
                return None
            text = unpack(opened[HEAD:])
            body = opened[:4] + bytes([PLAIN << 2 | opened[4] & 3]) + text
            sealed = CryptoUtils.encrypt_then_mac(secret[:16], secret, body)
            return key, payload[:2] + bytes(sealed)
        return None

    def _open(self, key: bytes, sealed: bytes) -> tuple[bytes, bytes] | None:
        """The secret shared with a contact and what it opens; None if not from them."""
        from openhop_core.protocol.crypto import CryptoUtils
        from openhop_core.protocol.identity import Identity

        try:
            secret = bytes(Identity(key).calc_shared_secret(self._identity.get_private_key()))
            return secret, bytes(CryptoUtils.mac_then_decrypt(secret[:16], secret, sealed))
        except Exception:
            return None
