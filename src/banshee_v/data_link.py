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
    KINDS,
    Kind,
    Message,
    MessageIds,
    Rebuilder,
    Signer,
    Source,
)
from banshee_v.keys import load_or_create_seed
from banshee_v.marker import MARKED_NODES
from banshee_v.settings import Settings
from banshee_v.switch import TxResult

if TYPE_CHECKING:
    from openhop_core.protocol.identity import LocalIdentity

log = logging.getLogger(__name__)

# Where a message came from, the message, and which of our nodes it was for if it named one.
Listener = Callable[[Source, Message, bytes | None], None]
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
        self._ours: OrderedDict[bytes, str] = OrderedDict()  # Packets sent for a role, by id.
        self._ids = MessageIds()
        self._seen: OrderedDict[bytes, None] = OrderedDict()
        self._listeners: list[tuple[Listener, str | None]] = []
        self._send: Send | None = None
        self._flood_hash_size = 1

    @classmethod
    def for_settings(cls, settings: Callable[[], Settings]) -> DataLink:
        text_model.load(notes.MODEL)
        return cls(
            ChannelKeys(file_for(settings())),
            NodeKeys(lambda: [role.key_file for role in settings().roles]),
        )

    def attach(self, send: Send, flood_hash_size: int = 1) -> None:
        """Called by the service each time the radio (re)starts."""
        self._send, self._flood_hash_size = send, flood_hash_size

    def on_message(self, listener: Listener, role: str | None = None) -> Callable[[], None]:
        """Give each message to a listener, until the function returned is called; not those the
        role it listens for sent itself."""
        entry = (listener, role)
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
        log.info("banshee-v %s data received (%s)", message.kind.name, found.source[0])
        self._give(found, message, sender=None)

    def sent(self, role: str, raw: bytes) -> None:
        """Every packet our radio sent: data from one of our nodes is read back from it for the
        others here, as they cannot hear it on the air (item 20 AC13)."""
        packet = carriers.packet_id(raw)
        if packet is None or self._ours.get(packet) != role:
            return  # Not data, or one a repeater of ours passed on.
        del self._ours[packet]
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
        for listener, role in list(self._listeners):
            if sender is not None and role == sender:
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
        **flags: Any,
    ) -> Sent:
        """To everyone on a private channel, or on the public one; KeyError if unknown."""
        key = carriers.PUBLIC_KEY if channel is None else self.channels.key(channel)
        packets = carriers.to_channel(
            kind,
            data,
            self._ids.next(),
            key,
            path=path,
            flood_hash_size=self._flood_hash_size,
            signer=signer,
            **flags,
        )
        return await self._go(role, packets, kind.klass if klass is None else klass)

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
        **flags: Any,
    ) -> Sent:
        """To one node, readable by it alone, from the identity given."""
        packets = carriers.to_node(
            kind,
            data,
            self._ids.next(),
            sender,
            receiver,
            path=path,
            flood_hash_size=self._flood_hash_size,
            signer=signer,
            **flags,
        )
        return await self._go(role, packets, kind.klass if klass is None else klass)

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
        return await self._go(role, packets, kind.klass if klass is None else klass)

    async def _go(self, role: str, packets: list[bytes], klass: Class) -> Sent:
        """Each piece in turn; the first one refused ends it, as the rest would be wasted."""
        last = TxResult("stopped")
        for gone, raw in enumerate(packets):
            if self._send is None:
                return Sent(gone, len(packets), last)
            self._repeat(raw)  # Remembered, so a repeater passing it on does not bring it back.
            self._mark_ours(role, raw)
            last = await self._send(role, raw, klass)
            if not last.accepted:
                return Sent(gone, len(packets), last)
        return Sent(len(packets), len(packets), last)

    def _mark_ours(self, role: str, raw: bytes) -> None:
        packet = carriers.packet_id(raw)
        if packet is not None:
            self._ours[packet] = role
            while len(self._ours) > SEEN_KEPT:
                self._ours.popitem(last=False)
