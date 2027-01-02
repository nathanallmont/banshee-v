"""Item 27: a program on this host as its own node on the mesh, sharing the one radio.

An app is a role like any other: its key, share, adverts and on/off switch work as a companion's
do, and a fault in it stays inside it. app_server.py is the door it uses.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from banshee_v import carriers, compact, notes
from banshee_v.classes import CHAT, Class
from banshee_v.companion_state import PersistentCompanion
from banshee_v.data_link import DataLink, Sent
from banshee_v.envelope import COMPACT, FILE, KINDS, NOTE, Kind, Message, Source
from banshee_v.file_share import FileShare
from banshee_v.known_paths import KnownPaths
from banshee_v.link_sends import Link
from banshee_v.packed_chat import PackedPeers
from banshee_v.roles import CompanionRole
from banshee_v.settings import LOOPBACK
from banshee_v.switch import TxResult, VirtualRadio

if TYPE_CHECKING:
    from openhop_core.protocol.identity import LocalIdentity

log = logging.getLogger(__name__)

MAX_HELD = 50  # Direct messages kept, in memory, while the app is not there to take them.
MAX_BACKLOG = 100  # Events an app may be behind by before it is cut off (AC7).
MAX_QUEUED = 4  # An app's Chat and Bulk packets in the radio's queue at once (AC7).
MAX_AWAITED = 64  # Messages whose confirmation is waited for; openHop remembers as many.
MAX_TEXT_BYTES = 160  # MeshCore's own limit on a message.
ADVERT_CHECK_S = 60.0
ADVERT_RETRY_S = 600.0

Event = dict[str, Any]


class AppRefusedError(Exception):
    """A request that cannot be done as asked; status is HTTP's."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class AppHost:
    """What apps may use of the running service; the service fills it in once it has it."""

    def __init__(self) -> None:
        self.data: DataLink | None = None
        self.figures: Callable[[], dict[str, Any]] = dict  # The console's snapshot.
        self.mesh_map: Callable[[], dict[str, Any]] | None = None
        self.paths: KnownPaths | None = None  # Item 31.
        self.packed: PackedPeers | None = None  # Item 28.
        self.link: Link | None = None  # Item 22.
        # Item 41: the bots running here, by key, and the name each goes by.
        self.bots: dict[bytes, Callable[[], str]] = {}
        # The channels and contacts the operator's companions have, which a bot may use.
        self.channel_key: Callable[[str], bytes | None] = lambda _: None
        self.contact: Callable[[str], dict[str, Any] | None] = lambda _: None


@dataclass
class _Ask:
    klass: Class
    result: TxResult | None = None
    number: int | None = None  # The confirmation a direct message will get.


# The send in hand, so its class reaches the radio, and its answer comes back, through openHop.
_ASK: ContextVar[_Ask | None] = ContextVar("banshee_v_app_send", default=None)


def _hex(number: int) -> str:
    return f"{number:08x}"


class _AppRadio:
    """The role's radio, with each of the app's own sends at the class it asked for (AC3)."""

    def __init__(self, radio: VirtualRadio) -> None:
        self._radio = radio

    def __getattr__(self, name: str) -> Any:
        return getattr(self._radio, name)

    async def send(self, data: bytes) -> Mapping[str, Any] | None:
        ask = _ASK.get()
        if ask is None:  # MeshCore's own ACKs, paths and adverts.
            return await self._radio.send(data)
        sent = await self._radio.send(data, klass=ask.klass)
        ask.result = self._radio.last_result
        return sent


class AppCompanion(PersistentCompanion):
    """A companion that also keeps when it last adverted; a full contact list drops its oldest."""

    automatic = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.advert_at = 0.0
        super().__init__(*args, **kwargs)
        at = (self._saved or {}).get("advert_at", 0.0)
        self.advert_at = float(at) if isinstance(at, int | float) else 0.0

    def _load_prefs(self) -> None:
        from openhop_core.companion.constants import AUTOADD_OVERWRITE_OLDEST

        super()._load_prefs()
        self.prefs.autoadd_config |= AUTOADD_OVERWRITE_OLDEST

    def snapshot(self) -> dict[str, Any]:
        return {**super().snapshot(), "advert_at": self.advert_at}

    def _queued_for_s(self) -> float:
        ask = _ASK.get()
        held = ask is not None and ask.result is not None and not ask.result.sent
        return self.paths.held_s if held and self.paths is not None else 0.0

    def forget_send(self, number: int) -> None:
        """A message that never went cannot be confirmed, so it takes no place among the 64."""
        self._pending_ack_crcs.pop(number, None)


class Stream:
    """The events on their way to a connected app."""

    def __init__(self, cut: Callable[[], None]) -> None:
        self.topics: set[str] = set()
        self.waiting: deque[Event] = deque()
        self.closed = False
        self._cut = cut
        self._wake = asyncio.Event()

    def put(self, event: Event) -> bool:
        """False if the app is too far behind; it is then cut off."""
        if self.closed:
            return False
        if len(self.waiting) >= MAX_BACKLOG:
            self.close()
            return False
        self.waiting.append(event)
        self._wake.set()
        return True

    async def next(self) -> Event | None:
        """The next event, or None once closed."""
        while not self.waiting and not self.closed:
            self._wake.clear()
            await self._wake.wait()
        return None if self.closed else self.waiting.popleft()

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._wake.set()
            self._cut()


class AppRole(CompanionRole):
    """One app's node on the mesh, and what its server may ask of it."""

    check_rank = 3  # The last choice to send the operator's own repeater checks.
    takes_data = True

    def __init__(
        self,
        *,
        seed: bytes,
        node_name: str,
        port: int,
        state_file: Path,
        radio_config: Mapping[str, int],
        token: str,
        advert_interval_hours: int,
        data_channels: Iterable[str],
        host: AppHost,
        path_hash_mode: int | None = None,
        wall: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(
            seed=seed,
            node_name=node_name,
            bind=LOOPBACK,
            port=port,
            state_file=state_file,
            radio_config=radio_config,
            path_hash_mode=path_hash_mode,
        )
        self.token = token
        self.host = host
        self.name = ""
        self._advert_s = advert_interval_hours * 3600.0
        self._data_channels = frozenset(data_channels)
        self._wall = wall
        self._stream: Stream | None = None
        self._held: deque[Event] = deque()
        self._dropped = 0
        self._last_active: float | None = None
        self._last_sent = compact.LastSent()
        self._awaited: OrderedDict[int, bytes] = OrderedDict()  # Confirmations, and who from.
        self._files: FileShare | None = None  # Item 21: gone when the role stops.
        self._file_said: dict[str, tuple[str, str]] = {}

    # What the admin screen shows (AC8).

    def client(self) -> str | None:
        return None

    def activity(self) -> dict[str, Any]:
        return {
            "connected": self._stream is not None,
            "last_active": self._last_active,
            "held": len(self._held),
            "dropped": self._dropped,
        }

    def active(self) -> None:
        self._last_active = self._wall()

    # Running.

    async def run(self, radio: VirtualRadio) -> None:
        from openhop_core.protocol.identity import LocalIdentity

        self.name = radio.role
        self._last_sent.clear()
        self._awaited.clear()
        radio.max_queued = MAX_QUEUED
        companion = AppCompanion(
            _AppRadio(radio),
            LocalIdentity(self._seed),
            node_name=self._node_name,
            state_file=self._state_file,
            radio_config=self.radio_config,
            path_hash_mode=self._path_hash_mode,
            paths=self.host.paths,
            packed=self.host.packed,
            link=self.host.link,
        )
        companion.on_message_event(self._on_message)
        companion.on_channel_message_event(self._on_channel_message)
        companion.on_message_sent(self._on_message_sent)
        companion.on_send_confirmed(self._on_confirmed)
        companion.on_advert_received(self._on_advert)
        await companion.start()
        tasks = [asyncio.create_task(companion.keep_saved())]
        leaves: list[Callable[[], None]] = []
        if self.host.data is not None and self.takes_data:
            self._files = FileShare(
                self.host.data, allowed=lambda: self._data_channels, on_change=self._on_file
            )
            tasks.append(asyncio.create_task(self._files.run()))
            for listener in (self._on_data, self._files.heard):
                leaves.append(self.host.data.on_message(listener, self.name.__eq__))
        try:
            async with self._door() as address:
                self._companion, self._radio, self.listening = companion, radio, address
                tasks.append(asyncio.create_task(self._keep_adverting(companion)))
                try:
                    await self._work()
                finally:
                    self.listening = None
                    if self._stream is not None:
                        self._stream.close()
        finally:
            self._companion = self._radio = self._files = None
            self._file_said.clear()
            for leave in leaves:
                leave()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await companion.stop()

    @contextlib.asynccontextmanager
    async def _door(self) -> AsyncIterator[tuple[str, int] | None]:
        """Where its program connects."""
        from banshee_v.app_server import serve

        async with serve(self, self._port) as address:
            log.info("app %s may connect on %s:%d", self.name, *address)
            yield address

    async def _work(self) -> None:
        """What it does while it is on the air, until cancelled: its program does the rest."""
        await asyncio.Event().wait()

    async def advert(self, flood: bool) -> TxResult | None:
        result = await super().advert(flood)
        if flood and result is not None and result.accepted and self._companion is not None:
            self._companion.advert_at = self._wall()
            self._companion.mark_changed()
            with contextlib.suppress(OSError):  # Tried again with the next change.
                await self._companion.save_now()
        return result

    async def _keep_adverting(self, companion: AppCompanion) -> None:
        """AC11: a flood advert each interval, counted across restarts; 0 is off."""
        while self._advert_s:
            now = self._wall()
            if companion.advert_at > now:  # The clock was set back.
                companion.advert_at = now
            if now - companion.advert_at < self._advert_s:
                await asyncio.sleep(ADVERT_CHECK_S)
                continue
            result = await self.advert(True)
            if result is None or not result.accepted:
                reason = result.reason if result else "not on the air"
                log.warning("app %s's advert did not go (%s)", self.name, reason)
                await asyncio.sleep(ADVERT_RETRY_S)

    # What the app hears (AC5).

    def connect(self, stream: Stream) -> None:
        """One connection takes events at a time; a new one takes over."""
        if self._stream is not None:
            self.disconnect(self._stream)
        self._stream = stream

    def disconnect(self, stream: Stream) -> None:
        """Direct messages it had not taken wait for the next connection."""
        stream.close()
        if self._stream is stream:
            self._stream = None
            left = [event for event in stream.waiting if event["type"] == "message"]
            stream.waiting.clear()
            held, self._held = self._held, deque()
            for event in [*left, *held]:
                self._hold(event)

    def subscribe(self, stream: Stream, topics: Iterable[str]) -> None:
        for topic in topics:
            what, _, name = topic.partition(":")
            known = (
                topic in ("messages", "delivered", "adverts", "files")
                or (what == "channel" and name in self.channels())
                or (
                    what == "data"
                    and any(kind.name == name for kind in KINDS.values() if kind is not FILE)
                )
            )
            if not known:
                raise AppRefusedError(400, f"no such topic: {topic[:60]}")
        stream.topics.update(topics)

    def give_held(self, stream: Stream) -> None:
        if "messages" in stream.topics:
            while self._held and stream.put(self._held[0]):
                self._held.popleft()

    def _give(self, topic: str, event: Event) -> None:
        stream = self._stream
        if stream is not None and topic in stream.topics:
            if stream.put(event):
                return
            log.warning("app %s fell behind and was disconnected", self.name)
            self.disconnect(stream)
        if topic == "messages":
            self._hold(event)

    def _hold(self, event: Event) -> None:
        self._held.append(event)
        while len(self._held) > MAX_HELD:
            self._held.popleft()
            self._dropped += 1

    def _on_message(self, event: Any) -> None:
        from openhop_core.protocol.constants import TXT_TYPE_PLAIN

        companion = self._companion
        if companion is None:
            return
        if event.queue_entry is not None:
            companion.message_queue.remove(event.queue_entry)  # openHop's queue is an app's.
        if event.txt_type != TXT_TYPE_PLAIN:
            return
        contact = companion.contacts.get_by_key(event.sender_key)
        self._give(
            "messages",
            {
                "type": "message",
                "from": event.sender_key.hex(),
                "name": contact.name if contact else "",
                "text": event.text,
                "time": event.timestamp,
                "snr": event.snr,
            },
        )

    def _on_message_sent(self, event: Any) -> None:
        """Just before a message goes, as its confirmation can come before the send returns."""
        ask = _ASK.get()
        if ask is None or event.recipient_key is None:
            return
        ask.number = event.expected_ack
        self._awaited[event.expected_ack] = event.recipient_key
        while len(self._awaited) > MAX_AWAITED:
            self._awaited.popitem(last=False)

    def _on_confirmed(self, number: int, _trip_ms: int) -> None:
        to = self._awaited.pop(number, None)
        if to is not None:
            self._give("delivered", {"type": "delivered", "id": _hex(number), "to": to.hex()})

    def _on_advert(self, contact: Any) -> None:
        """openHop has checked its signature, and that it is newer than the node's last."""
        key = contact.public_key_bytes.hex()
        self._give("adverts", {"type": "advert", "from": key, "name": contact.name})

    def _on_channel_message(self, event: Any) -> None:
        if self._companion is not None and event.queue_entry is not None:
            self._companion.message_queue.remove(event.queue_entry)
        self._give(
            f"channel:{event.channel_name}",
            {
                "type": "channel",
                "channel": event.channel_name,
                "sender": event.sender_name,  # Anyone on the channel can use any name.
                "text": event.text.removeprefix(f"{event.sender_name}: "),
                "time": event.timestamp,
                "snr": event.snr,
            },
        )

    def _on_data(self, source: Source, message: Message, to: bytes | None) -> None:
        import base64

        if to is not None and to != self.public_key():
            return
        if message.kind is FILE:
            return
        where, key = source
        channel = None
        if where == "private":
            channel = self._channel_named(key)
            if channel is None:
                return
        sender = key if where == "node" else message.sender
        event: Event = {
            "type": "data",
            "kind": message.kind.name,
            "via": "channel" if where == "private" else where,
            "channel": channel,
            "from": sender.hex() if sender else None,  # Set only when it is proven.
        }
        known = ((c["key"], c["name"]) for c in self.contacts())
        if message.kind is NOTE:
            note = notes.unpack(message.data, message.compressed)
            event |= {**compact.named(sender or note.sender, known), "text": note.text}
        elif message.kind is COMPACT:
            report = compact.unpack(message.data)
            event |= compact.named(sender or report.sender, known) | compact.to_json(report)
        else:
            event["data"] = base64.b64encode(message.data).decode()
        self._give(f"data:{message.kind.name}", event)

    def _on_file(self, file: dict[str, Any]) -> None:
        """Item 21 AC12: a new file, or a change of state or note, but not each piece."""
        said = (file["state"], file["note"])
        if len(self._file_said) > MAX_BACKLOG:  # Mostly files long gone; at worst told twice.
            self._file_said.clear()
        if self._file_said.get(file["id"]) != said:
            self._file_said[file["id"]] = said
            self._give("files", {"type": "file", **file})

    def _channel_named(self, key: bytes) -> str | None:
        """The private data channel with this key, if this app may use it."""
        held = self.host.data.channels if self.host.data else None
        names = held.names() if held else []
        return next((n for n in names if n in self._data_channels and held.key(n) == key), None)  # type: ignore[union-attr]

    # What the app sends (AC2, AC3, AC4).

    def contacts(self) -> list[dict[str, str]]:
        if self._companion is None:
            return []
        return [
            {"name": c.name, "key": c.public_key_bytes.hex()}
            for c in self._companion.contacts.get_all()
        ]

    def _contact(self, to: str) -> bytes:
        contacts = self.contacts()
        found = [c["key"] for c in contacts if c["key"] == to.lower()] or [
            c["key"] for c in contacts if c["name"] == to
        ]
        if not found:
            raise AppRefusedError(404, "no such contact; its advert has not been heard")
        if len(found) > 1:
            raise AppRefusedError(409, "more than one contact has that name; use its key")
        return bytes.fromhex(found[0])

    def channels(self) -> list[str]:
        return [] if self._companion is None else [c["name"] for c in self._stored_channels()]

    def _stored_channels(self) -> list[dict[str, Any]]:
        stored: list[dict[str, Any]] = self._running().snapshot()["channels"]
        return stored

    def _running(self) -> Any:
        if self._companion is None:
            raise AppRefusedError(503, "the app's node is not on the air")
        return self._companion

    def join(self, name: str, key: bytes) -> None:
        companion = self._running()
        if name in self.channels():
            raise AppRefusedError(400, "a channel already has that name")
        places = range(companion.channels.max_channels)
        free = next((n for n in places if companion.channels.get(n) is None), None)
        if free is None:
            raise AppRefusedError(400, f"at most {len(places)} channels")
        companion.set_channel(free, name, key)
        companion.mark_changed()

    def leave(self, name: str) -> None:
        companion = self._running()
        index = companion.channels.find_by_name(name)
        if index is None:
            raise AppRefusedError(404, "no such channel")
        companion.remove_channel(index)
        companion.mark_changed()

    def files(self) -> FileShare:
        if self._files is None:
            raise AppRefusedError(503, "the app's node is not on the air")
        return self._files

    async def send_text(
        self, text: str, *, to: str | None, channel: str | None, klass: Class = CHAT
    ) -> tuple[TxResult, str | None]:
        """The answer, and the id a direct message's confirmation will carry."""
        companion = self._running()
        length = len(text.encode())
        if channel is not None:
            index = companion.channels.find_by_name(channel)
            if index is None:
                raise AppRefusedError(404, "no such channel; join it first")
            length += len(f"{companion.prefs.node_name}: ".encode())
            send = companion.send_channel_message(index, text)
        else:
            key = self._contact(to or "")
            send = companion.send_text_message(key, text, attempt=0, wait_for_ack=False)
        if length > MAX_TEXT_BYTES:
            send.close()
            raise AppRefusedError(400, f"the text must fit in {MAX_TEXT_BYTES} bytes")
        ask = _Ask(klass)
        token = _ASK.set(ask)
        try:
            await send
        finally:
            _ASK.reset(token)
        result = ask.result or TxResult("failed")
        if ask.number is None:
            return result, None
        if not result.accepted:
            self._awaited.pop(ask.number, None)
            companion.forget_send(ask.number)
            return result, None
        return result, _hex(ask.number)

    async def send_data(
        self,
        kind: Kind,
        data: bytes,
        *,
        to: bytes | None,
        channel: str | None,
        klass: Class,
        compressed: bool = False,
        plain: bytes | None = None,
    ) -> Sent:
        """plain is the data unpacked, to count what packing it saved."""
        link = self.host.data
        if link is None:
            raise AppRefusedError(503, "data is not available")
        if to is not None:
            path = self._path_to(to)
            return await link.to_node(
                self.name,
                kind,
                data,
                to,
                sender=self._identity(),
                path=path,
                klass=klass,
                compressed=compressed,
                plain=plain,
            )
        if channel is not None and (
            channel not in self._data_channels or channel not in link.channels.names()
        ):
            raise AppRefusedError(404, "no such data channel for this app")
        return await link.to_channel(
            self.name,
            kind,
            data,
            channel=channel,
            klass=klass,
            compressed=compressed,
            plain=plain,
        )

    async def send_note(
        self, text: str, *, to: bytes | None, channel: str | None, klass: Class
    ) -> Sent:
        me = self.public_key()[: compact.SENDER_BYTES]
        data, compressed = notes.pack(me, text)
        plain = me + text.encode()
        return await self.send_data(
            NOTE, data, to=to, channel=channel, klass=klass, compressed=compressed, plain=plain
        )

    async def send_compact(
        self, body: Mapping[str, Any], *, to: bytes | None, channel: str | None, klass: Class
    ) -> tuple[Sent | None, list[str]]:
        """Item 20: how far it got, None if there was nothing new to send, and the readings left
        out as unchanged."""
        report = compact.from_json(self.public_key()[: compact.SENDER_BYTES], body)
        asked = body.get("only_if_changed")
        least = {} if asked is None else compact.steps(asked)
        target = f"channel {channel}" if to is None else to.hex()
        due = self._last_sent.due(target, report.readings, least)
        unchanged = compact.names({n: v for n, v in report.readings.items() if n not in due})
        if unchanged and not due and report.position is None and not report.status:
            return None, unchanged
        report = replace(report, readings=due)
        sent = await self.send_data(
            COMPACT,
            compact.pack(report),
            to=to,
            channel=channel,
            klass=klass,
            plain=report.sender + compact.as_text(report).encode(),
        )
        if sent.last.sent:  # Not when held: it may yet be dropped.
            self._last_sent.note(target, due)
        return sent, unchanged

    def _identity(self) -> LocalIdentity:
        from openhop_core.protocol.identity import LocalIdentity

        return LocalIdentity(self._seed)

    def _path_to(self, key: bytes) -> carriers.Path | None:
        """The direct path to a contact, if its node has told us one; else it is flooded."""
        contact = self._running().contacts.get_by_key(key)
        if contact is None or contact.out_path_len < 0:
            return None
        encoded = contact.out_path_len
        size, count = (encoded >> 6) + 1, encoded & 0x3F
        try:
            return carriers.Path(bytes(contact.out_path[: size * count]), size)
        except ValueError:
            return None
