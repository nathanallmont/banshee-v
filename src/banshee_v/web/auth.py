"""Who may use the admin screen: setup code, password, sessions, lockout, home network."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from banshee_v.files import write_atomic

log = logging.getLogger(__name__)

MIN_PASSWORD = 12
MAX_PASSWORD = 1024
IDLE_SECONDS = 12 * 3600
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
# scrypt at about 16 MiB and a few tens of milliseconds on a Pi: slow to guess, cheap to sign in.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
HOME_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7", "fe80::/10")
)

Clock = Callable[[], float]


class AuthError(Exception):
    """A refused setup or sign-in; the message is safe to show."""


class WrongCodeError(AuthError):
    """The setup code did not match: counts towards the lockout."""


def _hash(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)


def _strong_enough(password: str) -> bool:
    return (
        MIN_PASSWORD <= len(password) <= MAX_PASSWORD
        and password.isprintable()
        and bool(password.strip())
    )


class AdminStore:
    """The admin password hash in one owner-only file; until it exists, a one-time setup code."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._code: str | None = None
        self._stored: tuple[int, int, int, bytes, bytes] | None = None
        self.damaged = False
        if path.exists():
            try:
                self._stored = self._parse(path.read_text("utf-8"))
            except (OSError, ValueError) as error:
                # Fail closed: no fresh setup code over a file someone may have tampered with.
                self.damaged = True
                log.error("admin file %s is damaged (%s); fix or remove it by hand", path, error)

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

    def setup_code(self) -> str | None:
        """The one-time code for first run, made once per start; None once a password is set."""
        if self.is_set_up():
            return None
        if self._code is None:
            self._code = secrets.token_urlsafe(12)
        return self._code

    def complete_setup(self, code: str, password: str) -> None:
        expected = self.setup_code()
        if expected is None or not hmac.compare_digest(code.encode(), expected.encode()):
            raise WrongCodeError("That setup code is not right.")
        self._save(password)
        self._code = None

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


class Lockout:
    """Five wrong answers in a row lock sign-in for everyone for fifteen minutes."""

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._failures = 0
        self._until = 0.0

    def locked_for(self) -> int:
        """Seconds left on the lock, or 0."""
        return max(0, int(self._until - self._clock() + 0.999))

    def failed(self) -> None:
        self._failures += 1
        if self._failures >= MAX_FAILURES:
            self._failures = 0
            self._until = self._clock() + LOCK_SECONDS
            log.warning(
                "admin sign-in locked for %d minutes after %d failures",
                LOCK_SECONDS // 60,
                MAX_FAILURES,
            )

    def succeeded(self) -> None:
        self._failures = 0


class Sessions:
    """Signed-in browsers, in memory only: a restart signs everyone out."""

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._live: dict[str, tuple[str, float]] = {}

    def create(self) -> tuple[str, str]:
        """A new session token and its CSRF token."""
        self._expire()
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self._live[token] = (csrf, self._clock())
        return token, csrf

    def get(self, token: str) -> str | None:
        """The session's CSRF token, renewing its idle timer; None if unknown or expired."""
        entry = self._live.get(token)
        if entry is None:
            return None
        csrf, seen = entry
        now = self._clock()
        if now - seen > IDLE_SECONDS:
            del self._live[token]
            return None
        self._live[token] = (csrf, now)
        return csrf

    def end(self, token: str) -> None:
        self._live.pop(token, None)

    def end_all(self) -> int:
        """AC15: sign out everywhere; returns how many sessions ended."""
        count = len(self._live)
        self._live.clear()
        return count

    def _expire(self) -> None:
        now = self._clock()
        for token in [t for t, (_, seen) in self._live.items() if now - seen > IDLE_SECONDS]:
            del self._live[token]


def home_network(address: str | None) -> bool:
    """True for loopback, RFC 1918, IPv6 unique-local and IPv6 link-local addresses only."""
    if not address:
        return False
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or any(ip in network for network in HOME_NETWORKS)
