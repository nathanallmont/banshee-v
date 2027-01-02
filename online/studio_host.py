"""Item 42: what Bot Studio asks for when no banshee-v is behind it. Runs in the visitor's browser.

It answers as web/bot_routes.py does, with the same engine. Nothing here reaches a network.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from banshee_v.bot_blocks import Design, Problem, is_open, parse, problems, sentence
from banshee_v.bot_file import file_name, from_file, to_file
from banshee_v.bot_try import Try

NOBODY_YET = "0" * 64
PERSON_LATER = "You'll pick the real person in banshee-v."
CHANNEL_LATER = "A private channel: you'll pick it again in banshee-v."


def _stand_ins(design: Design) -> Design:
    """AC5: a person not named yet is somebody, so the bot can still be tried."""
    filled = Design(copy.deepcopy(dict(design.data)))
    for _, block in filled.blocks():
        if "who" in block and not (block["who"] and block["name"]):
            block["who"], block["name"] = NOBODY_YET, "someone"
    return filled


def _later(design: Design) -> dict[str, str]:
    """AC5: the blocks whose person or private channel is chosen in banshee-v."""
    found = {}
    for where, block in design.blocks():
        if "who" in block:
            found[where] = PERSON_LATER
        elif block.get("channel") and not is_open(block["channel"]):
            found[where] = CHANNEL_LATER
    return found


class StudioHost:
    """One visitor's studio."""

    def __init__(self) -> None:
        self._trying: Try | None = None

    def check(self, body: dict[str, Any]) -> dict[str, Any]:
        design = parse(body["design"])
        found: list[Problem] = problems(_stand_ins(design), body["node_name"])
        missing = {p.where for p in found}
        later = [
            {"where": where, "says": says, "later": True}
            for where, says in _later(design).items()
            if where not in missing
        ]
        return {"problems": [vars(p) for p in found] + later}

    def file(self, body: dict[str, Any]) -> dict[str, Any]:
        name = body["node_name"].strip()
        return {"file": file_name(name), "text": to_file(parse(body["design"]), name)}

    def open(self, body: dict[str, Any]) -> dict[str, Any]:
        design, name = from_file(body["text"])
        return {"design": design.data, "name": name}

    async def try_it(self, body: dict[str, Any]) -> dict[str, Any]:
        design, name = _stand_ins(parse(body["design"])), body["node_name"]
        if self._trying is None:
            self._trying = Try(design, name)
        said = await self._trying.say(design, name, design.named("channel"), body["event"])
        return {"chat": "here", **said}

    async def answer(self, what: str, text: str) -> str:
        """JSON in, JSON out; a refusal is a plain message."""
        try:
            body = json.loads(text)
            if what == "try":
                found = await self.try_it(body)
            else:
                found = {"check": self.check, "file": self.file, "open": self.open}[what](body)
            return json.dumps({"ok": True, **found})
        except (ValueError, RecursionError) as err:
            return json.dumps({"ok": False, "message": sentence(err)})
