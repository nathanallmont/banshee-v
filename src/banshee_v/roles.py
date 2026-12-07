"""Roles managed like VMs: each runs as its own task on its own virtual radio."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal, Protocol

from banshee_v.switch import RadioSwitch, VirtualRadio

log = logging.getLogger(__name__)

State = Literal["stopped", "running", "crashed"]


class Role(Protocol):
    """A role runs until cancelled; returning or raising means it stopped by itself."""

    async def run(self, radio: VirtualRadio) -> None: ...


def check_unique_first_bytes(public_keys: Mapping[str, bytes]) -> None:
    """MeshCore routes by the first public-key byte, so no two local roles may share one."""
    seen: dict[int, str] = {}
    for name, key in public_keys.items():
        other = seen.setdefault(key[0], name)
        if other != name:
            raise ValueError(f"roles {other} and {name} share public-key first byte {key[0]:02x}")


class RoleManager:
    """List, start, stop and restart roles one at a time; a crash stays inside its role."""

    def __init__(
        self,
        switch: RadioSwitch,
        roles: Mapping[str, Role],
        *,
        stale_after_s: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._switch = switch
        self._roles = dict(roles)
        self._stale_after_s = stale_after_s
        self._clock = clock
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._radios: dict[str, VirtualRadio] = {}
        self._crashed: set[str] = set()

    async def start(self, name: str) -> None:
        role = self._roles[name]
        if name in self._tasks:
            return
        if name in self._radios:
            self._switch.detach(name)
        radio = self._switch.attach(name)
        self._radios[name] = radio
        radio.last_activity = self._clock()
        self._crashed.discard(name)
        task = asyncio.create_task(self._run(name, role, radio), name=f"role:{name}")
        self._tasks[name] = task
        log.info("role %s started", name)

    async def stop(self, name: str) -> None:
        self._roles[name]
        task = self._tasks.pop(name, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            log.info("role %s stopped", name)
        if name in self._radios:
            self._switch.detach(name)
            del self._radios[name]

    async def restart(self, name: str) -> None:
        await self.stop(name)
        await self.start(name)

    async def start_all(self) -> None:
        for name in self._roles:
            await self.start(name)

    async def stop_all(self) -> None:
        for name in list(self._roles):
            await self.stop(name)

    def health(self) -> dict[str, dict[str, Any]]:
        """State, packets in and out, airtime used and stale flag for every role."""
        now = self._clock()
        report: dict[str, dict[str, Any]] = {}
        for name in self._roles:
            radio = self._radios.get(name)
            state = self._state(name)
            idle_s = now - radio.last_activity if radio else None
            report[name] = {
                "state": state,
                "packets_in": radio.packets_in if radio else 0,
                "packets_out": radio.packets_out if radio else 0,
                "idle_s": idle_s,
                "airtime_s": self._switch.budget.used_s(name),
                "stale": state == "running" and idle_s is not None and idle_s > self._stale_after_s,
            }
        return report

    def _state(self, name: str) -> State:
        if name in self._crashed:
            return "crashed"
        return "running" if name in self._tasks else "stopped"

    async def _run(self, name: str, role: Role, radio: VirtualRadio) -> None:
        try:
            await role.run(radio)
            log.warning("role %s ended by itself", name)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("role %s crashed", name)
        self._switch.detach(name)  # Its radio stays for health; it hears nothing more.
        self._crashed.add(name)
        self._tasks.pop(name, None)


class CompanionRole:
    """openHop's companion, served to MeshCore clients by its frame server."""

    def __init__(
        self,
        *,
        seed: bytes,
        node_name: str,
        bind: str,
        port: int,
        state_file: Path,
        radio_config: Mapping[str, int],
    ) -> None:
        self._seed = seed
        # What the companion reports to apps; the shared radio itself cannot be retuned through it.
        self.radio_config = dict(radio_config)
        self._node_name = node_name
        self._bind = bind
        self._port = port
        self._state_file = state_file
        self.listening: tuple[str, int] | None = None

    def public_key(self) -> bytes:
        from openhop_core.protocol.identity import LocalIdentity

        key: bytes = LocalIdentity(self._seed).get_public_key()
        return key

    async def run(self, radio: VirtualRadio) -> None:
        from openhop_core.protocol.identity import LocalIdentity

        from banshee_v.companion_state import PersistentCompanion, PersistentFrameServer

        identity = LocalIdentity(self._seed)
        companion = PersistentCompanion(
            radio,
            identity,
            node_name=self._node_name,
            state_file=self._state_file,
            radio_config=self.radio_config,
        )
        server = PersistentFrameServer(
            companion, identity.get_public_key()[:1].hex(), port=self._port, bind_address=self._bind
        )
        await companion.start()
        saving = asyncio.create_task(companion.keep_saved())
        try:
            await server.start()
            self.listening = (self._bind, self._port)
            await asyncio.Event().wait()
        finally:
            self.listening = None
            await server.stop()
            saving.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await saving
            await companion.stop()
