"""Item 41 AC14: the bots Bot Studio starts people off with."""

from __future__ import annotations

from typing import Any


def _reply(*text: Any) -> dict[str, Any]:
    return {"block": "reply", "text": list(text)}


def _says(how: str, text: str) -> list[dict[str, Any]]:
    return [{"block": "text", "how": how, "text": text}]


NAME = {"fill": "name"}
MESSAGE = {"block": "message"}
MIDNIGHT = {"block": "time", "at": "00:00", "days": []}


def _rule(when: dict[str, Any], do: list[dict[str, Any]], *ifs: dict[str, Any]) -> dict[str, Any]:
    return {"when": dict(when), **({"if": list(ifs)} if ifs else {}), "do": do}


def _listed(name: str) -> dict[str, Any]:
    return {"fill": "list", "list": name}


TEMPLATES: list[dict[str, Any]] = [
    {
        "name": "Range test",
        "about": "Answers “test” with how well it heard you",
        "rules": [
            _rule(
                MESSAGE,
                [_reply("Hi ", NAME, ", I heard you at ", {"fill": "signal"}, " 👍")],
                *_says("is", "test"),
            ),
            _rule(MESSAGE, [_reply("Send me test and I'll tell you how well I hear you.")]),
        ],
    },
    {
        "name": "Help desk",
        "about": "Set answers to set words, and the list of words for anything else",
        "rules": [
            _rule(MESSAGE, [_reply("")], *_says("is", "hours")),
            _rule(MESSAGE, [_reply("")], *_says("is", "where")),
            _rule(MESSAGE, [_reply("Hi ", NAME, ". Send me one of these words: hours, where")]),
        ],
    },
    {
        "name": "Roll call",
        "about": "People send “here”; “list” reads out who has",
        "rules": [
            _rule(
                MESSAGE,
                [
                    {"block": "add", "list": "Here"},
                    _reply("Thanks ", NAME, ", you're on the list."),
                ],
                *_says("is", "here"),
            ),
            _rule(MESSAGE, [_reply("Here today: ", _listed("Here"))], *_says("is", "list")),
            _rule(MESSAGE, [_reply("Send here to be counted, or list to see who is.")]),
            _rule(MIDNIGHT, [{"block": "empty", "list": "Here"}]),
        ],
    },
    {
        "name": "Reminder",
        "about": "Posts to a channel at set times",
        "rules": [
            _rule(
                {"block": "time", "at": "19:00", "days": []},
                [{"block": "post", "channel": "", "text": [""]}],
            )
        ],
    },
    {
        "name": "Away",
        "about": "Tells people you're away, once a day each",
        "rules": [
            _rule(
                MESSAGE,
                [
                    {"block": "add", "list": "Told"},
                    _reply("Hi ", NAME, ", I'm away just now. I'll answer when I'm back."),
                ],
                {"block": "listed", "list": "Told", "has": False},
            ),
            _rule(MIDNIGHT, [{"block": "empty", "list": "Told"}]),
        ],
    },
]
