"""Admin screen sign-in: setup code (AC1), sessions and lockout (AC2), home network only (AC3)."""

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
    code = store.setup_code()
    assert code is not None
    store.complete_setup(code, GOOD)


# AC1: first run.


def test_first_run_gives_a_setup_code(tmp_path: Path) -> None:
    store = AdminStore(admin_file(tmp_path))
    assert not store.is_set_up()
    code = store.setup_code()
    assert code is not None and len(code) >= 10
    assert store.setup_code() == code  # Same code until it is used.


def test_setup_needs_the_right_code(tmp_path: Path) -> None:
    store = AdminStore(admin_file(tmp_path))
    store.setup_code()
    with pytest.raises(AuthError, match="setup code"):
        store.complete_setup("wrong-code-000", GOOD)
    assert not store.is_set_up()


@pytest.mark.parametrize("password", ["", "short", "eleven char", " " * 12, "\x00" * 12])
def test_setup_refuses_a_weak_password(tmp_path: Path, password: str) -> None:
    store = AdminStore(admin_file(tmp_path))
    code = store.setup_code()
    assert code is not None
    with pytest.raises(AuthError, match="password"):
        store.complete_setup(code, password)
    assert not store.is_set_up()


def test_setup_refuses_an_over_long_password(tmp_path: Path) -> None:
    store = AdminStore(admin_file(tmp_path))
    code = store.setup_code()
    assert code is not None
    with pytest.raises(AuthError, match="password"):
        store.complete_setup(code, "x" * 1025)


def test_the_code_stops_working_after_setup_also_after_restart(tmp_path: Path) -> None:
    store = AdminStore(admin_file(tmp_path))
    code = store.setup_code()
    assert code is not None
    store.complete_setup(code, GOOD)
    assert store.is_set_up()
    assert store.setup_code() is None
    with pytest.raises(AuthError):
        store.complete_setup(code, "another long password")
    restarted = AdminStore(admin_file(tmp_path))
    assert restarted.is_set_up()
    assert restarted.setup_code() is None
    with pytest.raises(AuthError):
        restarted.complete_setup(code, "another long password")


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
    assert store.is_set_up()  # Never offer a fresh setup code over a damaged file.
    assert store.setup_code() is None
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


def test_five_failures_lock_for_15_minutes() -> None:
    clock = Clock()
    lock = Lockout(clock)
    for _ in range(MAX_FAILURES - 1):
        lock.failed()
    assert lock.locked_for() == 0
    lock.failed()
    assert lock.locked_for() == LOCK_SECONDS
    clock.now += LOCK_SECONDS - 1
    assert lock.locked_for() == 1
    clock.now += 1
    assert lock.locked_for() == 0
    lock.failed()  # The count starts again after a lock.
    assert lock.locked_for() == 0


def test_success_clears_the_count() -> None:
    lock = Lockout(Clock())
    for _ in range(MAX_FAILURES - 1):
        lock.failed()
    lock.succeeded()
    lock.failed()
    assert lock.locked_for() == 0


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
