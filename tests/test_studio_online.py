"""Item 42: Bot Studio on a page with no banshee-v behind it, and the files a website serves."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import same
import studio_build as online
from studio_host import CHANNEL_LATER, PERSON_LATER, StudioHost

from banshee_v.bot_blocks import parse, problems
from banshee_v.bot_file import from_file
from test_bot_blocks import design, rule

SAM = "ab" * 32


def ask(host: StudioHost, what: str, **body: Any) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(asyncio.run(host.answer(what, json.dumps(body))))
    return found


def asked(*blocks: dict[str, Any], **more: Any) -> Any:
    """A bot with one rule: someone messages it, and it does these."""
    return design(rule(do=list(blocks), **more))


def check(made: Any) -> dict[str, tuple[str, bool]]:
    found = ask(StudioHost(), "check", design=made, node_name="Bot", name="")["problems"]
    return {p["where"]: (p["says"], p.get("later", False)) for p in found}


def test_people_and_private_channels_are_left_for_banshee_v() -> None:
    made = asked(
        {"block": "send", "who": "", "name": "", "text": ["Hi"]},
        {"block": "post", "channel": "Crew", "text": ["Hi"]},
        {"block": "post", "channel": "#open", "text": ["Hi"]},
        **{"if": [{"block": "from", "who": SAM, "name": "Sam"}]},
    )
    assert check(made) == {
        "rules.0.if.0": (PERSON_LATER, True),
        "rules.0.do.0": (PERSON_LATER, True),
        "rules.0.do.1": (CHANNEL_LATER, True),
    }


def test_what_is_really_missing_is_still_said() -> None:
    made = asked(
        {"block": "send", "who": "", "name": "", "text": []},
        {"block": "post", "channel": "", "text": ["Hi"]},
    )
    assert check(made) == {
        "rules.0.do.0": ("Type what to say.", False),
        "rules.0.do.1": ("Choose a channel.", False),
    }


def test_it_is_tried_as_it_stands_and_remembers_the_chat() -> None:
    host = StudioHost()
    made = asked(
        {"block": "add", "list": "Here"},
        {"block": "send", "who": "", "name": "", "text": ["Look"]},
        {"block": "post", "channel": "Crew", "text": ["Hi"]},
    )
    for name in ("Sam", "Zoë"):
        event = {"kind": "message", "name": name, "text": "hello"}
        said = ask(host, "try", chat="", design=made, node_name="Bot", event=event)
    assert said["ok"] and said["lists"] == {"Here": ["Sam", "Zoë"]}
    assert [s.get("text") for s in said["runs"][0]["steps"]][1:] == ["Look", "Hi"]


def test_a_saved_bot_opens_in_banshee_v_without_anyone_in_it() -> None:
    made = asked({"block": "send", "who": SAM, "name": "Sam", "text": ["Hi"]})
    saved = ask(StudioHost(), "file", design=made, node_name=" My Bot ")
    assert saved["file"] == "my-bot.json" and "Sam" not in saved["text"]
    opened, name = from_file(saved["text"])
    assert name == "My Bot" and problems(opened, name)[0].says == "Choose who to message."
    assert ask(StudioHost(), "open", text=saved["text"])["design"] == opened.data


@pytest.mark.parametrize("text", ["", "[]", '{"bot":1}', "[" * 100_000])
def test_a_strange_file_is_refused_in_words(text: str) -> None:
    answer = ask(StudioHost(), "open", text=text)
    assert answer["ok"] is False and answer["message"].endswith(".")


def test_the_engine_needs_nothing_that_is_not_packed() -> None:
    package = online.ROOT / "src" / "banshee_v"
    files = [package / f"{name}.py" for name in online.ENGINE]
    for file in (*files, online.ROOT / "online" / "studio_host.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("banshee_v"):
                assert (node.module or "").removeprefix("banshee_v.") in online.ENGINE, file.name


def test_a_changed_pyodide_is_refused() -> None:
    with pytest.raises(SystemExit, match="does not match its checksum"):
        online.check_pyodide(b"not Pyodide")


def test_different_answers_stop_the_build() -> None:
    online.compare([["a", "b"]], [["a", "b"]])
    with pytest.raises(SystemExit, match="1 bots answered differently, first bot 1"):
        online.compare([["a", "b"]], [["a", "c"]])


def test_the_random_bots_are_the_same_every_time_and_show_a_change() -> None:
    text = same.cases(3, 20)
    assert text == same.cases(3, 20)
    played = asyncio.run(same.play(text, 1_800_000_000))
    assert played == asyncio.run(same.play(text, 1_800_000_000))
    assert played != asyncio.run(same.play(text, 1_806_000_000))
    assert all(parse(made) for made, _ in json.loads(text))


def test_every_file_is_in_the_checksums(tmp_path: Path) -> None:
    work, to = tmp_path / "work", tmp_path / "site"
    (work / "pyodide").mkdir(parents=True)
    for name in ("engine.zip", "python.zip", *(f"pyodide/{n}" for n in online.SERVED)):
        (work / name).write_bytes(name.encode())
    version = online.write(work, to, page=True)
    sums = dict(
        line.split("  ")[::-1] for line in (to / "SHA256SUMS.txt").read_text("utf-8").splitlines()
    )
    made = {f.relative_to(to).as_posix(): f for f in to.rglob("*") if f.is_file()}
    assert made.keys() - sums.keys() == {"SHA256SUMS.txt"}
    assert all(hashlib.sha256(made[n].read_bytes()).hexdigest() == s for n, s in sums.items())
    assert f"studio.js?v={version}" in (to / "body.html").read_text("utf-8")
    (work / "engine.zip").write_bytes(b"changed")
    assert online.write(work, to, page=False) != version


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_each_question_goes_to_the_engine_once_and_gets_its_own_answer() -> None:
    script = Path(__file__).with_name("studio_online.mjs")
    done = subprocess.run(  # noqa: S603
        [str(shutil.which("node")), str(script)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert json.loads(done.stdout) == {
        "asked": ["check", "names", "file"],
        "answers": [["check", "check"], ["names", "names"], ["file", "file"]],
    }
