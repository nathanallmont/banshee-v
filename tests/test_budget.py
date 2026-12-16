"""AC5: one airtime budget over a rolling window, with a share per role."""

import math

import pytest

from banshee_v.budget import AirtimeBudget


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


SHARES = {"companion": 0.04, "room": 0.04}


def make(clock: FakeClock) -> AirtimeBudget:
    # 8% of a 100 s window: total 8 s, each role 4 s, nothing left over to borrow.
    return AirtimeBudget(total_fraction=0.08, window_s=100.0, shares=SHARES, clock=clock)


def make_with_pool(clock: FakeClock) -> AirtimeBudget:
    # 10% of a 100 s window: total 10 s, each role 4 s, 2 s unshared to borrow.
    return AirtimeBudget(total_fraction=0.10, window_s=100.0, shares=SHARES, clock=clock)


def test_within_share_is_allowed_and_counted() -> None:
    clock = FakeClock()
    budget = make(clock)
    decision = budget.request("companion", 1.5)
    assert decision.allowed
    assert decision.reason == "ok"
    assert budget.used_s("companion") == pytest.approx(1.5)
    assert budget.used_s() == pytest.approx(1.5)


def test_over_the_role_share_is_refused_with_the_wait() -> None:
    clock = FakeClock()
    budget = make(clock)
    assert budget.request("companion", 3.0).allowed
    clock.now += 10
    assert budget.request("companion", 1.0).allowed
    clock.now += 5
    decision = budget.request("companion", 0.5)
    assert not decision.allowed
    assert decision.reason == "over_role_share"
    # The first 3 s expire at 1100; now is 1015.
    assert decision.wait_s == pytest.approx(85.0)
    assert budget.used_s("companion") == pytest.approx(4.0)


def test_a_refused_request_uses_nothing() -> None:
    clock = FakeClock()
    budget = make(clock)
    assert budget.request("room", 4.0).allowed
    assert not budget.request("room", 0.1).allowed
    assert budget.used_s() == pytest.approx(4.0)


def test_total_is_enforced_when_shares_leave_spare() -> None:
    clock = FakeClock()
    budget = AirtimeBudget(
        total_fraction=0.10, window_s=100.0, shares={"a": 0.08, "b": 0.02}, clock=clock
    )
    assert budget.request("a", 8.0).allowed
    assert budget.request("b", 2.0).allowed
    assert not budget.request("b", 0.01).allowed


def test_window_passing_returns_the_budget() -> None:
    clock = FakeClock()
    budget = make(clock)
    assert budget.request("room", 4.0).allowed
    clock.now += 100.0
    assert budget.used_s("room") == pytest.approx(0.0)
    assert budget.request("room", 4.0).allowed


def test_a_clock_going_backwards_never_frees_budget() -> None:
    clock = FakeClock()
    budget = make(clock)
    assert budget.request("room", 4.0).allowed
    clock.now += 99.0
    clock.now -= 500.0
    assert not budget.request("room", 0.5).allowed
    assert budget.used_s("room") == pytest.approx(4.0)


def test_a_packet_longer_than_the_whole_share_can_never_go() -> None:
    clock = FakeClock()
    budget = make(clock)
    decision = budget.request("room", 4.5)
    assert not decision.allowed
    assert decision.reason == "never_fits"
    assert decision.wait_s is None


def test_unknown_role_is_refused() -> None:
    budget = make(FakeClock())
    with pytest.raises(KeyError):
        budget.request("repeater", 0.1)
    with pytest.raises(KeyError):
        budget.used_s("repeater")


@pytest.mark.parametrize("airtime", [0.0, -1.0, math.nan, math.inf])
def test_bad_airtime_is_refused(airtime: float) -> None:
    budget = make(FakeClock())
    with pytest.raises(ValueError):
        budget.request("room", airtime)


@pytest.mark.parametrize(
    ("total", "window", "shares"),
    [
        (0.10, 100.0, {"a": 0.06, "b": 0.06}),
        (0.0, 100.0, {"a": 0.0}),
        (0.10, 100.0, {"a": -0.01}),
        (0.10, 100.0, {"a": math.nan}),
        (math.inf, 100.0, {"a": 0.05}),
        (1.5, 100.0, {"a": 0.05}),
        (0.10, 0.0, {"a": 0.05}),
        (0.10, math.nan, {"a": 0.05}),
        (0.10, 100.0, {}),
        (0.10, 100.0, {"": 0.05}),
    ],
)
def test_bad_settings_are_refused_at_start(
    total: float, window: float, shares: dict[str, float]
) -> None:
    with pytest.raises(ValueError):
        AirtimeBudget(total_fraction=total, window_s=window, shares=shares, clock=FakeClock())


def test_uses_the_monotonic_clock_by_default() -> None:
    budget = AirtimeBudget(total_fraction=0.10, window_s=3600.0, shares={"a": 0.10})
    assert budget.request("a", 0.5).allowed


# AC11: borrowing from the airtime no role is given.


def test_the_pool_is_the_total_less_every_share() -> None:
    assert make_with_pool(FakeClock()).pool_s() == pytest.approx(2.0)
    assert make(FakeClock()).pool_s() == pytest.approx(0.0)


def test_a_role_over_its_share_borrows_from_the_pool() -> None:
    clock = FakeClock()
    budget = make_with_pool(clock)
    assert budget.request("room", 4.0).allowed
    decision = budget.request("room", 1.5)
    assert decision.allowed
    assert decision.borrowed
    assert budget.used_s("room") == pytest.approx(5.5)
    assert budget.borrowed_s("room") == pytest.approx(1.5)
    assert budget.borrowed_s("companion") == pytest.approx(0.0)


def test_within_its_share_a_role_does_not_borrow() -> None:
    budget = make_with_pool(FakeClock())
    decision = budget.request("room", 1.0)
    assert decision.allowed
    assert not decision.borrowed
    assert budget.borrowed_s() == 0


def test_borrowing_never_takes_another_roles_share() -> None:
    clock = FakeClock()
    budget = make_with_pool(clock)
    assert budget.request("room", 4.0).allowed
    assert budget.request("room", 2.0).borrowed
    refused = budget.request("room", 0.1)
    assert not refused.allowed
    assert refused.reason == "over_role_share"
    # The companion still has all 4 s of its own.
    for _ in range(4):
        assert budget.request("companion", 1.0).allowed
    assert budget.used_s() == pytest.approx(10.0)
    assert not budget.request("companion", 0.1).allowed


def test_the_pool_is_shared_by_every_role() -> None:
    clock = FakeClock()
    budget = make_with_pool(clock)
    assert budget.request("room", 4.0).allowed
    assert budget.request("companion", 4.0).allowed
    assert budget.request("room", 1.5).borrowed
    assert budget.request("companion", 0.5).borrowed
    assert not budget.request("companion", 0.1).allowed
    assert budget.borrowed_s() == pytest.approx(2.0)


def test_a_refusal_waits_for_the_sooner_of_its_share_or_the_pool() -> None:
    clock = FakeClock()
    budget = make_with_pool(clock)
    assert budget.request("room", 4.0).allowed  # own, expires at 1100
    clock.now += 10
    assert budget.request("room", 2.0).borrowed  # pool, expires at 1110
    clock.now += 5
    decision = budget.request("room", 1.0)
    assert not decision.allowed
    # Its own share frees at 1100, before the pool at 1110; now is 1015.
    assert decision.wait_s == pytest.approx(85.0)


def test_borrowed_airtime_returns_when_the_window_passes() -> None:
    clock = FakeClock()
    budget = make_with_pool(clock)
    assert budget.request("room", 4.0).allowed
    assert budget.request("room", 2.0).borrowed
    clock.now += 100.0
    assert budget.borrowed_s() == pytest.approx(0.0)
    assert budget.request("room", 4.0).allowed
    assert budget.request("room", 2.0).borrowed


def test_a_packet_bigger_than_its_share_may_go_from_a_bigger_pool() -> None:
    budget = AirtimeBudget(
        total_fraction=0.10, window_s=100.0, shares={"a": 0.01}, clock=FakeClock()
    )
    decision = budget.request("a", 3.0)
    assert decision.allowed
    assert decision.borrowed


def test_a_packet_bigger_than_both_share_and_pool_never_fits() -> None:
    budget = make_with_pool(FakeClock())
    decision = budget.request("room", 4.5)
    assert decision.reason == "never_fits"


def test_with_no_pool_nothing_is_borrowed() -> None:
    clock = FakeClock()
    budget = make(clock)
    assert budget.request("room", 4.0).allowed
    decision = budget.request("room", 0.1)
    assert not decision.allowed
    assert decision.reason == "over_role_share"


def test_a_ceiling_caps_how_far_into_the_total_a_packet_may_go() -> None:
    budget = AirtimeBudget(
        total_fraction=0.10, window_s=100.0, shares={"a": 0.10}, clock=FakeClock()
    )
    assert budget.request("a", 6.0, ceiling=0.70).allowed
    refused = budget.request("a", 1.5, ceiling=0.70)
    assert not refused.allowed
    assert refused.reason == "over_total"
    assert refused.wait_s == pytest.approx(100.0)
    assert budget.request("a", 3.0, ceiling=0.90).allowed
    assert budget.request("a", 1.0).allowed
    assert not budget.request("a", 0.1).allowed


def test_a_packet_bigger_than_its_ceiling_never_fits() -> None:
    budget = AirtimeBudget(
        total_fraction=0.10, window_s=100.0, shares={"a": 0.10}, clock=FakeClock()
    )
    assert budget.request("a", 8.0, ceiling=0.70).reason == "never_fits"


@pytest.mark.parametrize("ceiling", [0.0, -0.1, 1.5, math.nan])
def test_a_bad_ceiling_is_refused(ceiling: float) -> None:
    budget = AirtimeBudget(
        total_fraction=0.10, window_s=100.0, shares={"a": 0.10}, clock=FakeClock()
    )
    with pytest.raises(ValueError):
        budget.request("a", 1.0, ceiling=ceiling)
