"""Item 41: a bot is its own node, and a fault in it stops it alone (AC5, AC7 to AC10)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from openhop_core.companion.contact_store import ContactProxy
from openhop_core.companion.models import Contact
from openhop_core.protocol.packet_builder import PacketBuilder

from banshee_v import bot_role
from banshee_v.app_role import AppHost
from banshee_v.app_server import hashtag_key
from banshee_v.bot_blocks import BotError, parse
from banshee_v.bot_role import BotRole, clock_set, read_bot, write_bot
from banshee_v.budget import AirtimeBudget
from banshee_v.roles import RoleManager
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_app_role import FRIEND, RADIO, SEEDS, key_of, until
from test_bot_blocks import design, rule
from test_roles import LORA, EchoRole

ADD = {"block": "add", "list": "L"}
COUNT = {"block": "count", "counter": "C", "by": 1}
PING = {"block": "channel", "channel": "#test", "word": "ping"}


class Bots:
    """Two bots and an ordinary role on one pretend radio."""

    def __init__(self, folder: Path, designs: dict[str, Any], share: float, total: float) -> None:
        self.folder, self.radio, self.host = folder, FakeRadio(), AppHost()
        self.roles = {}
        for name, made in designs.items():
            path = folder / f"{name}.bot.json"
            if isinstance(made, str):
                path.write_text(made, encoding="utf-8")
            elif made is not None:
                write_bot(path, parse(made))
            self.roles[name] = BotRole(
                seed=SEEDS[name],
                node_name=f"{name} node",
                state_file=folder / f"{name}.json",
                bot_file=path,
                radio_config=RADIO,
                advert_interval_hours=0,
                host=self.host,
            )
        budget = AirtimeBudget(
            total_fraction=total, window_s=3600, shares={"bot": share, "two": share, "other": 0.01}
        )
        self.switch = RadioSwitch(self.radio, budget, LORA)
        self.other = EchoRole()
        self.manager = RoleManager(
            self.switch, {**self.roles, "other": self.other}, stale_after_s=600
        )

    def status(self, name: str = "bot") -> dict[str, Any]:
        return self.roles[name].bot_status()

    def saved(self, name: str = "bot") -> dict[str, Any]:
        kept: dict[str, Any] = json.loads((self.folder / f"{name}.bot.json").read_text("utf-8"))
        return kept

    def advert(self) -> None:
        packet = PacketBuilder.create_advert(
            local_identity=FRIEND, name="Friend", flags=0x81, route_type="direct"
        )
        self.radio.hear(packet.write_to())

    async def meet(self) -> None:
        self.advert()
        running = [r for name, r in self.roles.items() if self.manager.running(name)]
        await until(lambda: all(role.contacts() for role in running))

    def text(self, text: str, to: str = "bot") -> None:
        contact = ContactProxy(Contact(public_key=key_of(to), name=to, out_path_len=0))
        packet, _ = PacketBuilder.create_text_message(
            contact=contact, local_identity=FRIEND, message=text, message_type="direct"
        )
        self.radio.hear(packet.write_to())

    def say(self, text: str, name: str = "Ann") -> None:
        channels = [{"name": "#test", "secret": hashtag_key("#test")}]
        packet = PacketBuilder.create_group_datagram(
            "#test", FRIEND, text, sender_name=name, channels_config=channels
        )
        self.radio.hear(packet.write_to())


def run(
    folder: Path,
    designs: dict[str, Any],
    body: Callable[[Bots], Awaitable[None]],
    share: float = 0.02,
    total: float = 0.1,
) -> None:
    async def main() -> None:
        b = Bots(folder, designs, share, total)
        await b.switch.start()
        await b.manager.start_all()
        await until(lambda: b.other.started)
        await asyncio.sleep(0.1)
        await body(b)
        await b.manager.stop_all()
        await b.switch.stop()

    asyncio.run(main())


def test_ac5_a_bot_is_its_own_node_and_answers(tmp_path: Path) -> None:
    async def body(b: Bots) -> None:
        await b.meet()
        b.text("hello")
        await until(lambda: b.status()["sent_today"] == 1)
        b.say("ping")
        await until(lambda: b.status()["sent_today"] == 2)
        assert b.status("two")["runs_today"] == 0
        assert b.roles["bot"].listening is None and b.roles["bot"].activity() is None
        assert b.roles["bot"].channels() == ["#test"]
        assert b.status()["missing_channels"] == [] and b.status()["problem"] is None

    run(tmp_path, {"bot": design(rule(), rule(PING)), "two": design(rule())}, body)


def test_ac5_a_node_heard_is_met(tmp_path: Path) -> None:
    async def body(b: Bots) -> None:
        await b.meet()
        await until(lambda: b.status()["sent_today"] == 1)

    run(tmp_path, {"bot": design(rule({"block": "heard"}))}, body)


def test_ac7_a_bot_out_of_airtime_sends_nothing(tmp_path: Path) -> None:
    async def body(b: Bots) -> None:
        await b.meet()
        b.radio.sent.clear()
        b.text("hello")
        await until(lambda: b.status()["refused_today"] == 1)
        assert b.status()["sent_today"] == 0

    run(tmp_path, {"bot": design(rule())}, body, share=0.000001, total=0.010002)  # None to spare.


def test_ac7_bots_here_never_answer_each_other(tmp_path: Path) -> None:
    async def body(b: Bots) -> None:
        b.say("ping")
        await until(lambda: all(b.status(n)["sent_today"] == 1 for n in ("bot", "two")))
        b.say("ping again", name="two node")
        b.say("ping again", name="bot node")
        await asyncio.sleep(0.3)
        assert [b.status(n)["runs_today"] for n in ("bot", "two")] == [1, 1]

    both = design(rule(PING, [{"block": "reply", "text": ["ping"]}]))
    run(tmp_path, {"bot": both, "two": both}, body)


@pytest.mark.parametrize(
    ("file", "says"),
    [
        ("{", "damaged"),
        ("[" * 100_000, "damaged"),
        ("[]", "another version"),
        ('{"version": 2}', "another version"),
        ('{"version": 1, "design": {"bot": 9}}', "newer banshee-v"),
        (
            '{"version": 1, "design": {"bot": 1, "rules": [{"when": {"block": "sh"}, "do": []}]}}',
            "unknown block",
        ),
        (json.dumps({"version": 1, "design": design(rule()), "memory": 5}), "damaged"),
        (json.dumps({"version": 1, "design": design(rule()), "x": "x" * 1_100_000}), "too big"),
        (None, "missing"),
        (design(rule(do=[])), "not finished"),
    ],
)
def test_ac9_a_bot_that_cannot_run_stops_alone_and_says_why(
    tmp_path: Path, file: Any, says: str
) -> None:
    async def body(b: Bots) -> None:
        await until(lambda: b.status()["problem"])
        assert says in b.status()["problem"]
        states = {name: role["state"] for name, role in b.manager.health().items()}
        assert states == {"bot": "crashed", "two": "running", "other": "running"}
        await b.meet()
        b.text("hello", "two")
        await until(lambda: b.status("two")["sent_today"] == 1)

    run(tmp_path, {"bot": file, "two": design(rule())}, body)


def test_ac9_a_fault_while_running_logs_nothing_said(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any, **__: Any) -> Any:
        raise LookupError("private words")

    async def body(b: Bots) -> None:
        await b.meet()
        monkeypatch.setattr(b.roles["bot"], "send_text", broken)
        b.text("private words")
        await until(lambda: b.status()["problem"])
        assert b.status()["problem"] == "a fault in the bot (LookupError)"
        assert b.manager.running("other") and not b.manager.running("bot")
        assert b.host.bots == {}

    with caplog.at_level(logging.DEBUG, logger="banshee_v"):
        run(tmp_path, {"bot": design(rule())}, body)
    assert "private words" not in caplog.text


def test_ac10_lists_and_counters_survive_and_no_message_is_kept(tmp_path: Path) -> None:
    made = {"bot": design(rule(do=[ADD, COUNT]))}

    async def first(b: Bots) -> None:
        await b.meet()
        b.text("private words")
        await until(lambda: b.status()["runs_today"] == 1)

    async def second(b: Bots) -> None:
        await b.meet()
        b.text("private words 2")
        await until(lambda: b.status()["runs_today"] == 1)

    run(tmp_path, made, first)
    made_memory = json.loads((tmp_path / "bot.bot.json").read_text("utf-8"))["memory"]
    assert made_memory["counters"] == {"C": 1}
    assert made_memory["lists"]["L"] == [[FRIEND.get_public_key().hex(), "Friend"]]
    # The same file again, as after a restart.
    run(tmp_path, {"bot": (tmp_path / "bot.bot.json").read_text("utf-8")}, second)
    path = tmp_path / "bot.bot.json"
    assert read_bot(path)[1].counters == {"C": 2}
    for file in tmp_path.iterdir():
        assert b"private words" not in file.read_bytes()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_ac10_a_busy_bot_saves_now_and_then(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bot_role, "SAVE_DELAY_S", 0.05)

    async def body(b: Bots) -> None:
        await b.meet()
        b.text("x")
        await until(lambda: b.saved()["memory"]["counters"] == {"C": 1})

    run(tmp_path, {"bot": design(rule(do=[COUNT]))}, body)


def test_saving_keeps_blocks_changed_meanwhile(tmp_path: Path) -> None:
    path, newer = tmp_path / "a.bot.json", design(rule(do=[COUNT]))
    write_bot(path, parse(newer))
    bot_role.save_memory(path, {"lists": {}, "counters": {"C": 3}, "heard": {}})
    made, memory = read_bot(path)
    assert made.data == newer and memory.counters == {"C": 3}


def test_open_channels_come_and_go_with_its_blocks_but_private_ones_stay(tmp_path: Path) -> None:
    post = {"block": "post", "channel": "Ours", "text": ["x"]}
    public = {"block": "channel", "channel": "Public", "word": "x"}

    async def body(b: Bots) -> None:
        bot = b.roles["bot"]
        assert sorted(bot.channels()) == ["#test", "Public"]
        assert bot.public_channels() == {"Public"}
        assert b.status()["missing_channels"] == ["Ours"]
        bot.join("Ours", b"\x09" * 16)
        assert b.status()["missing_channels"] == []
        write_bot(b.folder / "bot.bot.json", parse(design(rule(do=[post]))))
        await b.manager.restart("bot")
        await until(lambda: bot.channels() == ["Ours"])

    run(tmp_path, {"bot": design(rule(PING), rule(public), rule(do=[post]))}, body)


def test_the_clock_is_set_only_when_the_host_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bot_role, "TIME_KEPT", tmp_path / "timesync")
    assert clock_set(time.time()) and not clock_set(0)
    (tmp_path / "timesync").mkdir()
    assert not clock_set(time.time())
    (tmp_path / "timesync" / "synchronized").touch()
    assert clock_set(time.time())


def test_a_bot_file_is_refused_as_ours_to_explain(tmp_path: Path) -> None:
    with pytest.raises(BotError, match="missing"):
        read_bot(tmp_path / "none.bot.json")
