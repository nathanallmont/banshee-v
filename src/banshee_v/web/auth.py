"""Who may use the admin screen: first-run password, sessions, lockout, home network."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path

from banshee_v.files import write_atomic

log = logging.getLogger(__name__)

MIN_PASSWORD = 12
MAX_PASSWORD = 1024
IDLE_SECONDS = 12 * 3600
MAX_SESSION_SECONDS = 7 * 24 * 3600  # Console security AC4: even a session in use ends.
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
# scrypt at about 16 MiB and a few tens of milliseconds on a Pi: slow to guess, cheap to sign in.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1

Clock = Callable[[], float]
# Console security AC7: the setup code, in letters and digits nobody misreads.
CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
SETUP_CODE_FILE = "setup-code.txt"


def new_setup_code() -> str:
    """Eight random characters as two groups of four: about 40 bits."""
    pick = "".join(secrets.choice(CODE_LETTERS) for _ in range(8))
    return f"{pick[:4]}-{pick[4:]}"


def _plain(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


class AuthError(Exception):
    """A refused setup or sign-in; the message is safe to show."""


class WrongCodeError(AuthError):
    """A wrong password: counts towards the lockout."""


def _hash(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)


def _strong_enough(password: str) -> bool:
    return (
        MIN_PASSWORD <= len(password) <= MAX_PASSWORD
        and password.isprintable()
        and bool(password.strip())
    )


class AdminStore:
    """The admin password hash in one owner-only file; the first visitor sets it."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._stored: tuple[int, int, int, bytes, bytes] | None = None
        self.damaged = False
        self.setup_code: str | None = None
        self._code_file = path.with_name(SETUP_CODE_FILE)
        if path.exists():
            try:
                self._stored = self._parse(path.read_text("utf-8"))
            except (OSError, ValueError) as error:
                # Fail closed: never offer first run over a file someone may have tampered with.
                self.damaged = True
                log.error("admin file %s is damaged (%s); fix or remove it by hand", path, error)
        if self.is_set_up():
            self._code_file.unlink(missing_ok=True)
        else:
            # AC7: made afresh at each start until used; owner-only beside the admin file.
            self.setup_code = new_setup_code()
            write_atomic(self._code_file, self.setup_code + "\n")

    @staticmethod
    def _parse(text: str) -> tuple[int, int, int, bytes, bytes]:
        data = json.loads(text)
        if not isinstance(data, dict) or not isinstance(data.get("password"), str):
            raise ValueError("no password hash")
        parts = data["password"].split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            raise ValueError("not an scrypt hash")
        n, r, p = (int(x) for x in parts[1:4])
        return n, r, p, bytes.fromhex(parts[4]), bytes.fromhex(parts[5])

    def is_set_up(self) -> bool:
        return self._stored is not None or self.damaged

    def complete_setup(self, password: str, code: str | None = None) -> None:
        """First run: the first password set wins; afterwards only change_password changes it.

        From the screen, code is what was typed: it must be the setup code (AC7); a wrong one
        is a WrongCodeError. None is for code on the host itself (tests, tools).
        """
        with self._lock:
            if self.is_set_up():
                raise AuthError("The admin password is already set.")
            if code is not None and not (
                self.setup_code is not None
                and hmac.compare_digest(_plain(code).encode(), _plain(self.setup_code).encode())
            ):
                raise WrongCodeError(
                    "That setup code is not right; it is in the log: journalctl -u banshee-v"
                )
            self._save(password)
            self.setup_code = None
            self._code_file.unlink(missing_ok=True)

    def change_password(self, current: str, new: str) -> None:
        """AC15: needs the current password; WrongCodeError if it is not right."""
        if not self.check_password(current):
            raise WrongCodeError("The current password is not right.")
        self._save(new)

    def _save(self, password: str) -> None:
        if not _strong_enough(password):
            raise AuthError(
                f"The password needs {MIN_PASSWORD} to {MAX_PASSWORD} printable characters."
            )
        salt = secrets.token_bytes(16)
        digest = _hash(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
        encoded = f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"
        write_atomic(self._path, json.dumps({"password": encoded}))
        self._stored = (SCRYPT_N, SCRYPT_R, SCRYPT_P, salt, digest)

    def check_password(self, password: str) -> bool:
        if self._stored is None or not 0 < len(password) <= MAX_PASSWORD:
            return False
        n, r, p, salt, digest = self._stored
        try:
            return hmac.compare_digest(_hash(password, salt, n, r, p), digest)
        except ValueError:  # Parameters in the file that scrypt refuses.
            return False


MAX_TRACKED = 1024  # Addresses counted at once; the oldest are forgotten first.


def _who(address: str | None) -> str | None:
    """The key a lock is kept under: the address, an IPv6 one's /64, None for the Pi itself."""
    try:
        ip = ipaddress.ip_address((address or "").split("%", 1)[0])
    except ValueError:
        return address or ""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


class Lockout:
    """Five wrong answers in a row from one address lock it out for fifteen minutes.

    Console security AC5: other addresses are not affected, and the Pi itself (loopback) is
    never locked, so the owner can always get in there. IPv6 addresses count by their /64.
    """

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._count: dict[str, tuple[int, float]] = {}  # failures, locked until

    def locked_for(self, address: str | None) -> int:
        """Seconds left on this address's lock, or 0."""
        who = _who(address)
        if who is None or who not in self._count:
            return 0
        return max(0, int(self._count[who][1] - self._clock() + 0.999))

    def failed(self, address: str | None) -> None:
        who = _who(address)
        if who is None:
            return
        failures, until = self._count.pop(who, (0, 0.0))
        failures += 1
        if failures >= MAX_FAILURES:
            failures, until = 0, self._clock() + LOCK_SECONDS
            log.warning(
                "admin sign-in locked for %s for %d minutes after %d failures",
                who,
                LOCK_SECONDS // 60,
                MAX_FAILURES,
            )
        self._count[who] = (failures, until)  # Newest last.
        while len(self._count) > MAX_TRACKED:
            del self._count[next(iter(self._count))]

    def succeeded(self, address: str | None) -> None:
        who = _who(address)
        if who is not None:
            self._count.pop(who, None)


class Sessions:
    """Signed-in browsers, in memory only: a restart signs everyone out."""

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._live: dict[str, tuple[str, float, float]] = {}  # csrf, last seen, created

    def create(self) -> tuple[str, str]:
        """A new session token and its CSRF token."""
        self._expire()
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = self._clock()
        self._live[token] = (csrf, now, now)
        return token, csrf

    def get(self, token: str) -> str | None:
        """The session's CSRF token, renewing its idle timer; None if unknown or expired."""
        entry = self._live.get(token)
        if entry is None:
            return None
        csrf, seen, created = entry
        now = self._clock()
        if now - seen > IDLE_SECONDS or now - created >= MAX_SESSION_SECONDS:
            del self._live[token]
            return None
        self._live[token] = (csrf, now, created)
        return csrf

    def live(self, token: str) -> bool:
        """Whether the session still stands, its idle timer left alone."""
        entry = self._live.get(token)
        return entry is not None and self._clock() - entry[2] < MAX_SESSION_SECONDS

    def end(self, token: str) -> None:
        self._live.pop(token, None)

    def end_all(self) -> int:
        """AC15: sign out everywhere; returns how many sessions ended."""
        count = len(self._live)
        self._live.clear()
        return count

    def end_others(self, token: str) -> int:
        """Console security AC4: every session but this one ends; returns how many."""
        others = [t for t in self._live if t != token]
        for other in others:
            del self._live[other]
        return len(others)

    def _expire(self) -> None:
        now = self._clock()
        for token in [
            t
            for t, (_, seen, created) in self._live.items()
            if now - seen > IDLE_SECONDS or now - created >= MAX_SESSION_SECONDS
        ]:
            del self._live[token]
