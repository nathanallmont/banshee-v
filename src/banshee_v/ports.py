"""Free local TCP ports for new roles: suggested on the admin screen, checked before saving."""

from __future__ import annotations

import socket

from banshee_v.settings import Settings

FIRST, LAST = 5000, 5099
SUGGESTED = 4


def _bindable(port: int) -> bool:
    """True if nothing on this computer listens on the port (tried, never kept open)."""
    with socket.socket() as sock:
        try:
            sock.bind(("0.0.0.0", port))  # noqa: S104 - tried and closed, never listens.
        except OSError:
            return False
    return True


def suggest(settings: Settings, *, first: int = FIRST, last: int = LAST) -> list[int]:
    """Up to SUGGESTED ports, lowest first, used by no role and free on this computer now."""
    taken = {role.port for role in settings.roles}
    found: list[int] = []
    for port in range(first, last + 1):
        if port not in taken and _bindable(port):
            found.append(port)
            if len(found) == SUGGESTED:
                break
    return found


def check(settings: Settings, port: int) -> None:
    """Refuse a port another role has, or one something on this computer is using."""
    owner = next((r.name for r in settings.roles if r.port == port), None)
    if owner is not None:
        raise ValueError(f"port {port} is in use by role {owner}")
    if not _bindable(port):
        free = ", ".join(str(p) for p in suggest(settings)) or "none between 5000 and 5099"
        raise ValueError(f"port {port} is in use on this computer; free now: {free}")
