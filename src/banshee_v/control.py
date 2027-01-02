"""Changes from the admin screen: saved through the settings file, then applied (AC10, AC15).

A change to one role restarts only that role; a radio-level change restarts the radio and every
role together (they all share it), while the admin screen stays up.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from banshee_v import room_passwords
from banshee_v.alerts import AlertRules
from banshee_v.budget import AirtimeBudget
from banshee_v.companion_state import read_state, set_prefs
from banshee_v.connections import Connections
from banshee_v.edits import allow_address, guest_location
from banshee_v.files import write_atomic
from banshee_v.roles import AdvertRefusedError, Role, RoleManager
from banshee_v.settings import LIMIT_DEFAULTS, RoleSettings, Settings
from banshee_v.settings_file import Raw, SettingsFile

log = logging.getLogger(__name__)
Edit = Callable[[Raw], None]
ADVERT_RETRY_S = 0.5


def location_prefs(at: tuple[float, float] | None) -> dict[str, Any]:
    from openhop_core.companion.constants import ADVERT_LOC_NONE, ADVERT_LOC_SHARE

    if at is None:
        return {"latitude": 0.0, "longitude": 0.0, "advert_loc_policy": ADVERT_LOC_NONE}
    return {"latitude": at[0], "longitude": at[1], "advert_loc_policy": ADVERT_LOC_SHARE}


def radio_level(settings: Settings) -> Settings:
    """Everything but the roles, the admin screen, the airtime limits (item 17 AC6) and the alert
    rules (item 24 AC9), applied in place: a change here restarts the radio."""
    return replace(
        settings,
        roles=(),
        admin=None,
        bulk_ceiling=LIMIT_DEFAULTS["bulk_ceiling"],
        chat_ceiling=LIMIT_DEFAULTS["chat_ceiling"],
        node_part=LIMIT_DEFAULTS["node_part"],
        alerts=AlertRules(),
    )


class Control:
    """The one place a saved change is checked, written and applied."""

    def __init__(
        self,
        file: SettingsFile,
        settings: Settings,
        build_roles: Callable[[Settings], Mapping[str, Role]],
    ) -> None:
        self.file = file
        self.settings = settings
        self._build_roles = build_roles
        self._lock = asyncio.Lock()
        self.restart = asyncio.Event()  # Set when the radio must restart with the saved settings.
        self._manager: RoleManager | None = None
        self._budget: AirtimeBudget | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    def attach(self, manager: RoleManager, budget: AirtimeBudget, settings: Settings) -> None:
        """Called by the service each time the radio (re)starts."""
        self._manager, self._budget = manager, budget
        if self.settings == settings:
            self.restart.clear()
        else:  # Saved while it was starting: once more, with those.
            self.restart.set()

    async def detach(self) -> None:
        """The radio is stopping: a change saved from now on is used at its next start."""
        async with self._lock:
            self._manager = None

    def role(self, name: str) -> Role | None:
        return self._manager.role(name) if self._manager is not None else None

    def vet(self, settings: Settings) -> Mapping[str, Role]:
        """Build every role, as a start would; raises if a key or file is wrong."""
        return self._build_roles(settings)

    async def rebuild_role(self, name: str, change: Callable[[bool], None]) -> None:
        """Stop one role, change its files, and start it again from them if it was running."""
        async with self._lock:
            manager = self._manager
            running = manager is not None and manager.running(name)
            if manager is not None:
                await manager.stop(name)
            try:
                await asyncio.to_thread(change, running)
            finally:
                if manager is not None:
                    roles = self._build_roles(self.settings)
                    await manager.replace(name, roles[name], start=running)

    def version(self) -> str:
        return self.file.read()[1]

    async def change(self, version: str, edit: Edit, *, renamed: str = "") -> str:
        """Save one change and apply it; ValueError names a refused field and nothing changes.

        renamed: the role whose name was typed, which wins over one given in the MeshCore app.
        """
        async with self._lock:
            new, roles = await self._save(version, edit)
            return await self._apply(new, roles, renamed)

    async def change_radio(self, version: str, edit: Edit, path_hash_size: int | None) -> str:
        """A radio change; AC17: a preset's path hash size goes to every companion first."""
        async with self._lock:
            new, roles = await self._save(version, edit)
            if path_hash_size is None:  # Custom settings: each companion keeps its size.
                return await self._apply(new, roles)
            changed = await self._set_path_hash(new, path_hash_size)
            said = await self._apply(new, roles)
            if changed:
                hops = f"{path_hash_size} byte{'s' if path_hash_size > 1 else ''} per hop"
                said += f" Path hash size {hops} on {', '.join(changed)}."
            return said

    async def _save(self, version: str, edit: Edit) -> tuple[Settings, Mapping[str, Role]]:
        built: dict[str, Mapping[str, Role]] = {}

        def vet(new: Settings) -> None:
            built["roles"] = self._build_roles(new)  # Key checks, and new keys made here.

        new = await asyncio.to_thread(self.file.change, version, edit, vet)
        return new, built["roles"]

    async def _set_path_hash(self, settings: Settings, size: int) -> list[str]:
        """Each companion not already at this size, changed in place if running, else its file."""
        mode, changed = size - 1, list[str]()
        for spec in settings.roles:
            if spec.kind not in ("companion", "app", "bot") or spec.state_file is None:
                continue
            role = self._manager.role(spec.name) if self._manager is not None else None
            now = getattr(role, "path_hash_size", lambda: None)()
            if now is not None:  # Running: changed in place, saved as the app's changes are.
                change = getattr(role, "set_prefs", lambda _: False)
                if now != size and change({"path_hash_mode": mode}):
                    changed.append(spec.name)
                continue
            state = await asyncio.to_thread(read_state, spec.state_file)
            if state is not None and state["prefs"].get("path_hash_mode", 0) != mode:
                await asyncio.to_thread(set_prefs, spec.state_file, {"path_hash_mode": mode})
                changed.append(spec.name)
        if changed:
            log.info("admin set path hash size %d on %s", size, ", ".join(changed))
        return changed

    async def set_location(
        self, name: str, at: tuple[float, float] | None, version: str = ""
    ) -> str:
        """A role's advertised location, or none.

        A companion keeps it in its state, like the app's. A room server or repeater keeps it
        in the settings file; the role restarts and its next advert carries it.
        """
        spec = next((r for r in self.settings.roles if r.name == name), None)
        if spec is None:
            raise KeyError(name)
        if at is not None and not (-90 <= at[0] <= 90 and -180 <= at[1] <= 180):
            raise ValueError("latitude must be -90 to 90 and longitude -180 to 180")
        if spec.kind == "guest":
            await self.change(version, guest_location(name, at))
            log.info("admin set the location of %s", name)
            return "Location saved; the role restarts and its next advert carries it."
        if spec.state_file is None:
            raise ValueError("this role has no location")
        prefs = location_prefs(at)
        role = self._manager.role(name) if self._manager is not None else None
        if role is None or not getattr(role, "set_prefs", lambda _: False)(prefs):
            await asyncio.to_thread(set_prefs, spec.state_file, prefs)
        log.info("admin set the location of %s", name)
        return "Location saved; it goes out with the next advert."

    async def set_room_passwords(self, name: str, admin: str | None, guest: str | None) -> str:
        """Item 79: a room server's passwords; blank keeps one; the room restarts with them."""
        spec = next((r for r in self.settings.roles if r.name == name), None)
        if spec is None:
            raise KeyError(name)
        if spec.kind != "guest":
            raise ValueError("passwords are set here for room servers and repeaters only")
        if admin is None and guest is None:
            raise ValueError("type a new admin or guest password")
        async with self._lock:
            await asyncio.to_thread(
                room_passwords.save, room_passwords.path_for(spec.key_file, name), admin, guest
            )
            log.info("admin changed the passwords of %s", name)
            manager = self._manager
            if manager is None or manager.health()[name]["state"] == "stopped":
                return f"Passwords saved; {name} uses them from its next start."
            await manager.restart(name)
            return f"Passwords saved; {name} restarted with them."

    def save_new_room_passwords(self, name: str, admin: str, guest: str) -> Callable[[], None]:
        """Item 79: a new room's passwords, written before the room is added and first built.

        Returns the undo for a refused add (console security AC3): the file goes back to how it
        was, removed if it was not there.
        """
        if any(r.name == name for r in self.settings.roles):
            raise ValueError(f"{name} is already a role")
        if not admin or not guest:
            raise ValueError("type an admin password and a guest password")
        keys = self.settings.roles[0].key_file.parent
        path = room_passwords.path_for(keys / f"{name}.key", name)
        before = path.read_bytes() if path.exists() else None
        room_passwords.save(path, admin, guest)

        def undo() -> None:
            if before is None:
                path.unlink(missing_ok=True)
            else:
                write_atomic(path, before.decode("utf-8"))

        return undo

    async def allow_address(self, name: str, address: str) -> str:
        """Item 14: let a refused address in at once; nothing restarts, so no app is dropped."""
        async with self._lock:
            old = self.settings
            spec = next((r for r in old.roles if r.name == name), None)
            if spec is None:
                raise KeyError(name)
            if address in spec.allow:
                return f"{address} is already allowed."
            role = self.role(name)
            connections: Connections | None = getattr(role, "connections", None)
            if connections is None or not connections.can_allow(address):
                raise ValueError(
                    "that address is not on the refused list; try again from the phone"
                )
            new, roles = await self._save(self.version(), allow_address(name, address))
            wider = replace(spec, allow=(*spec.allow, address))
            expected = replace(old, roles=tuple(wider if r is spec else r for r in old.roles))
            if new == expected:
                self.settings = new
                role.allow_address(address)  # type: ignore[union-attr]
            else:  # The file was also changed by hand: apply all of it, as any save does.
                await self._apply(new, roles)
            log.info("admin allowed %s to connect to %s", address, name)
            return f"Allowed {address}. Connect again from the phone."

    async def new_token(self, name: str) -> str:
        """Item 27: a new token for an app; the old one stops working at once."""
        spec = next((r for r in self.settings.roles if r.name == name), None)
        if spec is None or spec.kind != "app" or spec.token_file is None:
            raise KeyError(name)
        file = spec.token_file
        await self.rebuild_role(name, lambda _: file.unlink(missing_ok=True))
        log.warning("admin made a new token for app %s", name)
        return "New token made; the old one no longer works. Show it to copy it."

    async def restart_radio(self) -> None:
        log.info("admin restarted the radio")
        self.restart.set()

    async def _apply(self, new: Settings, roles: Mapping[str, Role], renamed: str = "") -> str:
        old, manager, budget = self.settings, self._manager, self._budget
        self.settings = new
        if manager is None or budget is None or radio_level(new) != radio_level(old):
            self.restart.set()
            return "Saved. The radio restarts with the new settings."
        before = {spec.name: spec for spec in old.roles}
        after = {spec.name: spec for spec in new.roles}
        for name in before.keys() - after.keys():
            await manager.remove(name)
            log.info("role %s removed; its key and state files are kept", name)
        budget.set_shares(new.shares, source_parts=new.source_parts)
        budget.set_ceilings(new.ceilings)
        touched = []
        for name, spec in after.items():
            if name not in before:
                await manager.replace(name, roles[name], start=True)
                touched.append(name)
            elif replace(spec, share=before[name].share) != before[name] or name == renamed:
                # A share is the budget's alone, set above: no restart for it (item 41 AC6).
                rename = spec.node_name != before[name].node_name or name == renamed
                await self._swap(manager, spec, roles[name], rename)
                touched.append(name)
        return f"Saved. Restarted {', '.join(touched)}." if touched else "Saved."

    async def _swap(
        self, manager: RoleManager, new: RoleSettings, role: Role, rename: bool
    ) -> None:
        running = manager.running(new.name)
        if new.kind in ("companion", "app", "bot") and rename and new.state_file:
            # A companion's saved name wins over the settings file, so rename it there too.
            await manager.stop(new.name)
            await asyncio.to_thread(set_prefs, new.state_file, {"node_name": new.node_name})
        await manager.replace(new.name, role, start=running)
        if running and manager.adverts(new.name) and rename:
            task = asyncio.create_task(_advert_when_up(manager, new.name))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)


async def _advert_when_up(manager: RoleManager, name: str, tries: int = 40) -> None:
    """AC15: a renamed role tells the mesh once it is back on the air; a refusal is logged."""
    for _ in range(tries):
        try:
            await manager.advert(name, flood=True, renamed=True)
            return
        except AdvertRefusedError as err:
            if "not on the air" not in str(err) or not manager.running(name):
                log.warning("role %s renamed but its advert did not go: %s", name, err)
                return
        await asyncio.sleep(ADVERT_RETRY_S)
    log.warning("role %s renamed but did not come back on the air to advert", name)
