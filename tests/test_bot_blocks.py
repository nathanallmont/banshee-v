"""Item 41: a bot is data made of our blocks; anything else is refused (Bot Studio AC3, AC8)."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from banshee_v.bot_blocks import MAX_DESIGN_BYTES, BotError, parse, problems

KEY = "ab" * 32


def design(*rules: dict[str, Any]) -> dict[str, Any]:
    return {"bot": 1, "rules": list(rules)}


def rule(when: Any = None, do: Any = None, **more: Any) -> dict[str, Any]:
    return {
        "when": when or {"block": "message"},
        "do": do if do is not None else [{"block": "reply", "text": ["Hi"]}],
        **more,
    }


FULL = design(
    rule(
        {"block": "message"},
        [
            {"block": "reply", "text": ["Hi ", {"fill": "name"}, ": ", {"fill": "signal"}]},
            {"block": "add", "list": "Testers"},
            {"block": "count", "counter": "Visits", "by": 1},
            {"block": "wait", "seconds": 5},
            {"block": "send", "who": KEY, "name": "Sam", "text": ["Someone called"]},
        ],
        **{
            "if": [
                {"block": "text", "how": "starts", "text": "test"},
                {"block": "from", "who": KEY, "name": "Sam"},
                {"block": "hours", "from": "08:00", "to": "20:00", "days": [0, 1, 6]},
                {"block": "listed", "list": "Testers", "has": False},
            ],
            "otherwise": [{"block": "remove", "list": "Testers"}],
        },
    ),
    rule({"block": "channel", "channel": "#test", "word": "ping"}),
    rule(
        {"block": "time", "at": "10:00", "days": [6]},
        [
            {"block": "post", "channel": "#test", "text": [{"fill": "list", "list": "Testers"}]},
            {"block": "empty", "list": "Testers"},
        ],
    ),
    rule({"block": "every", "minutes": 60}, [{"block": "count", "counter": "Visits", "by": -1}]),
    rule({"block": "heard"}),
)


def test_every_block_is_understood_and_comes_back_the_same() -> None:
    made = parse(FULL)
    assert problems(made, "Bot") == []
    assert parse(json.loads(json.dumps(made.data))).data == FULL


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda d: d.update(bot=2), "newer banshee-v"),
        (lambda d: d.update(bot="1"), "not a bot"),
        (lambda d: d.update(extra=1), "extra"),
        (lambda d: d["rules"][0]["when"].update(block="shell"), "unknown block"),
        (lambda d: d["rules"][0]["do"][0].update(block="run_code"), "unknown block"),
        (lambda d: d["rules"][0]["do"][0].update(url="http://x"), "url"),
        (lambda d: d["rules"][0]["do"][0].update(text="Hi {name}"), "text"),
        (lambda d: d["rules"][0]["do"][0].update(text=[{"fill": "token"}]), "fill-in"),
        (lambda d: d["rules"][0]["do"][3].update(seconds=601), "1 to 600"),
        (lambda d: d["rules"][0]["do"][3].update(seconds=True), "whole number"),
        (lambda d: d["rules"][0]["do"][4].update(who="abcd"), "key"),
        (lambda d: d["rules"][0]["if"][0].update(how="regex"), "how"),
        (lambda d: d["rules"][0]["if"][2].update({"from": "25:00"}), "time"),
        (lambda d: d["rules"][0]["if"][2].update(days=[7]), "days"),
        (lambda d: d["rules"][3]["when"].update(minutes=14), "15 to 1440"),
        (lambda d: d["rules"][1]["when"].update(channel="a\nb"), "channel"),
        (lambda d: d["rules"].append("x"), "rule"),
        (lambda d: d["rules"].extend([rule()] * 16), "20 rules"),
        (lambda d: d["rules"][0].update(do=[{"block": "empty", "list": "A"}] * 21), "20 blocks"),
    ],
)
def test_ac8_anything_else_is_refused_with_the_reason(change: Any, says: str) -> None:
    data = copy.deepcopy(FULL)
    change(data)
    with pytest.raises(BotError, match=says):
        parse(data)


@pytest.mark.parametrize("data", [None, [], "x", 1, {}, {"bot": 1}, {"bot": 1, "rules": {}}])
def test_ac8_a_damaged_bot_is_refused(data: Any) -> None:
    with pytest.raises(BotError):
        parse(data)


def test_ac8_a_bot_that_is_too_big_is_refused() -> None:
    data = design(*[rule(do=[{"block": "reply", "text": ["x" * 400]}] * 3) for _ in range(20)])
    parse(data)
    data = design(*[rule(do=[{"block": "reply", "text": ["é" * 399]}] * 3 * 3) for _ in range(20)])
    assert len(json.dumps(data, ensure_ascii=False).encode()) > MAX_DESIGN_BYTES
    with pytest.raises(BotError, match="64 KB"):
        parse(data)


def test_at_most_ten_lists_and_ten_counters() -> None:
    for block, key in (("add", "list"), ("count", "counter")):
        more = {"by": 1} if block == "count" else {}
        made = [rule(do=[{"block": block, key: f"L{n}", **more}]) for n in range(11)]
        parse(design(*made[:10]))
        with pytest.raises(BotError, match="at most 10"):
            parse(design(*made))


@pytest.mark.parametrize(
    ("bad", "where", "says"),
    [
        (rule(do=[]), "rules.0.do", "Do"),
        (rule({"block": "channel", "channel": "", "word": "x"}), "rules.0.when", "channel"),
        (rule({"block": "channel", "channel": "#a", "word": ""}), "rules.0.when", "word"),
        (rule(do=[{"block": "reply", "text": [" "]}]), "rules.0.do.0", "say"),
        (rule(do=[{"block": "send", "who": "", "name": "", "text": ["x"]}]), "rules.0.do.0", "who"),
        (rule(do=[{"block": "add", "list": ""}]), "rules.0.do.0", "list"),
        (rule(**{"if": [{"block": "text", "how": "is", "text": ""}]}), "rules.0.if.0", "look for"),
        (rule({"block": "every", "minutes": 60}), "rules.0.do.0", "nobody"),
        (
            rule(
                {"block": "every", "minutes": 60},
                [{"block": "post", "channel": "#a", "text": [{"fill": "name"}]}],
            ),
            "rules.0.do.0",
            "nobody",
        ),
        (
            rule({"block": "heard"}, [{"block": "reply", "text": [{"fill": "message"}]}]),
            "rules.0.do.0",
            "no message",
        ),
        (rule(do=[{"block": "reply", "text": ["x" * 161]}]), "rules.0.do.0", "160"),
        (
            rule(do=[{"block": "post", "channel": "#a", "text": ["x" * 156]}]),
            "rules.0.do.0",
            "155",
        ),
        (rule(do=[{"block": "reply", "text": ["x"]}] * 4), "rules.0.do", "3 messages"),
    ],
)
def test_ac3_a_blank_or_impossible_block_is_named_in_plain_words(
    bad: dict[str, Any], where: str, says: str
) -> None:
    found = problems(parse(design(bad)), "Bot")
    assert [(p.where, says in p.says) for p in found] == [(where, True)]


def test_ac3_an_empty_bot_is_not_ready() -> None:
    assert problems(parse(design()), "Bot")[0].says == "Add a When block to start."
