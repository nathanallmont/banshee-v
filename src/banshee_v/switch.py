"""The radio switch: sole owner of the real radio, with one virtual radio per role."""

from __future__ import annotations

import asyncio
import heapq
import inspect
import itertools
import logging
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from banshee_v.airtime import MAX_PAYLOAD_BYTES, LoraSettings, time_on_air_s
from banshee_v.budget import AirtimeBudget
from banshee_v.classes import CEILINGS, NAMES, Class, classify
from banshee_v.send_rules import source_node

log = logging.getLogger(__name__)

# Readings given to a role for a packet another local role sent (it never crossed the air).
LOCAL_RSSI_DBM = 0
LOCAL_SNR_DB = 0.0
DEFAULT_MAX_QUEUE = 32
# How long stop() lets a packet already on the air finish.
STOP_GRACE_S = 10.0

TxReason = Literal[
    "sent",
    "invalid",
    "over_budget",
    "never_fits",
    "queue_full",
    "failed",
    "stopped",
    "not_attached",
]
RxCallback = Callable[..., Any]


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


@dataclass
class _Pending:
    role: str
    data: bytes
    done: asyncio.Future[TxResult] = field(repr=False)
    klass: Class = 2


class _TxQueue:
    """Item 17, AC2: highest class first (Urgent, Chat, Bulk), oldest first within a class."""

    def __init__(self, max_size: int) -> None:
        self._max = max_size
        self._heap: list[tuple[int, int, _Pending]] = []
        self._order = itertools.count()
        self._ready = asyncio.Event()
        self._closed = False

    def full(self) -> bool:
        return len(self._heap) >= self._max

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
        heapq.heappush(self._heap, (pending.klass, next(self._order), pending))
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

    async def send(self, data: bytes) -> Mapping[str, Any] | None:
        """openHop's contract: transmission metadata on success, None on any failure."""
        result = await self._switch.transmit(self.role, data)
        self.last_result = result
        if not result.sent:
            return None
        self.packets_out += 1
        self.last_activity = self._switch.clock()
        return result.metadata or {}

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
        self._ports: dict[str, VirtualRadio] = {}
        self._queue: _TxQueue | None = None
        self._worker: asyncio.Task[None] | None = None
        self._running = False

    @property
    def sender_alive(self) -> bool:
        """True while the transmit worker is running."""
        return self._running and self._worker is not None and not self._worker.done()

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

    async def transmit(self, role: str, data: bytes) -> TxResult:
        """Class, check, charge and queue one packet, then wait until it has gone or failed.

        Item 17: the packet's class sets how far into the hour's total it may go (AC3) and
        its place in the queue (AC2). A packet over a limit is refused at once with a wait,
        never held in the queue, so it cannot delay one queued after it (AC8).
        """
        if role not in self._ports:
            return TxResult("not_attached")
        if not self._running or self._queue is None:
            return TxResult("stopped")
        if not 1 <= len(data) <= MAX_PAYLOAD_BYTES:
            log.warning("refused packet of %d bytes from %s", len(data), role)
            return TxResult("invalid")
        klass = classify(bytes(data))
        if self._queue.full() and not self._queue.outranks_lowest(klass):
            log.warning("transmit queue full; refused packet from %s", role)
            return TxResult("queue_full")
        source = source_node(bytes(data)) if self.budget.caps_sources(role) else None
        decision = self.budget.request(
            role, time_on_air_s(self._lora, len(data)), ceiling=CEILINGS[klass], source=source
        )
        if not decision.allowed:
            log.warning(
                "airtime: refused %s %s (%s, wait %s s)",
                NAMES[klass],
                role,
                decision.reason,
                decision.wait_s,
            )
            reason: TxReason = "never_fits" if decision.reason == "never_fits" else "over_budget"
            return TxResult(reason, wait_s=decision.wait_s)
        if self._queue.full():
            # A full queue gives way to a higher class; the packet put out keeps its charge.
            evicted = self._queue.evict_lowest()
            log.warning("transmit queue full; dropped a queued packet from %s", evicted.role)
            if not evicted.done.done():
                evicted.done.set_result(TxResult("queue_full"))
        done: asyncio.Future[TxResult] = asyncio.get_running_loop().create_future()
        self._queue.put(_Pending(role, bytes(data), done, klass))
        return await done

    async def _send_loop(self, queue: _TxQueue) -> None:
        while (pending := await queue.get()) is not None:
            try:
                result = await self._send_one(pending)
            except asyncio.CancelledError:
                if not pending.done.done():
                    pending.done.set_result(TxResult("stopped"))
                raise
            if not pending.done.done():
                pending.done.set_result(result)

    async def _send_one(self, pending: _Pending) -> TxResult:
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
