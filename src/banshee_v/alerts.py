"""Item 24: what counts as a problem, and when its alert starts and clears.

An alert starts as soon as its condition holds, and clears once the condition has been gone for
a while, so a fault that comes and goes is one alert (AC6). Alerts show on the console only (AC8).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace

from banshee_v.host import HostReading

CLEAR_AFTER_S = 300.0
KEPT = 500  # In memory and on the screen; the history holds 30 days of them.

Key = tuple[str, str]  # The rule, and which role or part of it.


@dataclass(frozen=True)
class AlertRules:
    """AC9: set on the admin screen; a number of 0 turns its rule off."""

    share_percent: int = 95
    total_percent: int = 90
    quiet_minutes: int = 10
    hot_c: int = 75
    disk_free_percent: int = 10
    radio: bool = True
    crash: bool = True
    restart: bool = True
    power: bool = True


@dataclass(frozen=True)
class RoleView:
    state: str
    idle_s: float | None
    used_s: float
    share_s: float
    share_refused: bool = False  # A send was just refused because the share is used up.


@dataclass(frozen=True)
class View:
    """What the rules look at; roles is None while the radio restarts, host while unread."""

    modem: str
    roles: Mapping[str, RoleView] | None
    names: Mapping[str, str] = field(default_factory=dict)
    used_s: float = 0.0
    limit_s: float = 0.0
    total_refused: bool = False
    host: HostReading | None = None


@dataclass(frozen=True)
class Alert:
    id: int
    rule: str
    subject: str
    text: str
    started: float
    cleared: float | None
    count: int = 1


def conditions(rules: AlertRules, view: View) -> tuple[dict[Key, str], frozenset[str]]:
    """What is wrong now, and the rules that cannot be judged at the moment."""
    found: dict[Key, str] = {}
    unknown: set[str] = set()
    if view.roles is None:
        unknown |= {"share", "quiet", "crash", "radio", "total"}
    else:
        _radio_conditions(rules, view, view.roles, found, unknown)
    _host_conditions(rules, view.host or HostReading(), found, unknown)
    return found, frozenset(unknown - _off(rules))


def _off(rules: AlertRules) -> set[str]:
    """Rules turned off: an alert one of them had raised clears."""
    on = {
        "share": rules.share_percent,
        "total": rules.total_percent,
        "quiet": rules.quiet_minutes,
        "hot": rules.hot_c,
        "disk": rules.disk_free_percent,
        "radio": rules.radio,
        "crash": rules.crash,
        "power": rules.power,
    }
    return {rule for rule, value in on.items() if not value}


def _radio_conditions(
    rules: AlertRules,
    view: View,
    roles: Mapping[str, RoleView],
    found: dict[Key, str],
    unknown: set[str],
) -> None:
    def name(role: str) -> str:
        return view.names.get(role, role)

    if rules.radio and view.modem != "ok":
        found["radio", ""] = f"The radio is {view.modem}"
    for role, seen in roles.items():
        # Sends are refused a little short of a full share: the next packet would not fit.
        full = seen.used_s >= seen.share_s * rules.share_percent / 100 or seen.share_refused
        if rules.share_percent and full:
            found["share", role] = f"{name(role)} has used up its airtime share"
        if rules.crash and seen.state == "crashed":
            found["crash", role] = f"{name(role)} stopped by itself"
    if rules.total_percent and (
        view.used_s >= view.limit_s * rules.total_percent / 100 or view.total_refused
    ):
        found["total", ""] = "The radio has nearly used up its airtime for the hour"
    if view.modem != "ok":
        unknown.add("quiet")  # Of course they hear nothing.
    elif rules.quiet_minutes:
        running = {r: seen for r, seen in roles.items() if seen.state == "running"}
        quiet = [r for r, s in running.items() if (s.idle_s or 0) > rules.quiet_minutes * 60]
        minutes = f"{rules.quiet_minutes} minutes"
        if len(quiet) > 1 and len(quiet) == len(running):
            found["quiet", ""] = f"No role has heard or sent anything for {minutes}"
        else:
            for role in quiet:
                found["quiet", role] = f"{name(role)} has heard and sent nothing for {minutes}"


def _host_conditions(
    rules: AlertRules, host: HostReading, found: dict[Key, str], unknown: set[str]
) -> None:
    if host.temperature is None:
        unknown.add("hot")
    elif rules.hot_c and host.temperature >= rules.hot_c:
        found["hot", ""] = f"The host computer is hot: {host.temperature:.0f} °C"
    if host.low_power is None and host.throttled is None:
        unknown.add("power")
    if rules.power and host.low_power:
        found["power", "voltage"] = "The host computer's power supply is too weak"
    if rules.power and host.throttled:
        found["power", "throttled"] = "The host computer has slowed itself down"
    if host.disk_free is None:
        unknown.add("disk")
    elif host.disk_free < rules.disk_free_percent:
        found["disk", ""] = f"Storage is nearly full: {host.disk_free:.0f}% free"


class Alerts:
    """The alerts now on, and the newest of those that were."""

    def __init__(
        self,
        *,
        wall: Callable[[], float] = time.time,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._wall, self._clock = wall, clock
        self._alerts: dict[int, Alert] = {}
        self._active: dict[Key, int] = {}
        self._gone: dict[Key, tuple[float, float]] = {}  # When it stopped: by clock, by wall.
        self._changed: set[int] = set()
        self.revision = 0

    def load(self, alerts: Iterable[Alert]) -> None:
        """Those from before a restart, oldest first; one still on carries on."""
        for alert in alerts:
            self._alerts[alert.id] = alert
            if alert.cleared is None:
                self._active[alert.rule, alert.subject] = alert.id

    def update(self, now: Mapping[Key, str], unknown: frozenset[str] = frozenset()) -> None:
        for key, text in now.items():
            self._gone.pop(key, None)
            if key not in self._active:
                self._active[key] = self._new(key, text, None)
        for key, ident in list(self._active.items()):
            if key in now:
                continue
            if key[0] in unknown:
                self._gone.pop(key, None)
                continue
            gone_at, gone_wall = self._gone.setdefault(key, (self._clock(), self._wall()))
            if self._clock() - gone_at >= CLEAR_AFTER_S:
                self._put(replace(self._alerts[ident], cleared=gone_wall))
                del self._active[key], self._gone[key]

    def event(self, rule: str, text: str) -> None:
        """Something over as soon as it happened; again soon after, it only adds to the count."""
        wall = self._wall()
        for last in self.newest():
            if last.rule != rule:
                continue
            if last.cleared is not None and 0 <= wall - last.cleared < CLEAR_AFTER_S:
                self._put(replace(last, text=text, cleared=wall, count=last.count + 1))
                return
            break
        self._new((rule, ""), text, wall)

    def _new(self, key: Key, text: str, cleared: float | None) -> int:
        ident = max(self._alerts, default=0) + 1
        self._put(Alert(ident, *key, text, self._wall(), cleared))
        on = set(self._active.values())
        for old in sorted(self._alerts)[: max(0, len(self._alerts) - KEPT)]:
            if old not in on and old not in self._changed:
                del self._alerts[old]
        return ident

    def _put(self, alert: Alert) -> None:
        self._alerts[alert.id] = alert
        self._changed.add(alert.id)
        self.revision += 1

    def active(self) -> list[Alert]:
        return [alert for alert in self.newest() if alert.cleared is None]

    def newest(self) -> list[Alert]:
        return [self._alerts[ident] for ident in sorted(self._alerts, reverse=True)]

    def changed(self) -> bool:
        return bool(self._changed)

    def take_changed(self) -> list[Alert]:
        """Those to save, once each; put_back returns them if the save failed."""
        changed = [self._alerts[ident] for ident in sorted(self._changed)]
        self._changed.clear()
        return changed

    def put_back(self, alerts: Iterable[Alert]) -> None:
        self._changed |= {alert.id for alert in alerts}
