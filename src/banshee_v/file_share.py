"""Item 21: files offered, fetched and passed on over private data channels.

A file is offered in one small packet and sent only when someone asks. Everything is in memory
and gone after a day or a restart. What is heard is never opened, and names are never logged.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import random
import time
from collections import deque
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from banshee_v import file_codec as codec
from banshee_v.channel_keys import ChannelKeys
from banshee_v.envelope import FILE, Message, Source
from banshee_v.file_codec import FileError, Later, Offer, Part, Piece, Want

log = logging.getLogger(__name__)

KEEP_S = 24 * 3600.0
MAX_FILES = 20
MAX_ASKS = 3  # Times a receiver still short asks again.
QUIET_S = 180.0  # With nothing heard for this long, ask again.
OWNER_DELAY_S = 5.0  # Lets the repeaters finish passing on the request.
HOLDER_DELAY_S = (30.0, 60.0)  # Others that hold the file give its owner this long to start.
GAP_TIMES = 4.0  # After each piece, this many times its airtime, for repeaters to pass it on.
TELL_S = 60.0  # A pause longer than this is announced, and at most this often.
RETRY_S = 30.0
MAX_FAILURES = 10

State = Literal["offered", "getting", "ready", "failed"]


class Link(Protocol):
    """The part of the data link this uses."""

    channels: ChannelKeys

    async def to_channel(self, role: str, kind: Any, data: bytes, *, channel: str) -> Any: ...
    def airtime_for(self, size: int) -> float: ...
    def bulk_wait_s(self, role: str, size: int) -> float: ...


@dataclass
class _Sending:
    """Pieces asked of us and still to go."""

    numbers: deque[int]
    start_at: float
    last: int
    started: bool = False
    paused_until: float = 0.0


@dataclass
class _File:
    file_id: bytes
    channel_key: bytes
    name: str
    size: int
    at: float
    state: State = "offered"
    mine: bool = False  # Offered from here.
    data: bytes | None = None
    role: str = ""  # Our node that sends for it.
    note: str = ""
    # Fetching.
    pieces: dict[int, bytes] = field(default_factory=dict)
    next_number: int = 0
    asks: int = 0
    deadline: float | None = None
    # Sending.
    sending: _Sending | None = None
    due: set[str] = field(default_factory=set)  # "want", "later" or "offer", still to go.
    told_at: float = -math.inf
    retry_at: float = 0.0
    failures: int = 0

    @property
    def needed(self) -> int:
        return codec.pieces_in(self.size)

    @property
    def busy(self) -> bool:
        return self.state == "getting" or self.sending is not None or bool(self.due)


def _ref(channel_key: bytes, file_id: bytes) -> str:
    """One name for a file on a channel, which says nothing of the channel's key."""
    return hashlib.sha256(b"banshee-v file" + channel_key + file_id).hexdigest()[:16]


class FileShare:
    """The files one part of this system knows: the admin screen's, or one app's."""

    def __init__(
        self,
        link: Link,
        *,
        allowed: Callable[[], Collection[str]] | None = None,
        on_change: Callable[[dict[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._link = link
        self._allowed = allowed  # The channels it may use; None is every private one.
        self._on_change = on_change
        self._clock, self._wall = clock, wall
        self._files: dict[str, _File] = {}
        self._wake = asyncio.Event()
        self._next_piece_at = 0.0

    # What a person or an app asks for.

    def channels(self) -> dict[bytes, str]:
        held = self._link.channels
        allowed = self._allowed() if self._allowed is not None else None
        return {held.key(n): n for n in held.names() if allowed is None or n in allowed}

    def offer(self, role: str, channel: str, name: str, data: bytes) -> str:
        """Tell a channel of a file; its pieces go only when asked for."""
        if not data:
            raise FileError("the file is empty")
        if len(data) > codec.MAX_FILE_BYTES:
            raise FileError(f"the file must be at most {codec.MAX_FILE_BYTES:,} bytes")
        key = next((k for k, n in self.channels().items() if n == channel), None)
        if key is None:
            raise FileError("no such private data channel")
        ident, now = codec.file_id(data), self._clock()
        self._expire()
        ref = _ref(key, ident)
        file = self._files.get(ref)
        if file is None:
            if not self._make_room():
                raise FileError(f"{MAX_FILES} files are held already; remove one first")
            file = _File(ident, key, codec.clean_name(name), len(data), now)
            self._files[ref] = file
        file.name = codec.clean_name(name)
        file.data, file.mine, file.role, file.at = data, True, role, now
        self._set(ref, file, "ready")
        self._stop_fetching(file)
        file.due.add("offer")
        file.failures, file.retry_at = 0, now
        self._wake.set()
        return ref

    def get(self, ref: str, role: str) -> None:
        file = self._known(ref)
        if file.data is not None or file.state == "getting":
            return
        file.pieces.clear()
        file.next_number = file.asks = file.failures = 0
        file.role, file.retry_at, file.deadline = role, self._clock(), None
        self._set(ref, file, "getting")
        file.due.add("want")
        self._wake.set()

    def cancel(self, ref: str) -> None:
        file = self._known(ref)
        if file.state == "getting":
            self._stop_fetching(file)
            self._set(ref, file, "offered")

    def remove(self, ref: str) -> None:
        self._known(ref)
        del self._files[ref]

    def saved(self, ref: str) -> tuple[str, bytes]:
        """A whole file's name and data."""
        file = self._known(ref)
        if file.data is None:
            raise FileError("the file has not been fetched")
        return file.name, file.data

    def _known(self, ref: str) -> _File:
        self._expire()
        if ref not in self._files:
            raise FileError("no such file; it may have expired")
        return self._files[ref]

    def snapshot(self) -> list[dict[str, Any]]:
        """Newest first; never the channel's key or the file's contents."""
        self._expire()
        names = self.channels()
        shown = [(r, f) for r, f in self._files.items() if f.channel_key in names]
        shown.sort(key=lambda one: one[1].at, reverse=True)
        return [self._report(ref, file, names[file.channel_key]) for ref, file in shown]

    def _report(self, ref: str, file: _File, channel: str) -> dict[str, Any]:
        now = self._clock()
        at = time.gmtime(self._wall() - (now - file.at))
        sending = file.sending
        paused = sending.paused_until - now if sending is not None else 0.0
        return {
            "id": ref,
            "channel": channel,
            "name": file.name,
            "size": file.size,
            "state": file.state,
            "mine": file.mine,
            "at": time.strftime("%H:%M:%S UTC", at),
            "pieces": len(file.pieces),
            "needed": file.needed,
            "to_send": len(sending.numbers) if sending is not None else 0,
            "paused_min": math.ceil(paused / 60) if paused > 0 else 0,
            "note": file.note,
        }

    # What is heard.

    def heard(self, source: Source, message: Message, _to: bytes | None) -> None:
        where, key = source
        if message.kind is not FILE or where != "private" or key not in self.channels():
            return
        part = codec.unpack(message.data)
        self._expire()
        ref = _ref(key, part.file_id)
        if isinstance(part, Offer):
            self._heard_offer(ref, key, part)
            return
        file = self._files.get(ref)
        if file is None:
            return
        if isinstance(part, Want):
            self._heard_want(file, part)
        elif isinstance(part, Piece):
            self._heard_piece(ref, file, part)
        else:
            self._heard_later(ref, file, part)
        self._wake.set()

    def _heard_offer(self, ref: str, key: bytes, offer: Offer) -> None:
        file = self._files.get(ref)
        if file is not None:
            if file.size == offer.size and not file.mine:
                file.at = self._clock()
                renamed, file.name = file.name != offer.name, offer.name
                if file.state == "failed":
                    self._set(ref, file, "offered")
                elif renamed:
                    self._changed(ref, file)
            return
        if not self._make_room():
            return
        file = _File(offer.file_id, key, offer.name, offer.size, self._clock())
        self._files[ref] = file
        self._changed(ref, file)

    def _heard_want(self, file: _File, want: Want) -> None:
        if file.data is None:
            return
        now = self._clock()
        needed = min(want.needed, file.needed)
        sending = file.sending
        if sending is None:
            delay = OWNER_DELAY_S if file.mine else random.uniform(*HOLDER_DELAY_S)  # noqa: S311
            count = min(needed + codec.spare_for(needed), codec.MAX_NUMBERS)
            numbers = [(want.start + n) % codec.MAX_NUMBERS for n in range(count)]
            file.sending = _Sending(deque(numbers), now + delay, numbers[-1])
            file.failures = 0
            return
        # Being sent already: whoever asks now takes what is still to go, and any pieces more.
        short = needed - len(sending.numbers)
        if short > 0:
            more = short + codec.spare_for(short)
            numbers = [(sending.last + 1 + n) % codec.MAX_NUMBERS for n in range(more)]
            sending.numbers.extend(numbers)
            sending.last = numbers[-1]
        if sending.paused_until > now:
            self._tell_later(file, now)

    def _tell_later(self, file: _File, now: float) -> None:
        if now - file.told_at >= TELL_S:
            file.due.add("later")

    def _heard_piece(self, ref: str, file: _File, piece: Piece) -> None:
        if len(piece.data) != codec.piece_bytes(file.size):
            return
        if file.sending is not None:
            # Another holder is sending it: leave it to them, or share what is left.
            if not file.sending.started:
                file.sending = None
            elif piece.number in file.sending.numbers:
                file.sending.numbers.remove(piece.number)
        if file.state != "getting" or piece.number in file.pieces:
            return
        file.pieces[piece.number] = piece.data
        file.note = ""  # No longer paused.
        file.next_number = max(file.next_number, piece.number + 1)
        if file.deadline is not None:
            file.deadline = self._clock() + QUIET_S
        if len(file.pieces) < file.needed:
            self._changed(ref, file)
            return
        data = codec.decode(file.pieces, file.size)
        if codec.file_id(data) != file.file_id:
            log.warning("a file fetched over the radio was damaged; asking again")
            file.pieces.clear()
            self._ask_again(ref, file)
            return
        file.data = data
        self._stop_fetching(file)
        self._set(ref, file, "ready")

    def _heard_later(self, ref: str, file: _File, later: Later) -> None:
        if file.state != "getting" or file.deadline is None:
            return
        file.deadline = self._clock() + later.minutes * 60 + QUIET_S
        file.asks = max(0, file.asks - 1)  # The ask was answered, so it does not count.
        file.note = f"Paused; more in about {max(1, later.minutes)} min"
        self._changed(ref, file)

    # Keeping the list.

    def _set(self, ref: str, file: _File, state: State, note: str = "") -> None:
        file.state, file.note = state, note
        self._changed(ref, file)

    def _changed(self, ref: str, file: _File) -> None:
        name = self.channels().get(file.channel_key)
        if self._on_change is not None and name is not None:
            self._on_change(self._report(ref, file, name))

    @staticmethod
    def _stop_fetching(file: _File) -> None:
        file.pieces.clear()
        file.due.discard("want")
        file.deadline = None

    def _expire(self) -> None:
        cutoff = self._clock() - KEEP_S
        for ref in [ref for ref, file in self._files.items() if file.at <= cutoff]:
            del self._files[ref]

    def _make_room(self) -> bool:
        """Drop the oldest offer nobody here took up; never a file held or being fetched."""
        if len(self._files) < MAX_FILES:
            return True
        idle = [ref for ref, file in self._files.items() if file.data is None and not file.busy]
        if not idle:
            return False
        del self._files[min(idle, key=lambda ref: self._files[ref].at)]
        return True

    # Sending: one packet at a time.

    async def run(self) -> None:
        """Until cancelled."""
        while True:
            self._wake.clear()
            try:
                wait = await self.step()
            except Exception:
                log.exception("sending or fetching a file failed")
                wait = RETRY_S
            try:
                await asyncio.wait_for(self._wake.wait(), wait)
            except TimeoutError:
                continue

    async def step(self) -> float | None:
        """Do what is due now, one packet at most; seconds until there is more, None if unknown."""
        self._expire()
        now = self._clock()
        due: list[float] = []
        for ref, file in list(self._files.items()):
            if file.deadline is not None:
                if file.deadline <= now:
                    self._ask_again(ref, file)
                else:
                    due.append(file.deadline)
            for what in ("want", "later", "offer"):
                if what not in file.due:
                    continue
                if file.retry_at <= now:
                    await self._send_note(ref, file, what)
                    return 0.0
                due.append(file.retry_at)
        senders = [(r, f) for r, f in self._files.items() if f.sending is not None]
        for ref, file in sorted(senders, key=lambda one: one[1].sending.start_at):  # type: ignore[union-attr]
            sending = file.sending
            if sending is None:
                continue
            if not sending.numbers:
                file.sending = None
                self._changed(ref, file)
                continue
            ready = max(sending.start_at, sending.paused_until, file.retry_at, self._next_piece_at)
            if ready > now:
                due.append(ready)
                continue
            if await self._send_piece(ref, file, sending):
                return 0.0
            due.append(sending.paused_until)
        return max(0.0, min(due) - now) if due else None

    def _ask_again(self, ref: str, file: _File) -> None:
        file.deadline = None
        if file.asks >= MAX_ASKS:
            self._stop_fetching(file)
            self._set(ref, file, "failed", "Not enough pieces came")
            return
        file.asks += 1
        file.due.add("want")

    async def _send_note(self, ref: str, file: _File, what: str) -> None:
        now = self._clock()
        part: Part
        if what == "offer":
            part = Offer(file.file_id, file.size, file.name)
        elif what == "want":
            short = max(1, file.needed - len(file.pieces))
            part = Want(file.file_id, short, file.next_number % codec.MAX_NUMBERS)
        else:
            pause = file.sending.paused_until - now if file.sending is not None else 0.0
            if pause <= 0:
                file.due.discard(what)
                return
            part = Later(file.file_id, min(255, math.ceil(pause / 60)))
            file.told_at = now
        if await self._go(ref, file, part) and self._files.get(ref) is file and what in file.due:
            file.due.discard(what)
            if what == "want":
                file.deadline = self._clock() + QUIET_S

    async def _send_piece(self, ref: str, file: _File, sending: _Sending) -> bool:
        """False if it must wait for airtime: half the node's share is left for its own chat."""
        assert file.data is not None  # noqa: S101 - only a file held whole is asked of us.
        now = self._clock()
        size = len(codec.pack(Piece(file.file_id, 0, bytes(codec.piece_bytes(file.size)))))
        wait = self._link.bulk_wait_s(file.role, size)
        if math.isinf(wait):
            file.sending = None
            file.note = "This node's airtime share is too small to send it"
            self._changed(ref, file)
            return True
        if wait > 0:
            sending.paused_until = now + wait
            if wait > TELL_S:
                self._tell_later(file, now)
            self._changed(ref, file)
            return bool(file.due)
        sending.started = True
        number = sending.numbers.popleft()
        if await self._go(ref, file, Piece(file.file_id, number, codec.encode(file.data, number))):
            self._next_piece_at = self._clock() + GAP_TIMES * self._link.airtime_for(size)
        elif file.sending is sending:
            sending.numbers.appendleft(number)
        return True

    async def _go(self, ref: str, file: _File, part: Part) -> bool:
        """True once it is sent; if not, when to try again is set, or the file given up."""
        channel = self.channels().get(file.channel_key)
        if channel is None:  # The channel was removed.
            self._files.pop(ref, None)
            return False
        try:
            sent = await self._link.to_channel(file.role, FILE, codec.pack(part), channel=channel)
        except KeyError:
            self._files.pop(ref, None)
            return False
        if sent.accepted:
            file.failures = 0
            return True
        file.failures += 1
        file.retry_at = self._clock() + max(sent.last.wait_s or RETRY_S, 1.0)
        if sent.last.reason == "never_fits" or (
            sent.last.wait_s is None and file.failures >= MAX_FAILURES
        ):
            self._give_up(ref, file)
        return False

    def _give_up(self, ref: str, file: _File) -> None:
        note = "It could not be sent from this node"
        file.sending = None
        file.due.clear()
        if file.state == "getting":
            self._stop_fetching(file)
            self._set(ref, file, "failed", note)
        else:
            file.note = note
            self._changed(ref, file)
