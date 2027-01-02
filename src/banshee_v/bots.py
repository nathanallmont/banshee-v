"""Item 41: what Bot Studio asks for: making, changing and trying out bots."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from banshee_v import edits
from banshee_v.bot_blocks import Design, Problem, is_open, parse, problems
from banshee_v.bot_file import file_name, from_file, to_file
from banshee_v.bot_role import Stored, save_design, stored, write_bot
from banshee_v.bot_templates import TEMPLATES
from banshee_v.bot_try import Try
from banshee_v.companion_state import read_state
from banshee_v.control import Control
from banshee_v.files import on_disk
from banshee_v.settings import MAX_BOTS, RoleSettings

log = logging.getLogger(__name__)

DEFAULT_SHARE = 0.005
MAX_TRIES = 20  # Try it chats kept; the oldest is forgotten, and starts afresh if used again.


class OwnNodes:
    """The channels and contacts of the operator's own companions, which a bot may use."""

    def __init__(self, control: Control) -> None:
        self._control = control

    def _kept(self, part: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for spec in self._control.settings.roles:
            if spec.kind != "companion" or spec.state_file is None:
                continue
            state = getattr(self._control.role(spec.name), "state", lambda: None)()
            if state is None:
                try:
                    state = read_state(spec.state_file)
                except ValueError:
                    continue  # Its own tile says so.
            found.extend((state or {}).get(part, []))
        return found

    def channels(self) -> list[str]:
        return sorted({c["name"] for c in self._kept("channels") if c["name"]})

    def channel_key(self, name: str) -> bytes | None:
        found = (c["secret"] for c in self._kept("channels") if c["name"] == name)
        key = next(found, None)
        return None if key is None else bytes.fromhex(key)[:16]

    def people(self) -> list[dict[str, str]]:
        from openhop_core.companion.constants import ADV_TYPE_CHAT

        known = {
            c["public_key"]: c["name"]
            for c in self._kept("contacts")
            if c["adv_type"] == ADV_TYPE_CHAT
        }
        people = [{"key": key, "name": name or key[:8]} for key, name in known.items()]
        return sorted(people, key=lambda person: person["name"].casefold())

    def contact(self, key: str) -> dict[str, Any] | None:
        return next((person for person in self.people() if person["key"] == key), None)


class Bots:
    """The operator's bots, as Bot Studio sees them."""

    def __init__(self, control: Control, act: Callable[[str, str], Awaitable[None]]) -> None:
        self._control, self._act = control, act
        self.own = OwnNodes(control)
        self._tries: OrderedDict[str, Try] = OrderedDict()
        self._lock = asyncio.Lock()

    def _spec(self, name: str) -> tuple[RoleSettings, Path]:
        for spec in self._control.settings.roles:
            if spec.name == name and spec.kind == "bot" and spec.bot_file is not None:
                return spec, spec.bot_file
        raise KeyError(name)

    def _running(self, name: str) -> bool:
        role = self._control.role(name)
        return bool(getattr(role, "on_air", lambda: False)())

    def _shown_name(self, spec: RoleSettings) -> str:
        return str(getattr(self._control.role(spec.name), "shown_name", lambda: spec.node_name)())

    async def page(self, name: str = "") -> dict[str, Any]:
        """All the studio needs to show one bot, or a new one."""
        settings = self._control.settings
        found: dict[str, Any] = {
            "name": name,
            "node_name": "",
            "design": None,
            "version": "",
            "previous": False,
            "running": False,
            "problem": "",
            "templates": TEMPLATES,
            "channels": self.own.channels(),
            "people": self.own.people(),
            "full": sum(role.kind == "bot" for role in settings.roles) >= MAX_BOTS,
            "share": DEFAULT_SHARE,
            "free": round(max(0.0, settings.total_fraction - sum(settings.shares.values())), 6),
            "givers": [
                {"name": r.name, "node_name": r.node_name or r.name, "share": r.share}
                for r in settings.roles
            ],
            "min_share": edits.MIN_SHARE,
        }
        if name:
            spec, path = self._spec(name)
            now = await on_disk(stored, path)
            found |= {
                "node_name": self._shown_name(spec),
                "design": None if now.design is None else now.design.data,
                "version": now.version,
                "previous": now.previous is not None,
                "running": self._running(name),
                "problem": now.problem,
            }
        return found

    def problems(self, design: Design, node_name: str, name: str = "") -> list[Problem]:
        """AC3: the blocks' own, and the channels and people no node here knows."""
        found = {p.where: p for p in problems(design, node_name)}
        role = self._control.role(name) if name else None
        channels = {*self.own.channels(), *getattr(role, "channels", list)()}
        people = {p["key"] for p in self.own.people()}
        people |= {c["key"] for c in getattr(role, "contacts", list)()}
        for where, block in design.blocks():
            channel = block.get("channel")
            if channel and not is_open(channel) and channel not in channels:
                says = "Join this channel on a companion first, or use one that starts with #."
                found.setdefault(where, Problem(where, says))
            if block["block"] == "send" and block["who"] and block["who"] not in people:
                says = "None of your companions knows this person yet."
                found.setdefault(where, Problem(where, says))
        return list(found.values())

    def check(self, data: Any, node_name: str, name: str = "") -> list[dict[str, str]]:
        return [vars(p) for p in self.problems(parse(data), node_name, name)]

    def to_file(self, data: Any, node_name: str) -> tuple[str, str]:
        """AC12: what to call the file, and what is in it."""
        return file_name(node_name), to_file(parse(data), node_name.strip())

    def open_file(self, text: str) -> dict[str, Any]:
        """AC12: a bot to look at on the screen; it is no node until Go live is pressed."""
        design, name = from_file(text)
        return {"design": design.data, "name": name}

    def _ready(self, design: Design, node_name: str, name: str = "") -> None:
        if found := self.problems(design, node_name, name):
            raise ValueError(f"it is not finished: {found[0].says.rstrip('.')}")

    def check_rename(self, name: str, node_name: str) -> None:
        """A longer name leaves less room in a channel's messages."""
        spec = next((r for r in self._control.settings.roles if r.name == name), None)
        if spec is None or spec.bot_file is None:
            return
        design = stored(spec.bot_file).design
        before = {p.where for p in problems(design, self._shown_name(spec))} if design else set()
        if design and {p.where for p in problems(design, node_name)} - before:
            raise ValueError("with that name one of its channel messages is too long")

    async def go_live(self, data: Any, node_name: str, share: float, take_from: str) -> str:
        """AC5, AC6: a new bot joins the mesh as its own node; its role name is returned."""
        node_name, design = node_name.strip(), parse(data)
        if not node_name:
            raise ValueError("give the bot a name")
        self._ready(design, node_name)
        async with self._lock:
            control = self._control
            name = edits.role_name_for(control.settings, node_name, "bot", unused=True)
            edit = edits.add_bot(control.settings, name, node_name, share, take_from)
            path = edits.bot_file(control.settings, name)
            await on_disk(write_bot, path, design)
            try:
                await control.change(await asyncio.to_thread(control.version), edit)
            except BaseException:
                path.unlink(missing_ok=True)
                raise
        log.info("admin put a new bot live: %s", name)
        return name

    async def save(self, name: str, data: Any, version: str, *, start: bool) -> str:
        """AC11: changed blocks, in use from the next message on."""
        return await self._change(name, parse(data), version, start=start)

    async def put_back(self, name: str, version: str) -> str:
        """AC11: the version saved before this one; pressed again, this one."""
        now: Stored = await on_disk(stored, self._spec(name)[1])
        if now.previous is None:
            raise ValueError("there is no earlier version")
        await self._change(name, now.previous, version, start=False)
        return "The version before is back."

    async def _change(self, name: str, design: Design, version: str, *, start: bool) -> str:
        spec, path = self._spec(name)
        async with self._lock:
            if start or self._running(name):
                self._ready(design, self._shown_name(spec), name)
            await on_disk(save_design, path, design, version)
            if self._running(name):
                self._control.role(name).swap(design)  # type: ignore[union-attr]
                return "Saved. It uses the new blocks from now on."
            if start:
                await self._act(name, "start")
                return "Saved, and on the air."
            return "Saved. It is switched off."

    async def try_it(
        self, chat: str, data: Any, node_name: str, event: dict[str, Any]
    ) -> dict[str, Any]:
        """AC4: one thing said to, or heard by, the bot as it is now on the screen."""
        design, trying = parse(data), self._tries.get(chat)
        if trying is None:
            chat, trying = secrets.token_urlsafe(12), Try(design, node_name)
            self._tries[chat] = trying
            if len(self._tries) > MAX_TRIES:
                self._tries.popitem(last=False)
        self._tries.move_to_end(chat)
        async with trying.lock:
            said = await trying.say(design, node_name, set(self.own.channels()), event)
            return {"chat": chat, **said}
