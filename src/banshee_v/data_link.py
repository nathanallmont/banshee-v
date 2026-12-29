"""Item 26: banshee-v data in and out of the running service.

Every packet heard is offered here; messages rebuilt from them go to whoever asked (items 19 to
21, 27). Data is sent as a running role, in its airtime share, at its kind's own class.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from banshee_v import carriers, notes, text_model
from banshee_v.channel_keys import ChannelKeys, file_for
from banshee_v.classes import Class
from banshee_v.envelope import (
    FILE,
    KINDS,
    EnvelopeError,
    Kind,
    Message,
    MessageIds,
    Rebuilder,
    Signer,
    Source,
)
from banshee_v.keys import load_or_create_seed
from banshee_v.marker import MARKED_NODES
from banshee_v.savings import CHAT, Savings
from banshee_v.settings import Settings
from banshee_v.switch import TxResult

if TYPE_CHECKING:
    from openhop_core.protocol.identity import LocalIdentity

log = logging.getLogger(__name__)

# Where a message came from, the message, and which of our nodes it was for if it named one.
Listener = Callable[[Source, Message, bytes | None], None]
FILE_PART = 0.5  # Item 21: a file's pieces leave half of the node's share for its chat.
SEEN_KEPT = 500  # Packets remembered, ours and others', so a repeat is not read again.


class Send(Protocol):
    async def __call__(self, role: str, raw: bytes, /, klass: Class | None = None) -> TxResult: ...


@dataclass(frozen=True)
class Sent:
    """How far a message got: pieces sent or held for a quiet channel, of how many."""

    pieces: int
    of: int
    last: TxResult

    @property
    def accepted(self) -> bool:
        return self.pieces == self.of


class NodeKeys:
    """Our roles' identities, read from their key files and again when a file changes."""

    def __init__(self, files: Callable[[], Iterable[Path]]) -> None:
        self._files = files
        self._held: dict[Path, tuple[tuple[int, int], LocalIdentity]] = {}

    def __iter__(self) -> Iterator[LocalIdentity]:
        for file in self._files():
            try:
                found = file.stat()
                stamp = (found.st_mtime_ns, found.st_size)
                held = self._held.get(file)
                if held is None or held[0] != stamp:
                    held = self._held[file] = (stamp, _identity(file))
            except (OSError, ValueError):
                continue  # A role with no key yet, or one being replaced, hears nothing.
            yield held[1]


def _identity(file: Path) -> LocalIdentity:
    from openhop_core.protocol.identity import LocalIdentity

    return LocalIdentity(load_or_create_seed(file))


@dataclass
class _Outgoing:
    """A message on its way out, and what packing it saves once it has all gone."""

    kind: Kind
    packets: list[bytes]
    left: int  # Packets the radio has still to send.
    size: int = 0  # Bytes, and time on the air, not spent.
    airtime_s: float = 0.0


def _unknown(_size: int) -> float:
    return 0.0


def _no_wait(_role: str, _airtime_s: float, _part: float) -> float:
    return 0.0


class DataLink:
    """The service's end of the banshee-v data format; kept across radio restarts."""

    def __init__(
        self,
        channels: ChannelKeys,
        nodes: NodeKeys,
        *,
        peers: Collection[bytes] = MARKED_NODES,
        kinds: Mapping[int, Kind] = KINDS,
    ) -> None:
        self.channels = channels
        self._nodes = nodes
        self._peers = peers  # Nodes known to run banshee-v: those that may write to ours.
        self._rebuilder = Rebuilder(kinds)
        # What our own nodes send, for the others here; apart, so the counts are the mesh's only.
        self._local = Rebuilder(kinds)
        # Packets sent for a role, by id.
        self._ours: OrderedDict[bytes, tuple[str, _Outgoing]] = OrderedDict()
        self._ids = MessageIds()
        self._seen: OrderedDict[bytes, None] = OrderedDict()
        self._listeners: list[tuple[Listener, Callable[[str], bool]]] = []
        self._send: Send | None = None
        self._flood_hash_size = 1
        self._airtime_s: Callable[[int], float] = _unknown
        self._wait_for_part: Callable[[str, float, float], float] = _no_wait
        self.savings = Savings()

    @classmethod
    def for_settings(cls, settings: Callable[[], Settings]) -> DataLink:
        text_model.load(notes.MODEL)
        return cls(
            ChannelKeys(file_for(settings())),
            NodeKeys(lambda: [role.key_file for role in settings().roles]),
        )

    def attach(
        self,
        send: Send,
        flood_hash_size: int = 1,
        airtime_s: Callable[[int], float] | None = None,
        wait_for_part: Callable[[str, float, float], float] | None = None,
    ) -> None:
        """Called by the service each time the radio (re)starts; airtime_s is a packet's time on
        the air, from its size; wait_for_part is the budget's."""
        self._send, self._flood_hash_size = send, flood_hash_size
        self._airtime_s = airtime_s or _unknown
        self._wait_for_part = wait_for_part or _no_wait

    def airtime_for(self, size: int) -> float:
        """The time on the air of one channel packet with this much of a kind's own data."""
        return self._airtime_s(carriers.channel_packet_bytes(size))

    def bulk_wait_s(self, role: str, size: int) -> float:
        """How long until a role may send a file's piece; infinite if never, 0 if now."""
        try:
            return self._wait_for_part(role, self.airtime_for(size), FILE_PART)
        except KeyError:  # Not on the air now: the send itself says so.
            return 0.0

    def own_keys(self) -> list[bytes]:
        return [bytes(node.get_public_key()) for node in self._nodes]

    def is_ours(self, key: bytes) -> bool:
        return key in self.own_keys()

    def chat_saved(self, before: int, after: int) -> None:
        """Item 28: a direct message confirmed, and its packet's bytes as text and compressed."""
        self.savings.sent(CHAT, before - after, self._airtime_s(before) - self._airtime_s(after))

    def chat_read(self, sender: bytes) -> None:
        """One came compressed; from a node of ours it was counted as it went."""
        if not self.is_ours(sender):
            self.savings.heard(CHAT)

    def on_message(
        self, listener: Listener, skip: Callable[[str], bool] = lambda role: False
    ) -> Callable[[], None]:
        """Give each message to a listener, until the function returned is called; not those from
        a role of ours that skip is true for: the listener's own."""
        entry = (listener, skip)
        self._listeners.append(entry)
        return lambda: self._listeners.remove(entry)

    def snapshot(self) -> dict[str, Any]:
        """Messages received and data dropped since the service started; names, never keys."""
        counts = self._rebuilder.counts()
        received = counts.pop("delivered")
        return {
            "channels": self.channels.names(),
            "received": received,
            "waiting": self._rebuilder.waiting(),
            "dropped": {reason: count for reason, count in counts.items() if count},
        }

    def heard(self, raw: bytes, rssi: int | None, snr: float | None) -> None:
        """Every packet off the air; all but banshee-v data for us is left alone."""
        if self._repeat(raw):
            return
        found = carriers.read(
            raw, channels=self.channels.all_keys(), nodes=self._nodes, peers=self._peers
        )
        if found is None:
            return
        message = self._rebuilder.accept(found.source, found.envelope)
        if message is None:
            return
        level = logging.DEBUG if message.kind is FILE else logging.INFO  # One a piece is too many.
        log.log(level, "banshee-v %s data received (%s)", message.kind.name, found.source[0])
        self.savings.heard(message.kind)
        self._give(found, message, sender=None)

    def sent(self, role: str, raw: bytes) -> None:
        """Every packet our radio sent: data from one of our nodes is read back from it for the
        others here, as they cannot hear it on the air (item 20 AC13)."""
        packet = carriers.packet_id(raw)
        if packet is None or packet not in self._ours or self._ours[packet][0] != role:
            return  # Not data, or one a repeater of ours passed on.
        _, outgoing = self._ours.pop(packet)
        outgoing.left -= 1
        if outgoing.left == 0:
            self.savings.sent(outgoing.kind, outgoing.size, outgoing.airtime_s)
        found = carriers.read(
            raw,
            channels=self.channels.all_keys(),
            nodes=self._nodes,
            peers=[node.get_public_key() for node in self._nodes],
        )
        message = self._local.accept(found.source, found.envelope) if found else None
        if found is not None and message is not None:
            self._give(found, message, sender=role)

    def _give(self, found: carriers.Received, message: Message, sender: str | None) -> None:
        for listener, skip in list(self._listeners):
            if sender is not None and skip(sender):
                continue
            try:
                listener(found.source, message, found.to)
            except Exception:
                log.exception("handling banshee-v data failed")

    def _repeat(self, raw: bytes) -> bool:
        """True for a packet that is not a carrier, or was heard or sent before."""
        seen = carriers.packet_id(raw)
        if seen is None or seen in self._seen:
            return True
        self._seen[seen] = None
        while len(self._seen) > SEEN_KEPT:
            self._seen.popitem(last=False)
        return False

    async def to_channel(
        self,
        role: str,
        kind: Kind,
        data: bytes,
        *,
        channel: str | None = None,
        path: carriers.Path | None = None,
        signer: Signer | None = None,
        klass: Class | None = None,
        plain: bytes | None = None,
        **flags: Any,
    ) -> Sent:
        """To everyone on a private channel, or on the public one; KeyError if unknown. plain is
        the data as it would be unpacked, to count what packing it saved."""
        key = carriers.PUBLIC_KEY if channel is None else self.channels.key(channel)
        ident = self._ids.next()

        def build(data: bytes, **flags: Any) -> list[bytes]:
            return carriers.to_channel(
                kind,
                data,
                ident,
                key,
                path=path,
                flood_hash_size=self._flood_hash_size,
                signer=signer,
                **flags,
            )

        outgoing = self._outgoing(kind, build(data, **flags), build, plain)
        return await self._go(role, outgoing, kind.klass if klass is None else klass)

    async def to_node(
        self,
        role: str,
        kind: Kind,
        data: bytes,
        receiver: bytes,
        *,
        sender: LocalIdentity,
        path: carriers.Path | None = None,
        signer: Signer | None = None,
        klass: Class | None = None,
        plain: bytes | None = None,
        **flags: Any,
    ) -> Sent:
        """To one node, readable by it alone, from the identity given; plain as in to_channel."""
        ident = self._ids.next()

        def build(data: bytes, **flags: Any) -> list[bytes]:
            return carriers.to_node(
                kind,
                data,
                ident,
                sender,
                receiver,
                path=path,
                flood_hash_size=self._flood_hash_size,
                signer=signer,
                **flags,
            )

        outgoing = self._outgoing(kind, build(data, **flags), build, plain)
        return await self._go(role, outgoing, kind.klass if klass is None else klass)

    async def in_clear(
        self,
        role: str,
        kind: Kind,
        data: bytes,
        receiver: bytes,
        *,
        path: carriers.Path | None,
        signer: Signer | None = None,
        klass: Class | None = None,
        **flags: Any,
    ) -> Sent:
        """Unencrypted, along a direct path to a node known to run banshee-v."""
        packets = carriers.in_clear(
            kind,
            data,
            self._ids.next(),
            receiver,
            path=path,
            marked=self._peers,
            signer=signer,
            **flags,
        )
        outgoing = _Outgoing(kind, packets, len(packets))
        return await self._go(role, outgoing, kind.klass if klass is None else klass)

    def _outgoing(
        self,
        kind: Kind,
        packets: list[bytes],
        build: Callable[[bytes], list[bytes]],
        plain: bytes | None,
    ) -> _Outgoing:
        outgoing = _Outgoing(kind, packets, len(packets))
        if plain is not None:
            try:
                instead = build(plain)
            except EnvelopeError:  # It would not have fitted as text: no saving to work out.
                return outgoing
            outgoing.size = sum(map(len, instead)) - sum(map(len, packets))
            outgoing.airtime_s = sum(self._airtime_s(len(raw)) for raw in instead) - sum(
                self._airtime_s(len(raw)) for raw in packets
            )
        return outgoing

    async def _go(self, role: str, outgoing: _Outgoing, klass: Class) -> Sent:
        """Each piece in turn; the first one refused ends it, as the rest would be wasted."""
        packets = outgoing.packets
        last = TxResult("stopped")
        for gone, raw in enumerate(packets):
            if self._send is None:
                return Sent(gone, len(packets), last)
            self._repeat(raw)  # Remembered, so a repeater passing it on does not bring it back.
            self._mark_ours(role, raw, outgoing)
            last = await self._send(role, raw, klass)
            if not last.accepted:
                return Sent(gone, len(packets), last)
        return Sent(len(packets), len(packets), last)

    def _mark_ours(self, role: str, raw: bytes, outgoing: _Outgoing) -> None:
        packet = carriers.packet_id(raw)
        if packet is not None:
            self._ours[packet] = (role, outgoing)
            while len(self._ours) > SEEN_KEPT:
                self._ours.popitem(last=False)
