"""One airtime budget over a rolling window, shared by every role, with a share per role."""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

Reason = Literal["ok", "over_role_share", "over_total", "never_fits"]
# Float slack so that exactly-full budgets are not refused by rounding.
EPSILON = 1e-9


@dataclass(frozen=True)
class Decision:
    """Whether a transmission may go now and, if not, when it could."""

    allowed: bool
    reason: Reason
    wait_s: float | None = None


@dataclass(frozen=True)
class _Use:
    at: float
    role: str
    airtime_s: float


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
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not math.isfinite(window_s) or window_s <= 0:
            raise ValueError("window must be a positive number of seconds")
        self._total = _fraction("total", total_fraction)
        self._window_s = window_s
        self._total_s = self._total * window_s
        self._share_s: dict[str, float] = {}
        self.set_shares(shares)
        self._clock = clock
        self._now = -math.inf
        self._uses: deque[_Use] = deque()

    def set_shares(self, shares: Mapping[str, float]) -> None:
        """Replace every role's share; airtime already used still counts."""
        if not shares:
            raise ValueError("at least one role share is needed")
        for role, share in shares.items():
            if not role:
                raise ValueError("role names must not be empty")
            _fraction(f"share for {role}", share)
        if sum(shares.values()) > self._total + EPSILON:
            raise ValueError("role shares add up to more than the total")
        self._share_s = {role: share * self._window_s for role, share in shares.items()}

    def request(self, role: str, airtime_s: float) -> Decision:
        """Reserve airtime for one packet if both the role and the total allow it."""
        share_s = self._share_s[role]
        if not math.isfinite(airtime_s) or airtime_s <= 0:
            raise ValueError("airtime must be a positive number of seconds")
        if airtime_s > share_s + EPSILON:
            return Decision(allowed=False, reason="never_fits")
        now = self._tick()
        role_uses = [u for u in self._uses if u.role == role]
        role_wait = self._wait(role_uses, share_s, airtime_s, now)
        total_wait = self._wait(self._uses, self._total_s, airtime_s, now)
        if role_wait > 0:
            return Decision(False, "over_role_share", max(role_wait, total_wait))
        if total_wait > 0:
            return Decision(False, "over_total", total_wait)
        self._uses.append(_Use(now, role, airtime_s))
        return Decision(allowed=True, reason="ok")

    def used_s(self, role: str | None = None) -> float:
        """Airtime used in the current window, by one role or by all."""
        if role is not None and role not in self._share_s:
            raise KeyError(role)
        self._tick()
        return sum(u.airtime_s for u in self._uses if role is None or u.role == role)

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
        raise AssertionError("unreachable: a packet that never fits is refused earlier")
