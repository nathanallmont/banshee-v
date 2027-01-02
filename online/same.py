"""Item 42, AC3: random bots, played with the engine here and in the browser's Python alike."""

from __future__ import annotations

import hashlib
import json
import random
from typing import Any

from banshee_v.bot_blocks import DOS, FILLS, IFS, BotError, parse, problems
from banshee_v.bot_file import from_file, to_file
from banshee_v.bot_try import Try

WORDS = [
    "a",
    "{name}",
    "\u202e",
    "\n",
    "👨‍👩‍👧",
    "e\u0301",
    "🇬🇧",
    "ping",
    "test",
    " ",
    "\\",
    "%s",
    "x" * 50,
]
WORDS += ["漢字" * 9, "\u0301" * 30, "ping!", "(", "[", "*", "\x00"]
CHANNELS = ["#test", "#two", "Public", "Crew"]
KEYS = [f"{n:064x}" for n in range(12)]
NODE = "Böt"


class Maker:
    def __init__(self, seed: int) -> None:
        self.r = random.Random(seed)  # noqa: S311 - the same bots every time.

    def words(self, most: int = 6) -> str:
        return "".join(self.r.choice(WORDS) for _ in range(self.r.randint(0, most)))

    def clock(self) -> str:
        return f"{self.r.randrange(24):02d}:{self.r.randrange(60):02d}"

    def days(self) -> list[int]:
        return self.r.sample(range(7), self.r.randint(0, 7))

    def text(self) -> list[Any]:
        parts: list[Any] = []
        for _ in range(self.r.randint(1, 5)):
            fill = self.r.choice(FILLS)
            named = {fill: self.r.choice("LM")} if fill in ("list", "counter") else {}
            parts.append(self.r.choice([self.words(2)[:60], {"fill": fill, **named}]))
        return parts

    def block(self, kinds: dict[str, Any]) -> dict[str, Any]:
        kind = self.r.choice(list(kinds))
        fields = {
            "text": self.words(2)[:60] if kind == "text" else self.text(),
            "channel": self.r.choice(CHANNELS),
            "who": self.r.choice(KEYS),
            "name": "N",
            "list": self.r.choice("LM"),
            "counter": self.r.choice("LM"),
            "by": self.r.randint(-1000, 1000),
            "seconds": self.r.randint(1, 600),
            "how": self.r.choice(["contains", "starts", "is"]),
            "from": self.clock(),
            "to": self.clock(),
            "days": self.days(),
            "has": self.r.random() < 0.5,
        }
        return {"block": kind, **{field: fields[field] for field in kinds[kind]}}

    def when(self) -> dict[str, Any]:
        word = self.r.choice(["ping", "(", "a", "漢字"])
        return self.r.choice(
            [
                {"block": "message"},
                {"block": "channel", "channel": self.r.choice(CHANNELS), "word": word},
                {"block": "heard"},
                {"block": "every", "minutes": self.r.randint(15, 60)},
                {"block": "time", "at": self.clock(), "days": self.days()},
            ]
        )

    def rule(self) -> dict[str, Any]:
        rule = {"when": self.when(), "do": [self.block(DOS) for _ in range(self.r.randint(1, 5))]}
        if self.r.random() < 0.5:
            rule["if"] = [self.block(IFS) for _ in range(self.r.randint(1, 2))]
        if self.r.random() < 0.3:
            rule["otherwise"] = [self.block(DOS) for _ in range(self.r.randint(1, 3))]
        return rule

    def event(self) -> dict[str, Any]:
        kind = self.r.choice(["message", "message", "channel", "heard", "hour", "day", "next"])
        if kind in ("hour", "day", "next"):
            return {"kind": kind}
        said = {
            "kind": kind,
            "name": self.r.choice(["Sam", "Zoë", "漢字", "👨‍👩‍👧"]),
            "key": self.r.choice(KEYS),
            "text": f"{self.r.choice(['ping', 'test', 'a', '(', '漢字'])} {self.words(2)}"[:40],
        }
        return said | ({"channel": self.r.choice(CHANNELS)} if kind == "channel" else {})


def cases(seed: int, count: int) -> str:
    """Bots, and twelve things that happen to each."""
    maker = Maker(seed)
    made: list[Any] = []
    while len(made) < count:
        design = {"bot": 1, "rules": [maker.rule() for _ in range(maker.r.randint(1, 5))]}
        try:
            parse(design)
        except BotError:
            continue
        made.append([design, [maker.event() for _ in range(12)]])
    return json.dumps(made)


async def play(text: str, start: float) -> str:
    """One fingerprint a bot, of all it found missing, wrote to its file, said and kept."""
    prints = []
    for data, events in json.loads(text):
        design = parse(data)
        file = to_file(design, NODE)
        opened, name = from_file(file)
        seen: list[Any] = [[vars(p) for p in problems(design, NODE)], file, opened.data, name]
        trying = Try(design, NODE)
        trying.world.now = start
        trying.engine.swap(design)
        for event in events:
            try:
                seen.append(await trying.say(design, NODE, set(CHANNELS), event))
            except ValueError as err:
                seen.append(str(err))
        whole = json.dumps(seen, sort_keys=True)
        prints.append(hashlib.sha256(whole.encode()).hexdigest()[:16])
    return json.dumps(prints)
