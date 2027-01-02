"""Item 41: the blocks a Bot Studio bot is made of, and what is still missing from one.

A bot is data, never code: rules of a When, its Ifs, its Dos and an Otherwise. parse refuses
whatever is not one of these blocks, so a bot from a stranger can do no more than they can.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

VERSION = 1
MAX_DESIGN_BYTES = 64 * 1024
MAX_RULES = 20
MAX_BLOCKS = 20  # In one rule's Do or Otherwise, so in one run.
MAX_SENDS = 3
MAX_IFS = 10
MAX_NAMED = 10  # Lists, and counters, in one bot.
MAX_TEXT_BYTES = 160  # MeshCore's own limit on a message.
MAX_TYPED = 400  # Characters typed into one text, before its fill-ins.
MAX_PARTS = 20
MAX_NAME_BYTES = 32
MIN_EVERY = 15

SENDS = frozenset({"reply", "post", "send"})
# Who and what each When gives the blocks after it.
HAS_PERSON = frozenset({"message", "channel", "heard"})
HAS_TEXT = frozenset({"message", "channel"})
FILLS = ("name", "message", "rest", "signal", "time", "date", "list", "counter")
NEEDS_TEXT = frozenset({"message", "rest", "signal"})

Block = Mapping[str, Any]
Check = Callable[[Any, str], None]


class BotError(ValueError):
    """Not a bot banshee-v can run; the message says why."""


def sentence(err: Exception) -> str:
    """A refusal as the studio shows it."""
    text = str(err).rstrip(".") or "that did not work"
    return f"{text[0].upper()}{text[1:]}."


@dataclass(frozen=True)
class Problem:
    """A block that cannot go live yet: where it is, and what to do about it."""

    where: str
    says: str


@dataclass(frozen=True)
class Design:
    """A bot's rules, checked."""

    data: Mapping[str, Any]

    @property
    def rules(self) -> list[dict[str, Any]]:
        return list(self.data["rules"])

    def blocks(self) -> Iterator[tuple[str, dict[str, Any]]]:
        """Every block, with its place."""
        for n, rule in enumerate(self.rules):
            yield f"rules.{n}.when", rule["when"]
            for part in ("if", "do", "otherwise"):
                for m, block in enumerate(rule.get(part, [])):
                    yield f"rules.{n}.{part}.{m}", block

    def named(self, kind: str) -> set[str]:
        """The lists, counters or channels its blocks and fill-ins use."""
        found = set()
        for _, block in self.blocks():
            for holder in (block, *_fills(block)):
                if holder.get(kind):
                    found.add(str(holder[kind]))
        return found


def _fills(block: Block) -> list[dict[str, Any]]:
    text = block.get("text")
    return [part for part in text if isinstance(part, dict)] if isinstance(text, list) else []


def is_open(name: str) -> bool:
    """A channel anyone can join by its name alone."""
    return name.startswith("#") or name == "Public"


# What one field of a block may hold.


def _whole(low: int, high: int) -> Check:
    def check(value: Any, where: str) -> None:
        if isinstance(value, bool) or not isinstance(value, int):
            raise BotError(f"{where} must be a whole number")
        if not low <= value <= high:
            raise BotError(f"{where} must be {low} to {high}")

    return check


def check_name(value: Any, where: str) -> None:
    """A list's, counter's, channel's or person's name; blank is still to be filled in."""
    if (
        not isinstance(value, str)
        or len(value.encode("utf-8", "replace")) > MAX_NAME_BYTES
        or any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF for ch in value)
        or value != value.strip()
    ):
        raise BotError(f"{where} must be a name of at most {MAX_NAME_BYTES} bytes")


def _typed(value: Any, where: str) -> None:
    if not isinstance(value, str) or len(value) > MAX_TYPED or not _encodes(value):
        raise BotError(f"{where} must be text of at most {MAX_TYPED} characters")


def _encodes(text: str) -> bool:
    return not any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _key(value: Any, where: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9a-f]{64})?", value):
        raise BotError(f"{where} must be a node's key")


def _one_of(*allowed: str) -> Check:
    def check(value: Any, where: str) -> None:
        if not isinstance(value, str) or value not in allowed:
            raise BotError(f"{where} must be one of {', '.join(allowed)}")

    return check


def _clock(value: Any, where: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value, re.A):
        raise BotError(f"{where} must be a time such as 09:30")


def _days(value: Any, where: str) -> None:
    """Monday is 0; none chosen means every day."""
    if (
        not isinstance(value, list)
        or len(value) > 7
        or not all(type(day) is int and 0 <= day <= 6 for day in value)
    ):
        raise BotError(f"{where} must be days from 0, Monday, to 6, Sunday")


def _yes_no(value: Any, where: str) -> None:
    if not isinstance(value, bool):
        raise BotError(f"{where} must be true or false")


def _text(value: Any, where: str) -> None:
    """Words typed in, and fill-ins kept apart from them, so neither passes for the other."""
    if not isinstance(value, list) or len(value) > MAX_PARTS:
        raise BotError(f"{where} must be a list of at most {MAX_PARTS} parts of text")
    for part in value:
        if isinstance(part, str):
            continue
        if not isinstance(part, dict) or part.get("fill") not in FILLS:
            raise BotError(f"{where} has an unknown fill-in")
        kind = str(part["fill"])
        _fields(part, where, {kind: check_name} if kind in ("list", "counter") else {}, "fill")
    _typed("".join(part for part in value if isinstance(part, str)), where)


WHENS: dict[str, dict[str, Check]] = {
    "message": {},
    "channel": {"channel": check_name, "word": _typed},
    "time": {"at": _clock, "days": _days},
    "every": {"minutes": _whole(MIN_EVERY, 1440)},
    "heard": {},
}
IFS: dict[str, dict[str, Check]] = {
    "text": {"how": _one_of("contains", "starts", "is"), "text": _typed},
    "from": {"who": _key, "name": check_name},
    "hours": {"from": _clock, "to": _clock, "days": _days},
    "listed": {"list": check_name, "has": _yes_no},
}
DOS: dict[str, dict[str, Check]] = {
    "reply": {"text": _text},
    "post": {"channel": check_name, "text": _text},
    "send": {"who": _key, "name": check_name, "text": _text},
    "add": {"list": check_name},
    "remove": {"list": check_name},
    "empty": {"list": check_name},
    "count": {"counter": check_name, "by": _whole(-1000, 1000)},
    "wait": {"seconds": _whole(1, 600)},
}


def _fields(block: Block, where: str, fields: Mapping[str, Check], tag: str) -> None:
    if extra := sorted(str(key) for key in block.keys() - fields.keys() - {tag}):
        raise BotError(f"{where} has something unknown in it: {extra[0][:40]}")
    for key, check in fields.items():
        if key not in block:
            raise BotError(f"{where} has no {key}")
        check(block[key], f"{where} {key}")


def _block(block: Any, where: str, kinds: Mapping[str, Mapping[str, Check]]) -> None:
    if not isinstance(block, dict):
        raise BotError(f"{where} is not a block")
    kind = block.get("block")
    if not isinstance(kind, str) or kind not in kinds:
        raise BotError(f"{where} is an unknown block")
    _fields(block, where, kinds[kind], "block")


def parse(data: Any) -> Design:
    """A bot's rules from a file or the screen; BotError if any of it is not ours."""
    if not isinstance(data, dict) or type(data.get("bot")) is not int:
        raise BotError("this is not a bot made with Bot Studio")
    if data["bot"] != VERSION:
        raise BotError(f"this bot needs a newer banshee-v (bot version {data['bot']})")
    if extra := sorted(str(key) for key in data.keys() - {"bot", "rules"}):
        raise BotError(f"the bot has something unknown in it: {extra[0][:40]}")
    rules = data.get("rules")
    if not isinstance(rules, list):
        raise BotError("the bot has no rules")
    if len(rules) > MAX_RULES:
        raise BotError(f"a bot has at most {MAX_RULES} rules")
    for n, rule in enumerate(rules, 1):
        _rule(rule, f"rule {n}")
    design = Design(data)
    for kind in ("list", "counter"):
        if len(design.named(kind)) > MAX_NAMED:
            raise BotError(f"a bot has at most {MAX_NAMED} {kind}s")
    if len(json.dumps(data, ensure_ascii=False).encode()) > MAX_DESIGN_BYTES:
        raise BotError("a bot is at most 64 KB")
    return design


def _rule(rule: Any, where: str) -> None:
    if not isinstance(rule, dict) or not {"when", "do"} <= rule.keys():
        raise BotError(f"{where} is not a rule")
    if extra := sorted(str(key) for key in rule.keys() - {"when", "if", "do", "otherwise"}):
        raise BotError(f"{where} has something unknown in it: {extra[0][:40]}")
    _block(rule["when"], f"{where}'s When", WHENS)
    parts = (("if", "If", IFS, MAX_IFS), ("do", "Do", DOS, MAX_BLOCKS))
    for part, label, kinds, most in (*parts, ("otherwise", "Otherwise", DOS, MAX_BLOCKS)):
        blocks = rule.get(part, [])
        if not isinstance(blocks, list):
            raise BotError(f"{where}'s {label} is not a list of blocks")
        if len(blocks) > most:
            raise BotError(f"{where}'s {label} has more than {most} blocks")
        for block in blocks:
            _block(block, f"{where}'s {label}", kinds)


def room(block: Block, when: Block, node_name: str) -> int:
    """The bytes one message of this block can hold; a channel's starts with the bot's name."""
    on_channel = block["block"] == "post" or (
        block["block"] == "reply" and when["block"] == "channel"
    )
    return MAX_TEXT_BYTES - (len(f"{node_name}: ".encode()) if on_channel else 0)


def problems(design: Design, node_name: str) -> list[Problem]:
    """What still has to be filled in or put right before it can go live (AC3)."""
    if not design.rules:
        return [Problem("rules", "Add a When block to start.")]
    found = []
    for n, rule in enumerate(design.rules):
        place, when = f"rules.{n}", rule["when"]
        if says := _when(when):
            found.append(Problem(f"{place}.when", says))
        if not rule["do"]:
            found.append(Problem(f"{place}.do", "Add a Do block: what should it do?"))
        for m, block in enumerate(rule.get("if", [])):
            if says := _if(block, when):
                found.append(Problem(f"{place}.if.{m}", says))
        for part in ("do", "otherwise"):
            blocks = rule.get(part, [])
            if sum(block["block"] in SENDS for block in blocks) > MAX_SENDS:
                found.append(
                    Problem(f"{place}.{part}", f"Send at most {MAX_SENDS} messages at a time.")
                )
            for m, block in enumerate(blocks):
                if says := _do(block, when, room(block, when, node_name)):
                    found.append(Problem(f"{place}.{part}.{m}", says))
    return found


def _when(when: Block) -> str | None:
    if when["block"] != "channel":
        return None
    if not when["channel"]:
        return "Choose a channel."
    return None if when["word"].strip() else "Type the word to listen for."


NOBODY = "At a set time there is nobody to"


def _if(block: Block, when: Block) -> str | None:
    kind = block["block"]
    if kind == "text":
        if when["block"] not in HAS_TEXT:
            return "There is no message to look at here."
        return None if block["text"].strip() else "Type what to look for."
    if kind in ("from", "listed") and when["block"] not in HAS_PERSON:
        return f"{NOBODY} check."
    if kind == "from" and not (block["who"] and block["name"]):
        return "Choose who."
    if kind == "listed" and not block["list"]:
        return "Name the list."
    return None


def _do(block: Block, when: Block, space: int) -> str | None:
    kind, person = block["block"], when["block"] in HAS_PERSON
    if kind == "reply" and not person:
        return f"{NOBODY} reply to. Post to a channel or message someone instead."
    if kind in ("add", "remove") and not person:
        return f"{NOBODY} put on or take off a list."
    if kind in ("add", "remove", "empty") and not block["list"]:
        return "Name the list."
    if kind == "count" and not block["counter"]:
        return "Name the counter."
    if kind == "post" and not block["channel"]:
        return "Choose a channel."
    if kind == "send" and not block["who"]:
        return "Choose who to message."
    return _words(block["text"], when, space) if kind in SENDS else None


def _words(text: list[Any], when: Block, space: int) -> str | None:
    fills = [part for part in text if isinstance(part, dict)]
    typed = "".join(part for part in text if isinstance(part, str))
    for part in fills:
        if part["fill"] == "name" and when["block"] not in HAS_PERSON:
            return f"{NOBODY} name."
        if part["fill"] in NEEDS_TEXT and when["block"] not in HAS_TEXT:
            return "There is no message to take that from here."
        if part["fill"] in ("list", "counter") and not part[part["fill"]]:
            return f"Name the {part['fill']}."
    if not fills and not typed.strip():
        return "Type what to say."
    if len(typed.encode()) > space:
        return f"Too long: it must fit in {space} bytes."
    return None
