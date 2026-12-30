"""One airtime budget over a rolling window, shared by every role, with a share per role.

A role over its share may borrow from the airtime no role is given (the total less every
share). Borrowed airtime never comes out of another role's share, so each role can always
send its own share (item 17, AC11: docs/requirements/airtime-scheduler.md).

A role may also give each source node at most a part of its share (item 17, AC5): the
repeater, so one busy node cannot use all of it.

What a repeater sends for the linked site (item 34, AC10) gets at most half of its share, and
never borrows, so the other cell's floods leave this one its airtime.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from banshee_v.classes import BULK, CEILINGS, CHAT, URGENT, Class

Reason = Literal[
    "ok", "over_role_share", "over_source_part", "over_visiting_part", "over_total", "never_fits"
]
# Float slack so that exactly-full budgets are not refused by rounding.
EPSILON = 1e-9
VISITING_PART = 0.5  # Item 34 AC10: of the role's share.


@dataclass(frozen=True)
class Decision:
    """Whether a transmission may go now and, if not, when it could."""

    allowed: bool
    reason: Reason
    wait_s: float | None = None
    borrowed: bool = False


@dataclass(frozen=True)
class _Use:
    at: float
    role: str
    airtime_s: float
    borrowed: bool = False
    source: int | None = None
    klass: Class = BULK
    visiting: bool = False


def _fraction(name: str, value: float, *, allow_zero: bool = False) -> float:
    low_ok = value >= 0 if allow_zero else value > 0
    if not math.isfinite(value) or not low_ok or value > 1:
        raise ValueError(f"{name} must be a fraction above 0 and at most 1")
    return value


class AirtimeBudget:
    """Refuses any transmission that would take a role or the radio over its rolling limit."""

    def __init__(
        self,
        *,
        total_fraction: float,
        window_s: float,
        shares: Mapping[str, float],
        source_parts: Mapping[str, float] | None = None,
        ceilings: Mapping[Class, float] = CEILINGS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not math.isfinite(window_s) or window_s <= 0:
            raise ValueError("window must be a positive number of seconds")
        self._total = _fraction("total", total_fraction)
        self._window_s = window_s
        self._total_s = self._total * window_s
        self._share_s: dict[str, float] = {}
        self._part: dict[str, float] = {}
        self.set_shares(shares, source_parts=source_parts or {})
        self._ceilings: dict[Class, float] = {}
        self.set_ceilings(ceilings)
        self._clock = clock
        self._now = -math.inf
        self._uses: deque[_Use] = deque()
        self._charged: defaultdict[str, float] = defaultdict(float)

    def set_shares(
        self, shares: Mapping[str, float], *, source_parts: Mapping[str, float] | None = None
    ) -> None:
        """Replace every role's share, and its part per source node when given (else kept for
        roles still here); airtime already used still counts."""
        if not shares:
            raise ValueError("at least one role share is needed")
        for role, share in shares.items():
            if not role:
                raise ValueError("role names must not be empty")
            _fraction(f"share for {role}", share)
        if sum(shares.values()) > self._total + EPSILON:
            raise ValueError("role shares add up to more than the total")
        if source_parts is None:
            source_parts = {r: p for r, p in self._part.items() if r in shares}
        for role, part in source_parts.items():
            if role not in shares:
                raise ValueError(f"a source part for {role} needs a share for {role}")
            _fraction(f"source part for {role}", part)
        self._share_s = {role: share * self._window_s for role, share in shares.items()}
        self._part = dict(source_parts)

    def set_ceilings(self, ceilings: Mapping[Class, float]) -> None:
        """Each class's ceiling as a part of the total (item 17, AC3 and AC6): Urgent at the
        whole total, Chat at or below it, Bulk at or below Chat."""
        for klass in (URGENT, CHAT, BULK):
            _fraction(f"ceiling for class {klass}", ceilings[klass])
        if ceilings[URGENT] != 1.0:
            raise ValueError("Urgent may always use the whole total")
        if not ceilings[BULK] <= ceilings[CHAT]:
            raise ValueError("the bulk ceiling must not be above the chat ceiling")
        self._ceilings = {k: ceilings[k] for k in (URGENT, CHAT, BULK)}

    def carry_on(self, earlier: AirtimeBudget) -> None:
        """Count what an earlier budget let go: a radio restart gives no airtime back."""
        self._uses = deque(earlier._uses)
        self._now = earlier._now
        self._charged = earlier._charged.copy()

    def ceiling(self, klass: Class) -> float:
        return self._ceilings[klass]

    def caps_sources(self, role: str) -> bool:
        """True when the role gives each source node only a part of its share (AC5)."""
        return role in self._part

    def request(
        self,
        role: str,
        airtime_s: float,
        *,
        klass: Class | None = None,
        ceiling: float | None = None,
        source: int | None = None,
        visiting: bool = False,
    ) -> Decision:
        """Reserve airtime for one packet from the role's share, or else from the unshared pool.

        klass is the packet's class; its ceiling is the part of the total this packet may take
        the window's use up to (item 17, AC3). An explicit ceiling overrides it; with neither,
        the whole total. The total itself is never passed. source is the node
        the packet came from: a role with a source part gives that node no more (AC5).
        visiting: it is the linked site's (item 34, AC10).
        """
        share_s = self._share_s[role]
        if not math.isfinite(airtime_s) or airtime_s <= 0:
            raise ValueError("airtime must be a positive number of seconds")
        if ceiling is None:
            ceiling = 1.0 if klass is None else self._ceilings[klass]
        limit_s = _fraction("ceiling", ceiling) * self._total_s
        counted: Class = BULK if klass is None else klass
        pool_s = 0.0 if visiting else self.pool_s()
        visiting_s = VISITING_PART * share_s if visiting else math.inf
        part = self._part.get(role) if source is not None else None
        part_s = math.inf if part is None else part * share_s
        if airtime_s > min(max(share_s, pool_s), limit_s, part_s, visiting_s) + EPSILON:
            return Decision(allowed=False, reason="never_fits")
        now = self._tick()
        if part is not None:
            mine = [u for u in self._uses if u.role == role and u.source == source]
            source_wait = self._wait(mine, part_s, airtime_s, now)
            if source_wait > 0:
                return Decision(False, "over_source_part", source_wait)
        if visiting:
            theirs = [u for u in self._uses if u.role == role and u.visiting]
            visiting_wait = self._wait(theirs, visiting_s, airtime_s, now)
            if visiting_wait > 0:
                return Decision(False, "over_visiting_part", visiting_wait)
        total_wait = self._wait(self._uses, limit_s, airtime_s, now)
        own = [u for u in self._uses if u.role == role and not u.borrowed]
        own_wait = self._fit_wait(own, share_s, airtime_s, now)
        if own_wait <= 0 and total_wait <= 0:
            self._charged[role] += airtime_s
            self._uses.append(
                _Use(now, role, airtime_s, source=source, klass=counted, visiting=visiting)
            )
            return Decision(allowed=True, reason="ok")
        lent = [u for u in self._uses if u.borrowed]
        pool_wait = self._fit_wait(lent, pool_s, airtime_s, now)
        if pool_wait <= 0 and total_wait <= 0:
            self._charged[role] += airtime_s
            self._uses.append(
                _Use(now, role, airtime_s, borrowed=True, source=source, klass=counted)
            )
            return Decision(allowed=True, reason="ok", borrowed=True)
        if own_wait <= 0 or pool_wait <= 0:
            return Decision(False, "over_total", total_wait)
        return Decision(False, "over_role_share", max(min(own_wait, pool_wait), total_wait))

    def wait_for_part(self, role: str, airtime_s: float, part: float) -> float:
        """Seconds until this fits in a part of the role's own share (item 21: a file leaves the
        rest for the node's chat); infinite if it never will."""
        now = self._tick()
        own = [u for u in self._uses if u.role == role and not u.borrowed]
        return self._fit_wait(own, part * self._share_s[role], airtime_s, now)

    def pool_s(self) -> float:
        """Airtime per window that no role is given: what a busy role may borrow."""
        return max(0.0, self._total_s - sum(self._share_s.values()))

    def share_s(self, role: str) -> float:
        """A role's own airtime per window."""
        return self._share_s[role]

    @property
    def limit_s(self) -> float:
        """Every role's airtime together, per window."""
        return self._total_s

    def charged_s(self, role: str) -> float:
        """Item 24 AC1: all the airtime a role has used since banshee-v started."""
        return self._charged.get(role, 0.0)

    def used_s(self, role: str | None = None) -> float:
        """Airtime used in the current window, by one role or by all."""
        if role is not None and role not in self._share_s:
            raise KeyError(role)
        self._tick()
        return sum(u.airtime_s for u in self._uses if role is None or u.role == role)

    def used_by_class(self, role: str | None = None) -> dict[Class, float]:
        """Item 17 AC7: airtime used in the current window by class, by one role or by all."""
        if role is not None and role not in self._share_s:
            raise KeyError(role)
        self._tick()
        split: dict[Class, float] = {URGENT: 0.0, CHAT: 0.0, BULK: 0.0}
        for u in self._uses:
            if role is None or u.role == role:
                split[u.klass] += u.airtime_s
        return split

    def source_used_s(self, role: str, source: int) -> float:
        """Airtime one role used in the current window for packets from one source node."""
        self._tick()
        return sum(u.airtime_s for u in self._uses if u.role == role and u.source == source)

    def borrowed_s(self, role: str | None = None) -> float:
        """Borrowed airtime in the current window, by one role or by all."""
        if role is not None and role not in self._share_s:
            raise KeyError(role)
        self._tick()
        return sum(
            u.airtime_s for u in self._uses if u.borrowed and (role is None or u.role == role)
        )

    def _fit_wait(
        self, uses: Iterable[_Use], limit_s: float, airtime_s: float, now: float
    ) -> float:
        """As _wait, but infinite when the packet is bigger than the limit itself."""
        if airtime_s > limit_s + EPSILON:
            return math.inf
        return self._wait(uses, limit_s, airtime_s, now)

    def _tick(self) -> float:
        # Never let time run backwards: a clock step back must not free budget.
        self._now = max(self._now, self._clock())
        while self._uses and self._uses[0].at + self._window_s <= self._now:
            self._uses.popleft()
        return self._now

    def _wait(self, uses: Iterable[_Use], limit_s: float, airtime_s: float, now: float) -> float:
        """Seconds until enough of these uses expire for the packet to fit; 0 if it fits now."""
        ordered = list(uses)
        excess = sum(u.airtime_s for u in ordered) + airtime_s - limit_s
        if excess <= EPSILON:
            return 0.0
        freed = 0.0
        for use in ordered:
            freed += use.airtime_s
            if freed >= excess - EPSILON:
                return use.at + self._window_s - now
        raise AssertionError("unreachable: a packet bigger than the limit is refused earlier")
