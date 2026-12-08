"""What the console shows and does: one snapshot of the service, and role control (AC8, AC9)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from banshee_v.settings import Settings


class Manager(Protocol):
    async def start(self, name: str) -> None: ...
    async def stop(self, name: str) -> None: ...
    async def restart(self, name: str) -> None: ...
    def health(self) -> dict[str, dict[str, Any]]: ...


ACTIONS = ("start", "stop", "restart")


class Console:
    """The service as the screen sees it: figures only, never a key, token or password (AC6)."""

    def __init__(
        self, manager: Manager, settings: Settings, *, airtime_used_s: Callable[[], float]
    ) -> None:
        self._manager = manager
        self._settings = settings
        self._airtime_used_s = airtime_used_s
        self.modem = "starting"  # Set by the service's health loop.

    def role_names(self) -> list[str]:
        return [role.name for role in self._settings.roles]

    def snapshot(self) -> dict[str, Any]:
        health = self._manager.health()
        settings = self._settings
        roles = []
        for role in settings.roles:
            figures = health.get(role.name, {})
            roles.append(
                {
                    "name": role.name,
                    "kind": role.kind,
                    "node_name": role.node_name,
                    "port": role.port,
                    "share": role.share,
                    "state": figures.get("state", "stopped"),
                    "packets_in": figures.get("packets_in", 0),
                    "packets_out": figures.get("packets_out", 0),
                    "airtime_s": round(figures.get("airtime_s", 0.0), 2),
                    "stale": bool(figures.get("stale", False)),
                }
            )
        return {
            "modem": self.modem,
            "frequency_hz": settings.frequency_hz,
            "tx_power_dbm": settings.tx_power_dbm,
            "airtime_used_s": round(self._airtime_used_s(), 2),
            "airtime_limit_s": round(settings.total_fraction * settings.window_s, 2),
            "roles": roles,
        }

    async def act(self, name: str, action: str) -> None:
        """Start, stop or restart one role; KeyError for an unknown role or action."""
        if action not in ACTIONS or name not in self.role_names():
            raise KeyError(name)
        await getattr(self._manager, action)(name)
