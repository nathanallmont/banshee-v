"""Admin screen sign-in: first run (AC1), sessions and lockout (AC2), home network only (AC3)."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from banshee_v.network import home_network
from banshee_v.web.auth import (
    IDLE_SECONDS,
    LOCK_SECONDS,
    MAX_FAILURES,
    MAX_SESSION_SECONDS,
    AdminStore,
    AuthError,
    Lockout,
    Sessions,
)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


GOOD = "correct horse battery"


def admin_file(tmp_path: Path) -> Path:
    return tmp_path / "admin.json"


def set_up(store: AdminStore) -> None:
    store.complete_setup(GOOD)


# AC1: first run.


def test_first_run_is_open_until_a_password_is_set(tmp_path: Path) -> None:
    store = AdminStore(admin_file(tmp_path))
    assert not store.is_set_up()


@pytest.mark.parametrize("password", ["", "short", "eleven char", " " * 12, "\x00" * 12])
def test_setup_refuses_a_weak_password(tmp_path: Path, password: str) -> None:
    store = AdminStore(admin_file(tmp_path))
    with pytest.raises(AuthError, match="password"):
        store.complete_setup(password)
    assert not store.is_set_up()


def test_setup_refuses_an_over_long_password(tmp_path: Path) -> None:
    store = AdminStore(admin_file(tmp_path))
    with pytest.raises(AuthError, match="password"):
        store.complete_setup("x" * 1025)


def test_first_run_closes_once_set_also_after_restart(tmp_path: Path) -> None:
    store = AdminStore(admin_file(tmp_path))
    store.complete_setup(GOOD)
    assert store.is_set_up()
    with pytest.raises(AuthError, match="already set"):
        store.complete_setup("another long password")
    restarted = AdminStore(admin_file(tmp_path))
    assert restarted.is_set_up()
    with pytest.raises(AuthError, match="already set"):
        restarted.complete_setup("another long password")
    assert restarted.check_password(GOOD)


def test_the_file_holds_only_a_hash_and_is_private(tmp_path: Path) -> None:
    store = AdminStore(admin_file(tmp_path))
    set_up(store)
    text = admin_file(tmp_path).read_text("utf-8")
    assert GOOD not in text
    assert json.loads(text)["password"].startswith("scrypt$")
    if sys.platform != "win32":
        assert stat.S_IMODE(admin_file(tmp_path).stat().st_mode) == 0o600


def test_password_check(tmp_path: Path) -> None:
    store = AdminStore(admin_file(tmp_path))
    assert not store.check_password(GOOD)  # Nothing set up yet: fail closed.
    set_up(store)
    assert store.check_password(GOOD)
    assert not store.check_password(GOOD + "x")
    assert not store.check_password("")
    assert AdminStore(admin_file(tmp_path)).check_password(GOOD)


@pytest.mark.parametrize(
    "content",
    ["", "{", "[]", '{"password": 5}', '{"password": "plain"}', '{"password": "scrypt$x"}'],
)
def test_a_damaged_file_fails_closed(tmp_path: Path, content: str) -> None:
    admin_file(tmp_path).write_text(content, "utf-8")
    store = AdminStore(admin_file(tmp_path))
    assert store.is_set_up()  # Never offer first run over a damaged file.
    assert not store.check_password(GOOD)
    assert store.damaged


# AC2: sessions and lockout.


def test_a_session_lasts_while_used_and_ends_after_12_hours_idle() -> None:
    clock = Clock()
    sessions = Sessions(clock)
    token, csrf = sessions.create()
    assert sessions.get(token) == csrf
    clock.now += IDLE_SECONDS - 1
    assert sessions.get(token) == csrf  # Use resets the idle timer.
    clock.now += IDLE_SECONDS - 1
    assert sessions.get(token) == csrf
    clock.now += IDLE_SECONDS + 1
    assert sessions.get(token) is None
    assert sessions.get(token) is None


@pytest.mark.parametrize("token", ["", "nope", "x" * 5000])
def test_unknown_tokens_get_nothing(token: str) -> None:
    sessions = Sessions(Clock())
    sessions.create()
    assert sessions.get(token) is None


def test_sign_out_ends_the_session() -> None:
    sessions = Sessions(Clock())
    token, _ = sessions.create()
    sessions.end(token)
    assert sessions.get(token) is None
    sessions.end(token)  # Twice is harmless.


def test_tokens_are_unique_and_long() -> None:
    sessions = Sessions(Clock())
    made = [sessions.create() for _ in range(50)]
    tokens = {t for t, _ in made} | {c for _, c in made}
    assert len(tokens) == 100
    assert all(len(t) >= 40 for t in tokens)


PHONE = "192.168.1.9"


def test_five_failures_lock_for_15_minutes() -> None:
    clock = Clock()
    lock = Lockout(clock)
    for _ in range(MAX_FAILURES - 1):
        lock.failed(PHONE)
    assert lock.locked_for(PHONE) == 0
    lock.failed(PHONE)
    assert lock.locked_for(PHONE) == LOCK_SECONDS
    clock.now += LOCK_SECONDS - 1
    assert lock.locked_for(PHONE) == 1
    clock.now += 1
    assert lock.locked_for(PHONE) == 0
    lock.failed(PHONE)  # The count starts again after a lock.
    assert lock.locked_for(PHONE) == 0


def test_success_clears_the_count() -> None:
    lock = Lockout(Clock())
    for _ in range(MAX_FAILURES - 1):
        lock.failed(PHONE)
    lock.succeeded(PHONE)
    lock.failed(PHONE)
    assert lock.locked_for(PHONE) == 0


def test_a_lock_holds_only_the_address_that_earned_it() -> None:
    """Console security AC5: one device guessing never locks the owner out."""
    lock = Lockout(Clock())
    for _ in range(MAX_FAILURES):
        lock.failed(PHONE)
    assert lock.locked_for(PHONE) == LOCK_SECONDS
    assert lock.locked_for("192.168.1.10") == 0


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_the_pi_itself_is_never_locked_out(address: str) -> None:
    lock = Lockout(Clock())
    for _ in range(MAX_FAILURES * 3):
        lock.failed(address)
    assert lock.locked_for(address) == 0


def test_ipv6_addresses_in_one_network_share_a_lock() -> None:
    """Changing the last half of an IPv6 address does not start a fresh count."""
    lock = Lockout(Clock())
    for n in range(MAX_FAILURES):
        lock.failed(f"fd00:1:2:3::{n + 1:x}")
    assert lock.locked_for("fd00:1:2:3::99") == LOCK_SECONDS
    assert lock.locked_for("fd00:1:2:4::1") == 0


def test_password_change_ends_every_other_session() -> None:
    """Console security AC4: the browser that changed it stays signed in."""
    sessions = Sessions(Clock())
    mine, csrf = sessions.create()
    other, _ = sessions.create()
    assert sessions.end_others(mine) == 1
    assert sessions.get(mine) == csrf
    assert sessions.get(other) is None


def test_a_session_ends_after_7_days_even_in_use() -> None:
    clock = Clock()
    sessions = Sessions(clock)
    token, _ = sessions.create()
    for _ in range(14):
        clock.now += IDLE_SECONDS - 1
        sessions.get(token)
    clock.now += 7 * 24 * 3600 - 14 * (IDLE_SECONDS - 1)
    assert sessions.get(token) is None
    assert MAX_SESSION_SECONDS == 7 * 24 * 3600


# AC3: home network only.


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "::1",
        "10.0.0.5",
        "172.16.0.1",
        "172.31.255.254",
        "192.168.1.20",
        "fd12:3456::1",
        "fe80::1",
        "fe80::1%eth0",
        "::ffff:192.168.1.20",
    ],
)
def test_home_addresses_are_allowed(address: str) -> None:
    assert home_network(address)


@pytest.mark.parametrize(
    "address",
    [
        "8.8.8.8",
        "172.32.0.1",
        "100.64.0.1",
        "169.254.1.1",
        "192.0.2.1",
        "2001:db8::1",
        "2a00:1450::1",
        "::ffff:8.8.8.8",
        "",
        "not an address",
        None,
    ],
)
def test_other_addresses_are_refused(address: str | None) -> None:
    assert not home_network(address)


def test_setup_codes_are_random_and_easy_to_type(tmp_path: Path) -> None:
    codes = {AdminStore(tmp_path / f"a{n}" / "admin.json").setup_code for n in range(20)}
    assert len(codes) == 20
    for code in codes:
        assert code is not None and len(code) == 9 and code[4] == "-"
        assert not set(code) & set("01OIL")  # Nothing to misread.


def test_a_set_up_console_has_no_setup_code(tmp_path: Path) -> None:
    store = AdminStore(tmp_path / "admin.json")
    store.complete_setup(GOOD)
    assert AdminStore(tmp_path / "admin.json").setup_code is None
    assert not (tmp_path / "setup-code.txt").exists()
