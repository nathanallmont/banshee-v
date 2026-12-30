"""Item 24: watches the roles, the radio and this computer; keeps the history, raises the alerts.

It runs beside the radio and only reads from it. Nothing here can stop a role: every failure is
logged and the next round goes on (AC10).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from banshee_v.alerts import Alert, AlertRules, Alerts, RoleView, View, conditions
from banshee_v.budget import AirtimeBudget
from banshee_v.classes import BULK, Class
from banshee_v.files import on_disk
from banshee_v.history import KEEP_MINUTES, History, HostMinute, RoleMinute
from banshee_v.host import HostReading

log = logging.getLogger(__name__)

TICK_S = 5.0
HOUR_S = 3600.0
RETRY_S = 60.0  # After the disk refused.
SAVE_EVERY_S = 600.0  # AC2: ten minutes' figures in one write; an alert is saved at once.
MOST_WAITING = 24 * 60  # Minutes held for a disk that refuses, then the oldest go.
SPANS = {"day": (1440, 5), "week": (7 * 1440, 60), "month": (KEEP_MINUTES, 180)}  # In minutes.

Health = Callable[[], dict[str, dict[str, Any]]]


@dataclass
class _Tally:
    """One role's minute so far."""

    heard: int = 0
    sent: int = 0
    airtime_s: float = 0.0
    refused: int = 0
    state: str = "stopped"


class Monitor:
    def __init__(
        self,
        history: History,
        *,
        rules: Callable[[], AlertRules],
        modem: Callable[[], str],
        name_of: Callable[[str], str],
        clean: Callable[[], bool],
        read_host: Callable[[], HostReading],
        wall: Callable[[], float] = time.time,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """clean: whether banshee-v was asked to stop, read when it does."""
        self._history, self._rules, self._modem = history, rules, modem
        self._name_of, self._clean, self._read_host = name_of, clean, read_host
        self._wall, self._clock = wall, clock
        self._alerts = Alerts(wall=wall, clock=clock)
        self._health: Health | None = None
        self._budget: AirtimeBudget | None = None
        self._last: dict[str, tuple[int, int]] = {}  # Heard and sent, at the last round.
        self._charged: dict[str, float] = {}
        self._minute = int(wall() // 60)
        self._tallies: dict[str, _Tally] = {}
        self._refusals: deque[tuple[float, str]] = deque()
        self._hour: Counter[str] = Counter()
        self._new_refusals: Counter[str] = Counter()
        self._share_refused: set[str] = set()
        self._total_refused = False
        self._ok_since: float | None = None
        self._host: HostReading | None = None
        self._host_at: int | None = None
        self._roles_due: list[RoleMinute] = []
        self._hosts_due: list[HostMinute] = []
        self._saved_at = clock()
        self._saving: asyncio.Task[None] | None = None
        self._retry_at = clock()
        self._ready = False  # The history is open.
        self._save_failed = self._tick_failed = False

    def attach(self, health: Health, budget: AirtimeBudget) -> None:
        """Called by the service each time the radio (re)starts."""
        self._health, self._budget = health, budget
        self._last = {}
        self._ok_since = None

    def detach(self) -> None:
        """The radio is stopping: count what came in since the last round first."""
        try:
            self._gather()
        except Exception:
            log.exception("counting the last packets before a radio restart failed")
        self._health = self._budget = None

    def refused(self, role: str, why: str, klass: Class) -> None:
        """AC4: the switch refused to send a role's packet."""
        self._refusals.append((self._clock(), role))
        self._hour[role] += 1
        self._new_refusals[role] += 1
        if why == "over_role_share":
            self._share_refused.add(role)
        elif why == "over_total" and klass != BULK:  # Bulk stops at a lower ceiling of its own.
            self._total_refused = True

    def refused_hour(self, role: str) -> int:
        while self._refusals and self._refusals[0][0] <= self._clock() - HOUR_S:
            self._hour[self._refusals.popleft()[1]] -= 1
        return self._hour[role]

    async def run(self) -> None:
        """Until cancelled; what is left is then saved."""
        await self.begin()
        try:
            while True:
                await self.tick()
                await asyncio.sleep(TICK_S)
        finally:
            await self.end()

    async def begin(self) -> None:
        """Open the history and note the restart; without it alerts still show."""
        try:
            await on_disk(self._history.open)
            self._alerts.load(await on_disk(self._history.alerts))
        except Exception as err:
            log.error("history cannot be kept: %s", err)
            return
        self._ready = True
        if self._history.last_stop is not None and self._rules().restart:
            sudden = self._history.last_stop == "sudden"
            self._alerts.event(
                "restart",
                "banshee-v stopped suddenly and started again" if sudden else "banshee-v restarted",
            )
            self._save()

    async def end(self) -> None:
        if not self._ready:
            return
        try:
            self._gather()
            self._close_minute()
        except Exception:
            log.exception("counting the last packets failed")
        await self.saved()
        await self._save_now()
        try:
            await on_disk(functools.partial(self._history.close, clean=self._clean()))
        except Exception as err:
            log.error("the history could not be closed: %s", err)

    async def tick(self) -> None:
        """One round: count, note the minute if it is over, judge the rules, save if due."""
        try:
            await self._round()
            self._tick_failed = False
        except Exception:
            if not self._tick_failed:
                log.exception("alerts and history failed; trying again every few seconds")
            self._tick_failed = True

    async def _round(self) -> None:
        minute = int(self._wall() // 60)
        if self._host_at != minute:
            self._host_at = minute
            host = self._host = await asyncio.to_thread(self._read_host)
            told = [part for part in (host.low_power, host.throttled) if part is not None]
            slowed = any(told) if told else None
            self._hosts_due.append(
                HostMinute(minute, host.cpu, host.memory, host.temperature, host.disk_free, slowed)
            )
        self._gather()
        if minute != self._minute:
            self._close_minute()
        self._judge()
        if self._alerts.changed() or self._clock() - self._saved_at >= SAVE_EVERY_S:
            self._save()

    def _gather(self) -> None:
        """Add what each role did since the last round to its minute."""
        if self._health is None or self._budget is None:
            return
        for role, figures in self._health().items():
            now = (int(figures["packets_in"]), int(figures["packets_out"]))
            before = self._last.get(role, (0, 0))
            tally = self._tallies.setdefault(role, _Tally())
            # A role's counts start again with it; its airtime is counted by the budget.
            tally.heard += now[0] - before[0] if now[0] >= before[0] else now[0]
            tally.sent += now[1] - before[1] if now[1] >= before[1] else now[1]
            charged = self._budget.charged_s(role)
            tally.airtime_s += charged - self._charged.get(role, 0.0)
            tally.state = "stale" if figures["stale"] else figures["state"]
            self._last[role], self._charged[role] = now, charged

    def _close_minute(self) -> None:
        for role, count in self._new_refusals.items():
            self._tallies.setdefault(role, _Tally()).refused += count
        self._new_refusals.clear()
        self._roles_due += [
            RoleMinute(self._minute, role, t.heard, t.sent, t.airtime_s, t.refused, t.state)
            for role, t in self._tallies.items()
        ]
        self._tallies = {}
        self._minute = int(self._wall() // 60)

    def _judge(self) -> None:
        modem = self._modem()
        if modem != "ok":
            self._ok_since = None
        elif self._ok_since is None:
            self._ok_since = self._clock()
        roles, names = None, {}
        used = limit = 0.0
        if self._health is not None and self._budget is not None:
            # A role hears nothing while the radio is away: it is quiet from when that is back.
            back_s = self._clock() - self._ok_since if self._ok_since is not None else 0.0
            roles = {
                role: RoleView(
                    figures["state"],
                    None if figures["idle_s"] is None else min(figures["idle_s"], back_s),
                    self._budget.used_s(role),
                    self._budget.share_s(role),
                    role in self._share_refused,
                )
                for role, figures in self._health().items()
            }
            names = {role: self._name_of(role) for role in roles}
            used, limit = self._budget.used_s(), self._budget.limit_s
        view = View(modem, roles, names, used, limit, self._total_refused, self._host)
        self._share_refused.clear()
        self._total_refused = False
        self._alerts.update(*conditions(self._rules(), view))

    def _save(self) -> None:
        if self._ready and self._clock() >= self._retry_at and self._saving is None:
            self._saving = asyncio.create_task(self._save_now())
            self._saving.add_done_callback(lambda _: setattr(self, "_saving", None))

    async def saved(self) -> None:
        """Wait for a save under way."""
        if self._saving is not None:
            await self._saving

    async def _save_now(self) -> None:
        """Write what is waiting; what the disk refuses waits for the next try."""
        if not self._ready:
            return
        self._saved_at = self._clock()
        roles, self._roles_due = self._roles_due, []
        hosts, self._hosts_due = self._hosts_due, []
        alerts = self._alerts.take_changed()
        try:
            minute = int(self._wall() // 60)
            await on_disk(self._history.save, roles, hosts, alerts, minute)
            self._save_failed = False
        except Exception as err:
            if not self._save_failed:
                log.error("history could not be saved: %s; still trying", err)
            self._save_failed = True
            self._retry_at = self._clock() + RETRY_S
            oldest = int(self._wall() // 60) - MOST_WAITING
            self._roles_due = [r for r in roles if r.minute > oldest] + self._roles_due
            self._hosts_due = [h for h in hosts if h.minute > oldest] + self._hosts_due
            self._alerts.put_back(alerts)

    async def series(self, role: str | None, span: str) -> dict[str, Any]:
        """AC3, AC12: a role's or this computer's figures for a chart; KeyError if no such span."""
        length, step = SPANS[span]
        await self.saved()
        await self._save_now()  # So that the chart is up to date.
        end = (int(self._wall() // 60) // step + 1) * step
        start = end - length
        if role is None:
            found = await on_disk(self._history.host_series, start, end, step)
        else:
            found = await on_disk(self._history.role_series, role, start, end, step)
        return {"start": start * 60, "step_min": step, **found}

    def snapshot(self) -> dict[str, Any]:
        """For the console: what is wrong now, and a number that changes with any alert."""
        return {
            "active": [_shown(alert) for alert in self._alerts.active()],
            "revision": self._alerts.revision,
        }

    def listed(self) -> list[dict[str, Any]]:
        """AC7: every alert held, newest first."""
        return [_shown(alert) for alert in self._alerts.newest()]

    def host_now(self) -> dict[str, Any] | None:
        return None if self._host is None else asdict(self._host)


def _shown(alert: Alert) -> dict[str, Any]:
    fields = ("id", "text", "started", "cleared", "count")
    return {name: getattr(alert, name) for name in fields}
