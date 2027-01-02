"""Item 41, AC12: a bot as a file to pass around. It is its blocks and its name, nothing more."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from typing import Any

from banshee_v.bot_blocks import BotError, Design, check_name, is_open, parse

MAX_FILE_BYTES = 256 * 1024  # The biggest bot, spread out to be readable.
NOT_A_BOT = "this is not a bot made with Bot Studio"


def _without_private(data: Mapping[str, Any]) -> Design:
    """The people and private channels left blank, for whoever opens it to choose."""
    design = Design(copy.deepcopy(dict(data)))
    for _, block in design.blocks():
        if "who" in block:
            block["who"] = block["name"] = ""
        if "channel" in block and not is_open(block["channel"]):
            block["channel"] = ""
    return design


def file_name(name: str) -> str:
    return f"{'-'.join(re.findall(r'[a-z0-9]+', name.lower())) or 'my-bot'}.json"


def to_file(design: Design, name: str) -> str:
    kept = _without_private(design.data).data
    made = {"bot": kept["bot"], "name": name, "rules": kept["rules"]}
    return json.dumps(made, ensure_ascii=False, indent=1) + "\n"


def from_file(text: str) -> tuple[Design, str]:
    """Its blocks and name. The file may be a stranger's, so nobody it names is kept."""
    if len(text.encode("utf-8", "replace")) > MAX_FILE_BYTES:
        raise BotError("that file is too big to be a bot")
    try:
        data = json.loads(text.removeprefix("\ufeff"))
    except (ValueError, RecursionError):
        raise BotError(NOT_A_BOT) from None
    if not isinstance(data, dict):
        raise BotError(NOT_A_BOT)
    name = data.pop("name", "")
    design = parse(data)
    check_name(name, "the bot's name")
    return _without_private(design.data), name
