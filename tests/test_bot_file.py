"""Item 41, AC12: a bot saved to a file, and one from a stranger opened."""

from __future__ import annotations

import json
from typing import Any

import pytest

from banshee_v.bot_blocks import MAX_DESIGN_BYTES, BotError, parse, problems
from banshee_v.bot_file import MAX_FILE_BYTES, from_file, to_file
from banshee_v.bot_templates import TEMPLATES
from test_bot_blocks import design, rule

SAM = "ab" * 32
PRIVATE = design(
    rule(
        {"block": "channel", "channel": "Family", "word": "hi"},
        [
            {"block": "post", "channel": "Family", "text": ["Hi"]},
            {"block": "post", "channel": "#test", "text": ["Hi"]},
            {"block": "post", "channel": "Public", "text": ["Hi"]},
            {"block": "send", "who": SAM, "name": "Sam", "text": ["Hi"]},
            {"block": "add", "list": "Here"},
        ],
        **{"if": [{"block": "from", "who": SAM, "name": "Sam"}]},
    )
)


def file(**changes: Any) -> str:
    return json.dumps({**design(rule()), "name": "Greeter", **changes})


def test_ac12_the_file_has_no_people_or_private_channels() -> None:
    before = json.dumps(PRIVATE)
    text = to_file(parse(PRIVATE), "Greeter")
    for secret in (SAM, "Sam", "Family"):
        assert secret not in text
    for kept in ("#test", "Public", "Here", "Greeter"):
        assert kept in text
    assert json.dumps(PRIVATE) == before  # The bot itself is untouched.
    made, name = from_file(text)
    assert name == "Greeter"
    blank = {p.where: p.says for p in problems(made, name)}
    assert blank["rules.0.when"] == blank["rules.0.do.0"] == "Choose a channel."
    assert blank["rules.0.if.0"] == "Choose who."
    assert blank["rules.0.do.3"] == "Choose who to message."


def test_ac12_a_strangers_file_cannot_choose_who_a_bot_talks_to() -> None:
    made, _ = from_file(json.dumps(PRIVATE))
    assert SAM not in json.dumps(made.data) and "Family" not in json.dumps(made.data)


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: str(t["name"]))
def test_a_bot_with_nothing_private_comes_back_the_same(template: dict[str, Any]) -> None:
    made = parse({"bot": 1, "rules": template["rules"]})
    assert from_file(to_file(made, "Näme 🤖")) == (made, "Näme 🤖")


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("", "not a bot"),
        ("not json", "not a bot"),
        ("[1]", "not a bot"),
        ('{"version": 1, "blocks": {}}', "not a bot"),  # banshee-v's own file, with its lists.
        ("[" * 100_000, "not a bot"),
        ('{"bot": ' + "1" * 5000 + "}", "not a bot"),
        (file(bot=2), "newer banshee-v"),
        (file(name=5), "name"),
        (file(name="x" * 33), "name"),
        (file(lists={"a": []}), "unknown"),
        (file(rules=[rule(do=[{"block": "run", "code": "x"}])]), "unknown block"),
        (" " * (MAX_FILE_BYTES + 1), "too big"),
    ],
)
def test_anything_else_is_refused_with_the_reason(text: str, says: str) -> None:
    with pytest.raises(BotError, match=says):
        from_file(text)


def test_the_biggest_bot_still_fits_in_a_file() -> None:
    assert MAX_FILE_BYTES >= 2 * MAX_DESIGN_BYTES


def test_a_file_without_a_name_opens() -> None:
    assert from_file(json.dumps(design(rule())))[1] == ""


def test_a_byte_order_mark_is_no_bar() -> None:
    assert from_file("\ufeff" + file())[1] == "Greeter"
