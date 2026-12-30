"""Roles managed like VMs: each runs as its own task on its own virtual radio."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal, Protocol

from banshee_v.advert import refusal, wait_text
from banshee_v.classes import Class
from banshee_v.connections import App, Connections
from banshee_v.known_paths import KnownPaths
from banshee_v.link_sends import Link
from banshee_v.packed_chat import PackedPeers
from banshee_v.roles_off import RolesOff
from banshee_v.switch import RadioSwitch, TxResult, VirtualRadio

log = logging.getLogger(__name__)

State = Literal["stopped", "running", "crashed"]
# AC13: at most one advert per role a minute from the screen.
ADVERT_GAP_S = 60.0
# Item 30 AC8: and one flood an hour, as every repeater passes it on.
FLOOD_GAP_S = 3600.0


class AdvertRefusedError(Exception):
    """An advert the screen asked for did not go; the message says why."""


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
        off: RolesOff | None = None,
    ) -> None:
        """off: the roles their owner switched off, which start_all leaves off."""
        self._switch = switch
        self._roles = dict(roles)
        self._stale_after_s = stale_after_s
        self._clock = clock
        self._off = off or RolesOff()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._radios: dict[str, VirtualRadio] = {}
        self._crashed: set[str] = set()
        # One start or stop of a role at a time: a stop takes a moment, and may be asked twice.
        self._changing: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._advert_at: dict[str, float] = {}
        self._flood_at: dict[str, float] = {}
        self.advert_sent: dict[str, float] = {}  # Wall-clock time of each role's last advert.

    def role(self, name: str) -> Role | None:
        return self._roles.get(name)

    def running(self, name: str) -> bool:
        return name in self._tasks

    def chat_nodes(self) -> dict[bytes, Any]:
        """Item 22: the running companions and apps, by public key."""
        nodes = (getattr(self._roles[name], "_companion", None) for name in self._tasks)
        return {bytes(node.get_public_key()): node for node in nodes if node is not None}

    def site_router(self) -> Any:
        """Item 34: the repeater that passes packets to and from the linked site; None without."""
        running = (role for name, role in self._roles.items() if name in self._tasks)
        return next((role for role in running if getattr(role, "routing", False)), None)

    def adverts(self, name: str) -> bool:
        return bool(getattr(self._roles[name], "adverts", False))

    async def send_check(self, packet: bytes) -> TxResult | None:
        """Item 30 AC5: send a check as a running repeater, else a companion, else any role."""

        def rank(name: str) -> int:
            role = self._roles[name]
            if getattr(role, "relays_skipped", lambda: None)() is not None:
                return 0
            return int(getattr(role, "check_rank", 2))

        name = min(self._tasks, key=rank, default=None)
        return None if name is None else await self.send_as(name, packet)

    async def send_as(self, name: str, packet: bytes, klass: Class | None = None) -> TxResult:
        """Send a ready packet as one role, in its share, at a class or the packet's own."""
        if name not in self._tasks:
            return TxResult("not_attached")
        radio = self._radios[name]
        result = await self._switch.transmit(name, packet, klass=klass)
        if result.sent:  # One held is counted by the switch when it goes.
            radio.counted_sent()
        return result

    async def advert(
        self,
        name: str,
        flood: bool,
        wall: Callable[[], float] = time.time,
        *,
        renamed: bool = False,
    ) -> None:
        """Send one advert for a running role, through the budget; AdvertRefusedError if not."""
        role = self._roles[name]
        if not self.adverts(name):
            raise AdvertRefusedError(f"{name} does not send adverts")
        if name not in self._tasks:
            raise AdvertRefusedError(f"{name} is not running")
        now = self._clock()
        since = now - self._advert_at.get(name, -ADVERT_GAP_S)
        if since < ADVERT_GAP_S:
            raise AdvertRefusedError(
                f"one advert a minute; try again in {int(ADVERT_GAP_S - since) + 1} s"
            )
        since = now - self._flood_at.get(name, -FLOOD_GAP_S)
        if flood and not renamed and since < FLOOD_GAP_S:
            wait = wait_text(FLOOD_GAP_S - since)
            raise AdvertRefusedError(f"one mesh advert an hour; try again in {wait}")
        # Held before the send, so a second press meanwhile is refused; given back if it fails.
        times = [self._advert_at, self._flood_at] if flood else [self._advert_at]
        before = [kept.get(name) for kept in times]
        for kept in times:
            kept[name] = now
        result: TxResult | None = None
        try:
            result = await role.advert(flood)  # type: ignore[attr-defined]
        finally:
            if result is None or not result.accepted:
                for kept, at in zip(times, before, strict=True):
                    if at is None:
                        kept.pop(name, None)
                    else:
                        kept[name] = at
        if result is None or not result.accepted:
            raise AdvertRefusedError(f"advert not sent: {refusal(result)}")
        self.advert_sent[name] = wall()
        if result.sent:
            log.info("role %s sent a %s advert", name, "flood" if flood else "zero-hop")
        else:  # Item 25 AC4: held for a quiet channel; it goes once the channel clears.
            log.info(
                "role %s's %s advert waits for a quiet channel",
                name,
                "flood" if flood else "zero-hop",
            )

    async def start(self, name: str) -> None:
        async with self._changing[name]:
            self._start(name)

    def _start(self, name: str) -> None:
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
        async with self._changing[name]:
            await self._stop(name)

    async def _stop(self, name: str) -> None:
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
        async with self._changing[name]:
            await self._stop(name)
            self._start(name)

    async def replace(self, name: str, role: Role, *, start: bool = False) -> None:
        """Swap in a role built from changed settings; it runs again if it was running."""
        async with self._changing[name]:
            running = name in self._tasks
            if name in self._roles:
                await self._stop(name)
            self._roles[name] = role
            if running or start:
                self._start(name)
        if start:
            await self._off.note(name, off=False)

    async def remove(self, name: str) -> None:
        """Stop a role and forget it; its key and state files stay where they are."""
        async with self._changing[name]:
            await self._stop(name)
            del self._roles[name]
        self._crashed.discard(name)
        self._advert_at.pop(name, None)
        self._flood_at.pop(name, None)
        self.advert_sent.pop(name, None)
        await self._off.note(name, off=False)

    async def start_all(self) -> None:
        """Every role but those their owner switched off, also while this runs."""
        await self._off.only(self._roles)
        for name in list(self._roles):
            if name in self._off:
                log.info("role %s stays off", name)
            else:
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
        allow: tuple[str, ...] = (),
        path_hash_mode: int | None = None,
        paths: KnownPaths | None = None,
        packed: PackedPeers | None = None,
        link: Link | None = None,
    ) -> None:
        self._seed = seed
        self._paths, self._packed, self._link = paths, packed, link
        self._path_hash_mode = path_hash_mode
        # What the companion reports to apps; the shared radio itself cannot be retuned through it.
        self.radio_config = dict(radio_config)
        self._node_name = node_name
        self._bind = bind
        self._port = port
        self._state_file = state_file
        self._allow = allow
        self.connections = Connections()  # Item 14: kept while the role is stopped and started.
        self._server: Any = None
        self.listening: tuple[str, int] | None = None
        self._companion: Any = None
        self._radio: VirtualRadio | None = None
        self._saved_name: str | None = None

    adverts = True
    check_rank = 1

    def client(self) -> str | None:
        """The app connected now, by its own name, and its address if it is on another machine."""
        app: App | None = getattr(self._server, "current", None)
        return None if app is None else app.label()

    def allow_address(self, address: str) -> None:
        """Item 14 AC3: let one more address in now, and after a restart."""
        if address not in self._allow:
            self._allow = (*self._allow, address)
        if self._server is not None:
            self._server.allow(address)
        self.connections.forget(address)

    def state(self) -> dict[str, Any] | None:
        """The running companion's contacts, channels and settings, as its state file holds them."""
        return None if self._companion is None else dict(self._companion.snapshot())

    def shown_name(self) -> str:
        """The node's name now: the MeshCore app may have changed it since the settings file."""
        if self._companion is not None:
            self._saved_name = str(self._companion.prefs.node_name)
        elif self._saved_name is None:
            from banshee_v.companion_state import read_state

            try:
                state = read_state(self._state_file) or {"prefs": {}}
            except ValueError:  # Damaged: its start says so.
                state = {"prefs": {}}
            self._saved_name = str(state["prefs"].get("node_name", self._node_name))
        return self._saved_name

    def contact_name(self, key: str) -> str | None:
        """Item 30 AC14: the running companion's contact of this key, by name."""
        if self._companion is None:
            return None
        contact = self._companion.contacts.get_by_key(bytes.fromhex(key))
        return (contact.name or None) if contact is not None else None

    def nodes_known(self) -> dict[str, str]:
        """The running companion and its contacts: names by key, in hex."""
        if self._companion is None:
            return {}
        known = {c.public_key_bytes.hex(): c.name for c in self._companion.contacts.get_all()}
        return known | {self.public_key().hex(): self._companion.prefs.node_name}

    def location(self) -> tuple[float, float] | None:
        """The running companion's advertised location, or None (not shared, or stopped)."""
        prefs = getattr(self._companion, "prefs", None)
        if prefs is None or not prefs.advert_loc_policy:
            return None
        return (prefs.latitude, prefs.longitude)

    def path_hash_size(self) -> int | None:
        """AC17: the running companion's bytes per hop in a path, or None when stopped."""
        prefs = getattr(self._companion, "prefs", None)
        return None if prefs is None else int(prefs.path_hash_mode) + 1

    def set_prefs(self, prefs: Mapping[str, Any]) -> bool:
        """Change the running companion's settings, saved as the app's are; False if stopped."""
        if self._companion is None:
            return False
        for key, value in prefs.items():
            setattr(self._companion.prefs, key, value)
        self._companion.mark_changed()
        return True

    async def advert(self, flood: bool) -> TxResult | None:
        if self._companion is None or self._radio is None:
            return None
        await self._companion.advertise(flood)
        return self._radio.last_result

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
            path_hash_mode=self._path_hash_mode,
            paths=self._paths,
            packed=self._packed,
            link=self._link,
        )
        server = PersistentFrameServer(
            companion,
            identity.get_public_key()[:1].hex(),
            port=self._port,
            bind_address=self._bind,
            allow=self._allow,
            connections=self.connections,
        )
        await companion.start()
        saving = asyncio.create_task(companion.keep_saved())
        try:
            await server.start()
            self.listening = (self._bind, self._port)
            self._companion, self._radio, self._server = companion, radio, server
            await asyncio.Event().wait()
        finally:
            self._companion = self._radio = self._server = None
            self.listening = None
            await server.stop()
            saving.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await saving
            await companion.stop()
