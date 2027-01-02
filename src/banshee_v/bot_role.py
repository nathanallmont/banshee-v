"""Item 41: a Bot Studio bot as its own node on the mesh: the App node, with our engine in it."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from banshee_v.app_role import AppHost, AppRefusedError, AppRole, Event
from banshee_v.bot_blocks import BotError, Design, parse, problems
from banshee_v.bot_engine import Answer, Engine, Heard, Memory
from banshee_v.classes import Class
from banshee_v.files import on_disk, write_atomic

if TYPE_CHECKING:
    from banshee_v.switch import VirtualRadio

log = logging.getLogger(__name__)

VERSION = 1
MAX_FILE_BYTES = 1024 * 1024
SAVE_DELAY_S = 60.0  # As a companion's: a busy bot costs the SD card one write a minute at most.
BUSY_WAIT_S = 10.0  # Before a send refused for a moment is tried again.
# systemd's own sign that the time has been set; the folder is there only while it keeps the time.
TIME_KEPT = Path("/run/systemd/timesync")
EARLIEST = 1_767_225_600  # 2026: a clock before it was never set.


def read_bot(path: Path) -> tuple[Design, Memory]:
    """A bot's blocks, and its lists and counters; BotError if the file is not one of ours."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise BotError("the bot's file is too big")
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BotError("the bot's file is missing") from None
    except BotError:
        raise
    except (OSError, ValueError, RecursionError):
        raise BotError("the bot's file is damaged") from None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise BotError("the bot's file is from another version of banshee-v")
    design = parse(data.get("design"))
    try:
        return design, Memory.load(data.get("memory"), design)
    except ValueError as err:
        raise BotError(str(err)) from None


def write_bot(path: Path, design: Design) -> None:
    """A new bot, with nothing in its lists and counters."""
    data = {"version": VERSION, "design": design.data, "memory": Memory().dump()}
    write_atomic(path, json.dumps(data, ensure_ascii=False))


def save_memory(path: Path, memory: Mapping[str, Any]) -> None:
    """Only the lists and counters: the blocks in the file may be newer than those running."""
    data = json.loads(path.read_text(encoding="utf-8"))
    write_atomic(path, json.dumps({**data, "memory": memory}, ensure_ascii=False))


def clock_set(now: float) -> bool:
    """Whether the host knows the time: a Pi has no clock of its own after a power cut."""
    if TIME_KEPT.is_dir():
        return (TIME_KEPT / "synchronized").exists()
    return now >= EARLIEST


class _Live:
    """The engine's World on the real mesh."""

    def __init__(self, role: BotRole) -> None:
        self._role = role

    @property
    def node_name(self) -> str:
        return self._role.shown_name()

    def wall(self) -> float:
        return time.time()

    def mono(self) -> float:
        return time.monotonic()

    def local(self, at: float) -> datetime:
        return datetime.fromtimestamp(at).astimezone()

    def clock_set(self) -> bool:
        return clock_set(self.wall())

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def send(self, text: str, *, to: str | None, channel: str | None, klass: Class) -> Answer:
        try:
            result, _ = await self._role.send_text(text, to=to, channel=channel, klass=klass)
        except AppRefusedError as err:
            return Answer(False, str(err))
        busy = result.reason in ("queue_full", "channel_busy")
        wait = result.wait_s if result.wait_s is not None else BUSY_WAIT_S if busy else None
        return Answer(result.accepted, result.reason, wait)

    def has_channel(self, name: str) -> bool:
        return name in self._role.channels()

    def is_public(self, name: str) -> bool:
        return name in self._role.public_channels()

    def other_bot(self, key: str, name: str) -> bool:
        """Any bot here; on a channel that includes this one, as its own post may be repeated."""
        bots = {bot.hex(): said() for bot, said in self._role.host.bots.items()}
        return key in bots if key else bool(name) and name in bots.values()


class BotRole(AppRole):
    """One bot: no port and no token, as nothing connects to it."""

    takes_data = False

    def __init__(
        self,
        *,
        seed: bytes,
        node_name: str,
        state_file: Path,
        bot_file: Path,
        radio_config: Mapping[str, int],
        advert_interval_hours: int,
        host: AppHost,
        path_hash_mode: int | None = None,
    ) -> None:
        super().__init__(
            seed=seed,
            node_name=node_name,
            port=0,
            state_file=state_file,
            radio_config=radio_config,
            token="",
            advert_interval_hours=advert_interval_hours,
            data_channels=(),
            host=host,
            path_hash_mode=path_hash_mode,
        )
        self._bot_file = bot_file
        self._engine: Engine | None = None
        self._hops: int | None = None
        self._problem: str | None = None
        self._dirty = asyncio.Event()

    def activity(self) -> dict[str, Any] | None:  # type: ignore[override]
        return None  # No program connects to it; bot_status has its figures.

    def bot_status(self) -> dict[str, Any]:
        counts = self._engine.status() if self._engine is not None else {"last_ran": None}
        return {**counts, "problem": self._problem}

    # Running.

    async def run(self, radio: VirtualRadio) -> None:
        """AC9: whatever is wrong with the bot ends this role alone, and its tile says why."""
        self._problem = None
        self._dirty.clear()
        try:
            design, memory = read_bot(self._bot_file)
            if unfinished := problems(design, self.shown_name()):
                raise BotError(f"the bot is not finished: {unfinished[0].says}")
            memory.on_change = self._dirty.set
            self._engine = Engine(design, memory, _Live(self))
            await super().run(radio)
        except Exception as err:
            known = isinstance(err, ValueError | RuntimeError)
            self._problem = str(err) if known else f"a fault in the bot ({type(err).__name__})"
            raise

    @contextlib.asynccontextmanager
    async def _door(self) -> AsyncIterator[tuple[str, int] | None]:
        yield None

    async def _work(self) -> None:
        engine, key = self._engine, self.public_key()
        if engine is None:
            return
        self._keep_channels(engine.design.named("channel"))
        self.host.bots[key] = self.shown_name
        saving = asyncio.create_task(self._keep_saved(engine))
        try:
            await engine.run()
        finally:
            self.host.bots.pop(key, None)
            saving.cancel()
            await asyncio.gather(saving, return_exceptions=True)

    async def _keep_saved(self, engine: Engine) -> None:
        """AC10: lists and counters, at most once a minute, and once more on the way out."""
        try:
            while True:
                await self._dirty.wait()
                await asyncio.sleep(SAVE_DELAY_S)
                await self._save(engine)
        finally:
            if self._dirty.is_set():
                await self._save(engine)

    async def _save(self, engine: Engine) -> None:
        self._dirty.clear()
        try:
            await on_disk(save_memory, self._bot_file, engine.memory.dump())
        except (OSError, ValueError) as err:  # Tried again with the next change.
            self._dirty.set()
            log.error("bot %s's lists and counters could not be saved: %s", self.name, err)

    # Channels.

    def _keep_channels(self, used: set[str]) -> None:
        """Join the open channels its blocks use and leave those they no longer do.

        A private one is joined with its key by the operator, and is left alone here.
        """
        from banshee_v.app_server import hashtag_key

        for name in self.channels():
            if _open(name) and name not in used:
                self.leave(name)
        for name in sorted(used - set(self.channels())):
            if _open(name):
                key = _public_key() if name == "Public" else bytes.fromhex(hashtag_key(name))
                with contextlib.suppress(AppRefusedError):  # Full: shown as missing.
                    self.join(name, key)

    def public_channels(self) -> set[str]:
        """MeshCore's Public, by its key, whatever it is called here."""
        public = _public_key()
        return {
            channel["name"]
            for channel in self._stored_channels()
            if bytes.fromhex(channel["secret"])[:16] == public
        }

    # What it hears.

    def _on_message(self, event: Any) -> None:
        self._hops = _hops(event)
        super()._on_message(event)

    def _on_channel_message(self, event: Any) -> None:
        self._hops = _hops(event)
        super()._on_channel_message(event)

    def _give(self, topic: str, event: Event) -> None:
        if self._engine is None or self._companion is None:
            return
        kind = event["type"]
        if kind == "advert":
            self._engine.hear(Heard("heard", key=event["from"], name=event["name"]))
        elif kind in ("message", "channel"):
            self._engine.hear(
                Heard(
                    kind,
                    text=event["text"],
                    key=event.get("from", ""),
                    name=event["name" if kind == "message" else "sender"],
                    channel=event.get("channel", ""),
                    at=int(event["time"]),
                    snr=float(event["snr"] or 0.0),
                    hops=self._hops,
                )
            )


def _hops(event: Any) -> int | None:
    """How many repeaters passed it on; MeshCore marks a message sent along a set path 0xFF."""
    length = event.path_len
    return None if length is None or length in (0xFF, -1) else int(length) & 0x3F


def _open(name: str) -> bool:
    return name.startswith("#") or name == "Public"


def _public_key() -> bytes:
    from openhop_core.companion.constants import PUBLIC_GROUP_PSK

    return base64.b64decode(PUBLIC_GROUP_PSK)
