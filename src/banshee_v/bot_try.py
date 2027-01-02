"""Item 41, AC4: Bot Studio's Try it, a chat with the bot where nothing goes on the air."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from datetime import datetime
from typing import Any

from banshee_v.bot_blocks import MAX_NAME_BYTES, MAX_TEXT_BYTES, Design, is_open
from banshee_v.bot_engine import Answer, Engine, Heard, Memory, Ran
from banshee_v.classes import Class

MAX_JUMPS = 100  # Timed runs shown for one skip ahead.
HOUR_S, DAY_S = 3600, 86_400
TRY_GAP_S = 15  # Pretend time between two things said, so one answer never waits for another.


class Pretend:
    """The engine's World for Try it: nothing here can reach the radio (AC4)."""

    def __init__(self, node_name: str) -> None:
        self.node_name = node_name
        self.now = time.time()
        self.steady = 0.0
        self.channels: set[str] = set()

    def wall(self) -> float:
        return self.now

    def mono(self) -> float:
        return self.steady

    def local(self, at: float) -> datetime:
        return datetime.fromtimestamp(at).astimezone()

    def clock_set(self) -> bool:
        return True

    async def sleep(self, seconds: float) -> None:
        self.move_on(seconds)

    def move_on(self, seconds: float) -> None:
        self.now += seconds
        self.steady += seconds

    async def send(self, text: str, *, to: str | None, channel: str | None, klass: Class) -> Answer:
        return Answer(True)

    def has_channel(self, name: str) -> bool:
        return is_open(name) or name in self.channels

    def is_public(self, name: str) -> bool:
        return name == "Public"

    def other_bot(self, key: str, name: str) -> bool:
        return False


class Try:
    """One Try it chat: the live bot's engine with a pretend mesh and clock."""

    def __init__(self, design: Design, node_name: str) -> None:
        self.world = Pretend(node_name)
        self.memory = Memory()
        self.engine = Engine(design, self.memory, self.world)
        self.count = 0
        self.lock = asyncio.Lock()

    async def say(
        self, design: Design, node_name: str, channels: set[str], event: dict[str, Any]
    ) -> dict[str, Any]:
        """One thing said to, or heard by, the bot as it is now on the screen."""
        self.world.node_name = node_name or "Bot"
        self.world.channels = channels
        if design.data != self.engine.design.data:
            self.engine.swap(design)
        return {"runs": await self.play(event), **self.state()}

    async def play(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        kind = event.get("kind")
        if kind in ("hour", "day", "next"):
            return await self._skip(str(kind))
        if kind not in ("message", "channel", "heard"):
            raise ValueError("that cannot be tried")
        name, text = _typed(event, "name", MAX_NAME_BYTES), _typed(event, "text", MAX_TEXT_BYTES)
        key = str(event.get("key") or hashlib.sha256(f"try {name}".encode()).hexdigest())
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("that is not a node's key")
        self.count += 1
        self.world.move_on(TRY_GAP_S)
        channel = _typed(event, "channel", MAX_NAME_BYTES) if kind == "channel" else ""
        ran = await self.engine.handle(
            Heard(
                str(kind),
                text=text,
                key="" if channel else key,
                name=name,
                channel=channel,
                at=self.count,
                snr=9.0,
                hops=0,
            )
        )
        return [self._told(ran)] if ran else []

    async def _skip(self, kind: str) -> list[dict[str, Any]]:
        """Move the pretend clock on, running each timed rule on the way."""
        told: list[dict[str, Any]] = []
        end = self.world.now + (DAY_S if kind == "day" else HOUR_S)
        for _ in range(MAX_JUMPS):
            due = self.engine.next_due()
            if due is None or (kind != "next" and due > end):
                break
            self.world.move_on(max(0.0, due - 60 - self.world.now))
            await self.engine.tick()
            self.world.move_on(max(0.0, due - self.world.now))
            told.extend(self._told(ran) for ran in await self.engine.tick())
            if kind == "next":
                return told
        if kind != "next":
            self.world.move_on(max(0.0, end - self.world.now))
        return told

    def _told(self, ran: Ran) -> dict[str, Any]:
        rule = self.engine.design.rules[ran.rule]
        return {
            "rule": ran.rule,
            "part": ran.part,
            "blocks": 1 + len(rule.get("if", [])) + len(ran.steps),
            "steps": [vars(step) for step in ran.steps],
        }

    def state(self) -> dict[str, Any]:
        now = self.world.local(self.world.now)
        return {
            "clock": f"{now:%a %H:%M}",
            "timed": self.engine.next_due() is not None,
            "lists": {n: [who or key[:8] for key, who in w] for n, w in self.memory.lists.items()},
            "counters": dict(self.memory.counters),
        }


def _typed(event: dict[str, Any], field: str, most: int) -> str:
    text = event.get(field, "")
    if not isinstance(text, str) or len(text.encode("utf-8", "replace")) > most:
        raise ValueError(f"the {field} must be text of at most {most} bytes")
    return text
