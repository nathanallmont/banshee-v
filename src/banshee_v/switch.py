"""The radio switch: sole owner of the real radio, with one virtual radio per role."""

from __future__ import annotations

import asyncio
import heapq
import inspect
import itertools
import logging
import math
import random
import time
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from banshee_v.airtime import MAX_PAYLOAD_BYTES, LoraSettings, time_on_air_s
from banshee_v.budget import AirtimeBudget
from banshee_v.classes import BULK, NAMES, URGENT, Class, classify
from banshee_v.listen import ListenRules, ListenStats
from banshee_v.send_rules import source_node

log = logging.getLogger(__name__)

# Readings given to a role for a packet another local role sent (it never crossed the air).
LOCAL_RSSI_DBM = 0
LOCAL_SNR_DB = 0.0
DEFAULT_MAX_QUEUE = 32
# How long stop() lets a packet already on the air finish.
STOP_GRACE_S = 10.0
# Item 25 AC7: how long one channel scan may wait for the modem. openHop's scan answers "clear"
# when the modem never replies, so a scan that takes this long is counted as failed: a real scan
# answers in tens of milliseconds (2 symbols, at most about 130 ms at SF12, 62.5 kHz).
SCAN_TIMEOUT_S = 1.0
SCAN_NO_ANSWER_S = 0.5

TxReason = Literal[
    "sent",
    "invalid",
    "over_budget",
    "never_fits",
    "queue_full",
    "failed",
    "stopped",
    "not_attached",
    "channel_busy",
    "held",
    "skipped",
]
RxCallback = Callable[..., Any]

# Item 22: where packets sent from the present task go instead of the radio; True if they went.
# While it is set nothing that task, or one it starts, sends can be transmitted.
ELSEWHERE: ContextVar[Callable[[bytes], bool] | None] = ContextVar("elsewhere", default=None)


class PhysicalRadio(Protocol):
    """The part of openHop's radio interface the switch uses."""

    async def send(self, data: bytes) -> Mapping[str, Any] | None: ...
    def set_rx_callback(self, callback: Callable[[bytes], None] | None) -> None: ...
    def get_last_rssi(self) -> Any: ...
    def get_last_snr(self) -> Any: ...


@dataclass(frozen=True)
class TxResult:
    """What happened to one packet a role asked to send."""

    reason: TxReason
    wait_s: float | None = None
    metadata: Mapping[str, Any] | None = None

    @property
    def sent(self) -> bool:
        return self.reason == "sent"

    @property
    def accepted(self) -> bool:
        """Sent, or (item 25 AC4) a Bulk packet held for a quiet channel and still queued."""
        return self.reason in ("sent", "held")


@dataclass
class _Pending:
    role: str
    port: VirtualRadio = field(repr=False)
    data: bytes
    done: asyncio.Future[TxResult] = field(repr=False)
    klass: Class = 2
    # Item 25 AC4: when it was first queued and its place in line; a Bulk packet put back keeps
    # both, so it stays ahead of Bulk queued after it (item 17 AC2) and its 60 s still runs.
    queued_at: float = field(default_factory=time.monotonic)
    order: int | None = None
    # Item 25 AC4: its role was told "held" and let go; the switch counts it if it goes.
    held: bool = False
    # Item 18 AC7: asked just before it goes on the air; False and it is not sent.
    wanted: Callable[[bytes], bool] | None = None


class _TxQueue:
    """Item 17, AC2: highest class first (Urgent, Chat, Bulk), oldest first within a class."""

    def __init__(self, max_size: int) -> None:
        self._max = max_size
        self._heap: list[tuple[int, int, _Pending]] = []
        self._order = itertools.count()
        self._ready = asyncio.Event()
        self._closed = False

    def count(self, role: str) -> int:
        return sum(queued.role == role for _, _, queued in self._heap)

    def holding(self) -> bool:
        """True while a Bulk packet is held for a quiet channel."""
        return any(queued.held for _, _, queued in self._heap)

    def full(self) -> bool:
        return len(self._heap) >= self._max

    @property
    def closed(self) -> bool:
        return self._closed

    def has_above(self, klass: Class) -> bool:
        """True when a packet of a higher class than this one is queued."""
        return any(queued.klass < klass for _, _, queued in self._heap)

    def outranks_lowest(self, klass: Class) -> bool:
        """True when a packet of this class ranks above the lowest packet queued."""
        return any(klass < queued.klass for _, _, queued in self._heap)

    def evict_lowest(self) -> _Pending:
        """Take out the newest packet of the lowest class queued, to make room (AC8)."""
        lowest = max(self._heap, key=lambda item: (item[0], item[1]))
        self._heap.remove(lowest)
        heapq.heapify(self._heap)
        return lowest[2]

    def put(self, pending: _Pending) -> None:
        if pending.order is None:
            pending.order = next(self._order)
        heapq.heappush(self._heap, (pending.klass, pending.order, pending))
        self._ready.set()

    async def get(self) -> _Pending | None:
        """The next packet to send, or None once closed (packets left are drained by close)."""
        while not self._heap:
            if self._closed:
                return None
            self._ready.clear()
            await self._ready.wait()
        return heapq.heappop(self._heap)[2]

    def close(self) -> list[_Pending]:
        """Stop taking packets; hand back every packet still queued."""
        self._closed = True
        left = [pending for _, _, pending in sorted(self._heap)]
        self._heap.clear()
        self._ready.set()
        return left


def _reading(value: Any, kind: type[int] | type[float]) -> Any:
    """A finite signal reading as int or float, or None."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return kind(value)


class VirtualRadio:
    """One role's radio, with openHop's radio interface, so an unmodified openHop node runs."""

    def __init__(self, switch: RadioSwitch, role: str) -> None:
        self._switch = switch
        self.role = role
        self._callback: RxCallback | None = None
        self._last_rssi: int | None = None
        self._last_snr: float | None = None
        self.last_rx_local = False
        self.packets_in = 0
        self.packets_out = 0
        self.last_activity = switch.clock()
        self.last_result: TxResult | None = None
        # Item 27 AC7: Chat and Bulk packets this role may have queued at once; None is no limit.
        self.max_queued: int | None = None
        self._tasks: set[asyncio.Future[Any]] = set()

    def begin(self) -> bool:
        return True

    def sleep(self) -> None:
        """The real radio belongs to the switch; a role cannot put it to sleep."""

    async def wait_for_rx(self) -> bytes:
        raise NotImplementedError("Use set_rx_callback(callback) to receive packets.")

    def set_rx_callback(self, callback: RxCallback | None) -> None:
        self._callback = callback

    def get_last_rssi(self) -> int:
        return self._last_rssi if self._last_rssi is not None else 0

    def get_last_snr(self) -> float:
        return self._last_snr if self._last_snr is not None else 0.0

    async def send(
        self,
        data: bytes,
        wanted: Callable[[bytes], bool] | None = None,
        klass: Class | None = None,
        *,
        visiting: bool = False,
    ) -> Mapping[str, Any] | None:
        """openHop's contract: transmission metadata on success, None on any failure."""
        elsewhere = ELSEWHERE.get()
        if elsewhere is not None:
            self.last_result = TxResult("sent" if elsewhere(data) else "failed")
            return {} if self.last_result.sent else None
        result = await self._switch.transmit(self.role, data, wanted, klass, visiting=visiting)
        self.last_result = result
        if not result.accepted:
            return None
        if result.sent:
            self.counted_sent()
        # A held packet is counted when it really goes (the switch calls counted_sent then).
        return result.metadata or {}

    def counted_sent(self) -> None:
        self.packets_out += 1
        self.last_activity = self._switch.clock()

    def _deliver(self, data: bytes, rssi: int | None, snr: float | None, *, local: bool) -> None:
        callback = self._callback
        if callback is None:
            return
        self._last_rssi, self._last_snr, self.last_rx_local = rssi, snr, local
        self.packets_in += 1
        self.last_activity = self._switch.clock()
        outcome = callback(data, rssi, snr)
        if inspect.isawaitable(outcome):
            task = asyncio.ensure_future(outcome)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)


def radio_lost(radio: Any) -> bool:
    """True while a radio that can tell says it is not connected; any other is always there."""
    return getattr(radio, "connected", True) is False


class RadioSwitch:
    """Shares one radio: every reception to every role, one transmit queue, one airtime budget."""

    def __init__(
        self,
        radio: PhysicalRadio,
        budget: AirtimeBudget,
        lora: LoraSettings,
        *,
        max_queue: int = DEFAULT_MAX_QUEUE,
        clock: Callable[[], float] = time.monotonic,
        on_sent: Callable[[bytes], None] | None = None,
        on_sent_by: Callable[[str, bytes], None] | None = None,
        on_heard: Callable[[bytes, int | None, float | None], None] | None = None,
        listen: ListenRules | None = None,
        on_refused: Callable[[str, str, Class], None] | None = None,
    ) -> None:
        if max_queue < 1:
            raise ValueError("the queue must hold at least one packet")
        self._radio = radio
        self.budget = budget
        self._lora = lora
        self._max_queue = max_queue
        self.clock = clock
        self._on_sent = on_sent
        self._on_sent_by = on_sent_by  # Item 6: which role sent it, for echo tracking.
        self._on_heard = on_heard
        self._on_refused = on_refused  # Item 24 AC4: the role, the reason and the class.
        # Item 25: the switch listens before each send, so the class decides the give-up (AC3).
        # None, or a radio with no channel scan, sends straight away as before.
        self._listen = listen
        self._stats = ListenStats()
        self._ports: dict[str, VirtualRadio] = {}
        self._queue: _TxQueue | None = None
        self._worker: asyncio.Task[None] | None = None
        self._running = False
        self._holding = False  # The packet in hand is one held for a quiet channel.

    @property
    def sender_alive(self) -> bool:
        """True while the transmit worker is running."""
        return self._running and self._worker is not None and not self._worker.done()

    def listen_stats(self) -> dict[str, Any]:
        """Item 25 AC5: this hour's sends, busy channels, waits, forced and Bulk put back."""
        return self._stats.snapshot()

    def attach(self, role: str) -> VirtualRadio:
        """Give a role its virtual radio; one per role, and only roles with a budget share."""
        if role in self._ports:
            raise ValueError(f"role {role!r} is already attached")
        try:
            self.budget.used_s(role)
        except KeyError:
            raise ValueError(f"role {role!r} has no airtime share") from None
        port = VirtualRadio(self, role)
        self._ports[role] = port
        return port

    def detach(self, role: str) -> None:
        self._ports.pop(role, None)

    async def start(self) -> None:
        """Take the radio. Must run inside the event loop the radio calls back on."""
        if self._running:
            return
        self._queue = _TxQueue(self._max_queue)
        self._running = True
        self._worker = asyncio.create_task(self._send_loop(self._queue))
        self._radio.set_rx_callback(self._on_rx)

    async def stop(self) -> None:
        """Release the radio: queued packets end as stopped; one already sending may finish."""
        if not self._running:
            return
        self._running = False
        self._radio.set_rx_callback(None)
        queue, worker = self._queue, self._worker
        self._queue = self._worker = None
        if queue is None or worker is None:
            return
        # The worker finishes the packet in hand, then finds the queue closed.
        for pending in queue.close():
            if not pending.done.done():
                pending.done.set_result(TxResult("stopped"))
        try:
            await asyncio.wait_for(worker, STOP_GRACE_S)
        except TimeoutError:
            log.error("radio send still running after %s s; cancelled", STOP_GRACE_S)

    async def transmit(
        self,
        role: str,
        data: bytes,
        wanted: Callable[[bytes], bool] | None = None,
        klass: Class | None = None,
        *,
        visiting: bool = False,
    ) -> TxResult:
        """Class, check, charge and queue one packet, then wait until it has gone or failed.

        Item 17: the packet's class sets how far into the hour's total it may go (AC3) and
        its place in the queue (AC2). A packet over a limit is refused at once with a wait,
        never held in the queue, so it cannot delay one queued after it (AC8). A packet no
        longer wanted once the channel is quiet is not sent (item 18 AC7); it keeps its charge.
        banshee-v data is sent at its own kind's class (item 26 AC5), not its header's.
        visiting: a repeater sends it for the linked site, in that site's part (item 34 AC10).
        """
        if ELSEWHERE.get() is not None:
            return TxResult("failed")
        if role not in self._ports:
            return TxResult("not_attached")
        if not self._running or self._queue is None:
            return TxResult("stopped")
        if not 1 <= len(data) <= MAX_PAYLOAD_BYTES:
            log.warning("refused packet of %d bytes from %s", len(data), role)
            return TxResult("invalid")
        if radio_lost(self._radio):
            return TxResult("failed")  # Before it is charged: nothing waits for a lost radio.
        if klass is None:
            klass = classify(bytes(data))
        port = self._ports[role]
        limit = port.max_queued
        if limit is not None and klass != URGENT and self._queue.count(role) >= limit:
            self._note_refused(role, "queue_full", klass)
            return TxResult("queue_full")
        if self._queue.full() and not self._queue.outranks_lowest(klass):
            log.warning("transmit queue full; refused packet from %s", role)
            self._note_refused(role, "queue_full", klass)
            return TxResult("queue_full")
        source = source_node(bytes(data)) if self.budget.caps_sources(role) else None
        decision = self.budget.request(
            role,
            time_on_air_s(self._lora, len(data)),
            klass=klass,
            source=source,
            visiting=visiting,
        )
        if not decision.allowed:
            log.warning(
                "airtime: refused %s %s (%s, wait %s s)",
                NAMES[klass],
                role,
                decision.reason,
                decision.wait_s,
            )
            self._note_refused(role, decision.reason, klass)
            reason: TxReason = "never_fits" if decision.reason == "never_fits" else "over_budget"
            return TxResult(reason, wait_s=decision.wait_s)
        if self._queue.full():
            # A full queue gives way to a higher class; the packet put out keeps its charge.
            evicted = self._queue.evict_lowest()
            log.warning("transmit queue full; dropped a queued packet from %s", evicted.role)
            self._note_refused(evicted.role, "queue_full", evicted.klass)
            if not evicted.done.done():
                evicted.done.set_result(TxResult("queue_full"))
        done: asyncio.Future[TxResult] = asyncio.get_running_loop().create_future()
        pending = _Pending(role, port, bytes(data), done, klass, wanted=wanted)
        if klass == BULK and (self._queue.holding() or self._holding):
            # It goes after the one held (item 25 AC4), so its role is let go now as well.
            pending.held = True
            self._stats.note("put_back")
            done.set_result(TxResult("held"))
        self._queue.put(pending)
        return await done

    def _note_refused(self, role: str, why: str, klass: Class) -> None:
        if self._on_refused is not None:
            try:
                self._on_refused(role, why, klass)
            except Exception:
                log.exception("recording a refused packet failed")

    async def _send_loop(self, queue: _TxQueue) -> None:
        while (pending := await queue.get()) is not None:
            self._holding = pending.held
            try:
                result = await self._send_one(pending, queue)
            except asyncio.CancelledError:
                if not pending.done.done():
                    pending.done.set_result(TxResult("stopped"))
                raise
            finally:
                self._holding = False
            if result is not None and not pending.done.done():
                pending.done.set_result(result)

    async def _wait_for_quiet(self, pending: _Pending, queue: _TxQueue) -> tuple[str, float, bool]:
        """Item 25 AC2, AC3, AC7: scan until the channel is clear or the wait runs out.

        Returns the outcome (clear, forced, put_back, scan_failed or off), the seconds waited
        and whether the channel was ever busy. Urgent and Chat go anyway after the wait; Bulk
        is put back instead, and sooner if a higher class is queued behind it (AC4).
        """
        rules = self._listen
        scan = getattr(self._radio, "perform_cad", None)
        if rules is None or scan is None:
            return "off", 0.0, False
        start = time.monotonic()
        deadline = start + rules.max_wait_s
        busy_seen = False
        while True:
            try:
                asked = time.monotonic()
                busy = await scan(timeout=SCAN_TIMEOUT_S)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("channel scan failed; sending without it", exc_info=True)
                return "scan_failed", time.monotonic() - start, busy_seen
            if time.monotonic() - asked >= SCAN_NO_ANSWER_S:
                log.warning("channel scan got no answer from the modem; sending without it")
                return "scan_failed", time.monotonic() - start, busy_seen
            if not busy:
                return "clear", time.monotonic() - start, busy_seen
            busy_seen = True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                give_up = "put_back" if pending.klass == BULK else "forced"
                return give_up, time.monotonic() - start, True
            if pending.klass == BULK and queue.has_above(BULK):
                return "put_back", time.monotonic() - start, True
            # Jitter keeps two nodes from retrying in step; not a secret, so not crypto-grade.
            gap = rules.retry_s * random.uniform(0.5, 1.5)  # noqa: S311
            await asyncio.sleep(min(gap, remaining))

    def _put_back(self, pending: _Pending, queue: _TxQueue, rules: ListenRules) -> TxResult | None:
        """Item 25 AC4: back in the queue behind higher classes, its airtime charge kept."""
        if queue.closed:
            return TxResult("stopped")
        if time.monotonic() - pending.queued_at >= rules.bulk_max_queued_s:
            self._stats.note("dropped")
            log.warning("channel busy; dropped a Bulk packet from %s", pending.role)
            self._note_refused(pending.role, "channel_busy", pending.klass)
            return TxResult("channel_busy")
        if queue.full():
            self._stats.note("dropped")
            log.warning("channel busy and queue full; dropped a Bulk packet from %s", pending.role)
            self._note_refused(pending.role, "queue_full", pending.klass)
            return TxResult("queue_full")
        queue.put(pending)
        if not pending.held:
            # Counted once per packet, and its role let go at once: openHop roles send one
            # packet at a time (and a guest's driver waits 10 s at most), so waiting here would
            # hold their ACKs and chat behind this packet.
            pending.held = True
            self._stats.note("put_back")
            if not pending.done.done():
                pending.done.set_result(TxResult("held"))
        return None

    def _gone(self, pending: _Pending) -> bool:
        """True once its role has stopped, or was started again: nothing it left is sent."""
        return self._ports.get(pending.role) is not pending.port

    @staticmethod
    def _still_wanted(pending: _Pending) -> bool:
        if pending.wanted is None:
            return True
        try:
            return pending.wanted(pending.data)
        except Exception:
            log.exception("checking whether to relay failed; sending")
            return True

    async def _send_one(self, pending: _Pending, queue: _TxQueue) -> TxResult | None:
        """Send one packet; None when a Bulk packet went back in the queue (item 25 AC4)."""
        if self._gone(pending):
            return TxResult("stopped")
        if radio_lost(self._radio):
            return TxResult("failed")
        outcome, waited_s, busy = await self._wait_for_quiet(pending, queue)
        if self._gone(pending):
            return TxResult("stopped")
        if not self._still_wanted(pending):
            return TxResult("skipped")
        if outcome == "put_back" and self._listen is not None:
            return self._put_back(pending, queue, self._listen)
        if outcome == "scan_failed":
            self._stats.note("scan_failed")
        if outcome == "forced":
            log.warning("channel busy for %.1f s; sent %s anyway", waited_s, NAMES[pending.klass])
        self._stats.sent(waited_s, busy=busy, forced=outcome == "forced")
        try:
            metadata = await self._radio.send(pending.data)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("radio send failed for %s", pending.role)
            return TxResult("failed")
        if metadata is None:
            log.warning("radio send failed for %s", pending.role)
            return TxResult("failed")
        if self._on_sent is not None:
            try:
                self._on_sent(pending.data)
            except Exception:
                log.exception("recording a sent packet failed")
        if self._on_sent_by is not None:
            try:
                self._on_sent_by(pending.role, pending.data)
            except Exception:
                log.exception("recording a sent packet failed")
        for role, port in list(self._ports.items()):
            if role != pending.role:
                self._safe_deliver(port, pending.data, LOCAL_RSSI_DBM, LOCAL_SNR_DB, local=True)
        sender = self._ports.get(pending.role)
        if pending.held and sender is not None:
            sender.counted_sent()
        return TxResult("sent", metadata=metadata)

    def _on_rx(self, data: bytes) -> None:
        # Read the readings now, before the radio can overwrite them with the next frame.
        rssi = _reading(self._radio.get_last_rssi(), int)
        snr = _reading(self._radio.get_last_snr(), float)
        if not 1 <= len(data) <= MAX_PAYLOAD_BYTES:
            log.warning("dropped a %d-byte frame from the radio", len(data))
            return
        if self._on_heard is not None:
            try:
                self._on_heard(bytes(data), rssi, snr)
            except Exception:
                log.exception("recording a heard packet failed")
        for port in list(self._ports.values()):
            self._safe_deliver(port, bytes(data), rssi, snr, local=False)

    @staticmethod
    def _safe_deliver(
        port: VirtualRadio, data: bytes, rssi: int | None, snr: float | None, *, local: bool
    ) -> None:
        try:
            port._deliver(data, rssi, snr, local=local)
        except Exception:
            log.exception("role %s failed to take a packet", port.role)
