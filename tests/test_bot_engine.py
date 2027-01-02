"""Item 41: what a bot does with what it hears, inside limits nothing in it can lift (AC7, AC9)."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from banshee_v.bot_blocks import parse
from banshee_v.bot_engine import Answer, Engine, Heard, Memory, cut, tidy
from banshee_v.classes import BULK, CHAT, Class
from test_bot_blocks import design, rule

ANN, BEN = "aa" * 32, "bb" * 32
COUNT = itertools.count(1)
# Saturday 2 January 2027, 09:00 UTC.
START = datetime(2027, 1, 2, 9, 0, tzinfo=UTC).timestamp()


class World:
    """A pretend mesh and clock: sleeping moves the time on at once."""

    node_name = "Bot"

    def __init__(self) -> None:
        self.now = START
        self.steady = 1000.0
        self.set = True
        self.sent: list[tuple[str, str, Class]] = []
        self.answers: list[Answer] = []
        self.channels = {"#test", "#two", "Public"}
        self.bots: set[str] = set()
        self.slept: list[float] = []

    def wall(self) -> float:
        return self.now

    def mono(self) -> float:
        return self.steady

    def local(self, at: float) -> datetime:
        return datetime.fromtimestamp(at, UTC)

    def clock_set(self) -> bool:
        return self.set

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.pass_time(seconds)
        await asyncio.sleep(0)

    def pass_time(self, seconds: float) -> None:
        self.now += seconds
        self.steady += seconds

    async def send(self, text: str, *, to: str | None, channel: str | None, klass: Class) -> Answer:
        answer = self.answers.pop(0) if self.answers else Answer(True)
        if answer.ok:
            self.sent.append((channel or to or "", text, klass))
        return answer

    def has_channel(self, name: str) -> bool:
        return name in self.channels

    def is_public(self, name: str) -> bool:
        return name == "Public"

    def other_bot(self, key: str, name: str) -> bool:
        return (key or name) in self.bots


def dm(text: str, key: str = ANN, name: str = "Ann", at: int = 0, **more: Any) -> Heard:
    at = at or next(COUNT)
    return Heard(
        "message",
        text=text,
        key=key,
        name=name,
        at=at,
        **more,
    )


def said(text: str, channel: str = "#test", name: str = "Ann", at: int = 0) -> Heard:
    at = at or next(COUNT)
    return Heard("channel", text=text, channel=channel, name=name, at=at)


def play(
    rules: list[dict[str, Any]],
    body: Callable[[Engine, World], Awaitable[None]],
    memory: Memory | None = None,
) -> World:
    world = World()

    async def main() -> None:
        engine = Engine(parse(design(*rules)), memory or Memory(), world)
        await body(engine, world)

    asyncio.run(main())
    return world


def reply(*text: Any) -> dict[str, Any]:
    return {"block": "reply", "text": list(text)}


def says(how: str, text: str) -> dict[str, Any]:
    return {"if": [{"block": "text", "how": how, "text": text}]}


def test_the_first_rule_that_fits_runs_and_only_that_one() -> None:
    rules = [
        rule(do=[reply("one")], **says("is", "test")),
        rule(do=[reply("two")], **says("starts", "te")),
        rule(do=[reply("anything else")]),
    ]

    async def body(bot: Engine, w: World) -> None:
        for text in (" TEST ", "tea", "hello"):
            await bot.handle(dm(text, key=text.strip() * 2))

    assert [s[1] for s in play(rules, body).sent] == ["one", "two", "anything else"]


def test_otherwise_runs_when_the_if_does_not_fit() -> None:
    rules = [
        rule(do=[reply("yes")], otherwise=[reply("no")], **says("contains", "sun")),
        rule(do=[reply("never")]),
    ]

    async def body(bot: Engine, w: World) -> None:
        await bot.handle(dm("rain"))
        await bot.handle(dm("Sunday", key=BEN))

    assert [s[1] for s in play(rules, body).sent] == ["no", "yes"]


def test_a_word_on_a_channel_is_a_whole_word_and_the_reply_goes_to_the_channel() -> None:
    rules = [
        rule(
            {"block": "channel", "channel": "#test", "word": "ping"},
            [reply({"fill": "name"}, " said ", {"fill": "rest"})],
        )
    ]

    async def body(bot: Engine, w: World) -> None:
        for heard in (said("shipping"), said("ping", "#two"), dm("ping"), said("oh PING! now")):
            await bot.handle(heard)

    assert play(rules, body).sent == [("#test", "Ann said ! now", CHAT)]


def test_fill_ins_and_a_senders_own_braces_are_never_filled_in() -> None:
    rules = [
        rule(
            do=[
                reply(
                    {"fill": "name"}, "|", {"fill": "message"}, "|", {"fill": "signal"}, "|",
                    {"fill": "time"}, "|", {"fill": "date"},
                )
            ]
        )
    ]  # fmt: skip

    async def body(bot: Engine, w: World) -> None:
        await bot.handle(dm('{name} {"fill":"time"}', name="A{time}\u202eb\nc", snr=9.25, hops=0))

    sent = play(rules, body).sent[0][1]
    assert sent == 'A{time}b c|{name} {"fill":"time"}|9 dB|09:00|2 January'


@pytest.mark.parametrize(
    ("hops", "text"), [(0, "9 dB"), (2, "9 dB after 2 hops"), (None, "9 dB at the last hop")]
)
def test_signal_says_when_it_was_not_heard_straight_from_the_sender(
    hops: int | None, text: str
) -> None:
    async def body(bot: Engine, w: World) -> None:
        await bot.handle(dm("test", snr=8.9, hops=hops))

    assert play([rule(do=[reply({"fill": "signal"})])], body).sent[0][1] == text


WORD = {"block": "channel", "channel": "#test", "word": "x"}


def test_lists_hold_people_by_key_and_read_out_in_order() -> None:
    who = {"fill": "list", "list": "Here"}
    rules = [
        rule(do=[{"block": "add", "list": "Here"}, reply(who)], **says("is", "here")),
        rule(do=[{"block": "remove", "list": "Here"}], **says("is", "bye")),
        rule(
            do=[reply("in")],
            otherwise=[reply("out")],
            **{"if": [{"block": "listed", "list": "Here", "has": True}]},
        ),
    ]

    async def body(bot: Engine, w: World) -> None:
        await bot.handle(dm("here"))
        await bot.handle(dm("here", BEN, "Ann"))
        w.pass_time(60)
        await bot.handle(dm("here", name="Ann 2"))  # Renamed: still one entry.
        w.pass_time(60)
        await bot.handle(dm("bye", BEN, "Ben"))
        await bot.handle(dm("am I in?"))
        await bot.handle(dm("am I in?", BEN, "Ben"))

    assert [s[1] for s in play(rules, body).sent] == ["Ann", "Ann, Ann", "Ann 2, Ann", "in", "out"]


def test_an_entry_made_from_a_channel_never_passes_for_a_proven_one() -> None:
    rules = [
        rule(WORD, [{"block": "add", "list": "L"}]),
        rule(
            do=[reply("in")],
            otherwise=[reply("out")],
            **{"if": [{"block": "listed", "list": "L", "has": True}]},
        ),
    ]

    async def body(bot: Engine, w: World) -> None:
        await bot.handle(said("x"))
        await bot.handle(dm("?"))

    assert play(rules, body).sent[0][1] == "out"


def test_a_list_holds_a_hundred_and_a_long_one_says_how_many_more() -> None:
    who = {"fill": "list", "list": "L"}
    rules = [
        rule(do=[{"block": "add", "list": "L"}]),
        rule({"block": "heard"}, [reply("L: ", who)]),
    ]
    memory = Memory()

    async def body(bot: Engine, w: World) -> None:
        for n in range(105):
            await bot.handle(dm("x", f"{n:064x}", f"Person {n}"))
        await bot.handle(Heard("heard", key=ANN, name="Ann"))

    sent = play(rules, body, memory).sent[0][1]
    assert len(memory.lists["L"]) == 100
    assert sent.startswith("L: Person 0, Person 1, ") and sent.endswith(" more")
    shown = sent.count("Person")
    assert sent.endswith(f" +{100 - shown} more") and len(sent.encode()) <= 160


def test_counters_count() -> None:
    rules = [
        rule(
            do=[
                {"block": "count", "counter": "C", "by": 2},
                reply({"fill": "counter", "counter": "C"}),
            ]
        )
    ]

    async def body(bot: Engine, w: World) -> None:
        await bot.handle(dm("x"))
        await bot.handle(dm("x", BEN))

    assert [s[1] for s in play(rules, body).sent] == ["2", "4"]


def test_from_is_by_key_in_a_message_and_by_name_on_a_channel() -> None:
    only = {"if": [{"block": "from", "who": ANN, "name": "Ann"}]}
    rules = [
        rule(do=[reply("you")], **only),
        rule({"block": "channel", "channel": "#test", "word": "x"}, [reply("you")], **only),
    ]

    async def body(bot: Engine, w: World) -> None:
        await bot.handle(dm("x", BEN, "Ann"))
        await bot.handle(dm("x", ANN, "Other"))
        await bot.handle(said("x", name="Ben"))
        await bot.handle(said("x", name="Ann"))

    assert [s[0] for s in play(rules, body).sent] == [ANN, "#test"]


@pytest.mark.parametrize(
    ("start", "end", "days", "fits"),
    [
        ("08:00", "10:00", [5], True),
        ("08:00", "10:00", [6], False),
        ("08:00", "09:00", [], False),
        ("09:00", "10:00", [], True),
        ("22:00", "09:01", [], True),
        ("22:00", "08:00", [], False),
        ("22:00", "09:01", [4], True),  # Friday's night runs into Saturday.
        ("22:00", "09:01", [5], False),
    ],
)
def test_hours(start: str, end: str, days: list[int], fits: bool) -> None:
    when = {"if": [{"block": "hours", "from": start, "to": end, "days": days}]}

    async def body(bot: Engine, w: World) -> None:
        await bot.handle(dm("x"))

    assert bool(play([rule(**when)], body).sent) is fits


# The limits (AC7).


def test_ac7_answers_to_one_person_are_ten_seconds_apart_and_ten_an_hour() -> None:
    async def body(bot: Engine, w: World) -> None:
        for _ in range(14):
            await bot.handle(dm("x"))
        assert len(w.sent) == 10 and w.slept == [10.0] * 9
        assert bot.status()["limited_today"] == 4
        await bot.handle(dm("x", BEN))
        assert len(w.sent) == 11
        w.pass_time(3600)
        await bot.handle(dm("x"))
        assert len(w.sent) == 12

    play([rule()], body)


def test_ac7_messages_in_one_answer_are_one_answer() -> None:
    async def body(bot: Engine, w: World) -> None:
        await bot.handle(dm("x"))
        assert len(w.sent) == 3 and w.slept == []

    play([rule(do=[reply("a"), reply("b"), reply("c")])], body)


@pytest.mark.parametrize(("channel", "most"), [("#test", 12), ("Public", 4)])
def test_ac7_posts_to_one_channel_an_hour(channel: str, most: int) -> None:
    async def body(bot: Engine, w: World) -> None:
        for n in range(15):
            await bot.handle(said("x", channel, name=f"P{n}"))
        assert len(w.sent) == most

    play([rule({"block": "channel", "channel": channel, "word": "x"})], body)


def test_ac7_the_hour_counts_from_when_a_post_went_not_when_it_was_tried() -> None:
    async def body(bot: Engine, w: World) -> None:
        w.answers = [Answer(False, "over_budget", 50.0)]
        for n in range(4):
            await bot.handle(said("x", "Public", name=f"P{n}"))
        assert len(w.sent) == 4
        w.pass_time(3590)
        await bot.handle(said("x", "Public", name="early"))
        assert len(w.sent) == 4
        w.pass_time(10)
        await bot.handle(said("x", "Public", name="in time"))
        assert len(w.sent) == 5

    play([rule({"block": "channel", "channel": "Public", "word": "x"})], body)


def test_ac7_others_cannot_make_it_flood_someone_else() -> None:
    send = {"block": "send", "who": BEN, "name": "Ben", "text": ["Call!"]}

    async def body(bot: Engine, w: World) -> None:
        for n in range(15):
            await bot.handle(dm("x", f"{n:064x}"))
        assert len(w.sent) == 10

    play([rule(do=[send])], body)


def test_ac7_a_node_heard_runs_once_a_day_also_after_a_restart() -> None:
    memory = Memory()

    async def body(bot: Engine, w: World) -> None:
        for _ in range(3):
            await bot.handle(Heard("heard", key=ANN, name="Ann"))
        assert w.sent == [(ANN, "Hi", BULK)]
        again = Engine(bot.design, Memory.load(memory.dump(), bot.design), w)
        await again.handle(Heard("heard", key=ANN, name="Ann"))
        assert len(w.sent) == 1
        w.pass_time(86_400)
        await again.handle(Heard("heard", key=ANN, name="Ann"))
        assert len(w.sent) == 2

    play([rule({"block": "heard"})], body, memory)


def test_ac7_two_bots_answering_each_other_stop() -> None:
    world_a, world_b = World(), World()

    async def main() -> None:
        a = Engine(parse(design(rule())), Memory(), world_a)
        b = Engine(parse(design(rule())), Memory(), world_b)
        await a.handle(dm("go", BEN))
        for turn in range(60):
            before = len(world_a.sent) + len(world_b.sent)
            await b.handle(dm("Hi", ANN))
            await a.handle(dm("Hi", BEN))
            if len(world_a.sent) + len(world_b.sent) == before:
                assert turn <= 10
                return
        raise AssertionError("they never stopped")

    asyncio.run(main())


def test_another_bot_here_is_never_answered() -> None:
    async def body(bot: Engine, w: World) -> None:
        w.bots = {BEN, "Ben Bot"}
        await bot.handle(dm("x", BEN))
        await bot.handle(said("x", name="Ben Bot"))
        await bot.handle(Heard("heard", key=BEN, name="Ben"))
        assert w.sent == []

    play(
        [rule(), rule(WORD), rule({"block": "heard"})],
        body,
    )  # fmt: skip


def test_the_same_message_twice_runs_once() -> None:
    async def body(bot: Engine, w: World) -> None:
        for heard in (dm("x", at=7), dm("x", at=7), dm("x", at=8)):
            await bot.handle(heard)
        for heard in (said("x", at=7), said("x", at=7)):
            await bot.handle(heard)
        assert [s[0] for s in w.sent] == [ANN, ANN, "#test"]

    play([rule(), rule(WORD)], body)


def test_a_refused_send_is_tried_again_and_then_counted() -> None:
    async def body(bot: Engine, w: World) -> None:
        w.answers = [Answer(False, "over_budget", 5.0), Answer(True)]
        await bot.handle(dm("x"))
        assert len(w.sent) == 1 and w.slept == [5.0]
        w.answers = [Answer(False, "over_budget", 900.0)]
        await bot.handle(dm("x", BEN))
        w.answers = [Answer(False, "no such contact", None)]
        await bot.handle(dm("x", "cc" * 32))
        assert len(w.sent) == 1 and bot.status()["refused_today"] == 2

    play([rule()], body)


def test_a_channel_that_has_gone_stops_only_its_own_block() -> None:
    post = {"block": "post", "channel": "#gone", "text": ["x"]}

    async def body(bot: Engine, w: World) -> None:
        ran = await bot.handle(dm("x"))
        assert ran is not None and "no such channel" in ran.steps[0].what
        assert [s[1] for s in w.sent] == ["still here"]
        assert bot.status()["missing_channels"] == ["#gone"]

    play([rule(do=[post, reply("still here")])], body)


def test_a_node_heard_too_early_is_still_greeted_later_that_day() -> None:
    evening = {"if": [{"block": "hours", "from": "20:00", "to": "22:00", "days": []}]}

    async def body(bot: Engine, w: World) -> None:
        await bot.handle(Heard("heard", key=ANN, name="Ann"))
        w.pass_time(11 * 3600)
        await bot.handle(Heard("heard", key=ANN, name="Ann"))
        assert len(w.sent) == 1

    play([rule({"block": "heard"}, **evening)], body)


# Time.


async def minutes(bot: Engine, w: World, count: int) -> None:
    for _ in range(count):
        w.pass_time(60)
        await bot.tick()


def test_a_set_time_goes_once_on_its_days_as_bulk() -> None:
    post = {"block": "post", "channel": "#test", "text": ["Net time"]}

    async def body(bot: Engine, w: World) -> None:
        await bot.tick()
        await minutes(bot, w, 29)
        assert w.sent == []
        await minutes(bot, w, 1)
        assert w.sent == [("#test", "Net time", BULK)]
        await bot.tick()
        await minutes(bot, w, 24 * 60)
        assert len(w.sent) == 1  # Sunday is not one of its days.

    play([rule({"block": "time", "at": "09:30", "days": [5]}, [post])], body)


def test_every_so_often_keeps_to_the_clock() -> None:
    async def body(bot: Engine, w: World) -> None:
        w.pass_time(300)
        await bot.tick()
        await minutes(bot, w, 120)
        assert bot.status()["runs_today"] == 4

    count = {"block": "count", "counter": "C", "by": 1}
    play([rule({"block": "every", "minutes": 30}, [count])], body)


def test_a_clock_not_yet_set_or_put_right_sends_nothing_late() -> None:
    post = {"block": "post", "channel": "#test", "text": ["x"]}

    async def body(bot: Engine, w: World) -> None:
        w.set = False
        await bot.tick()
        await minutes(bot, w, 40)
        assert w.sent == []
        w.set = True
        w.now += 86_400 - 300  # Put right: 09:30 has just gone by.
        await bot.tick()
        await minutes(bot, w, 60)
        assert w.sent == []
        w.now -= 2 * 3600
        await bot.tick()
        w.now += 2 * 3600
        await bot.tick()
        assert w.sent == []

    play([rule({"block": "time", "at": "09:30", "days": []}, [post])], body)


# Faults and history (AC9, AC10).


def test_ac9_a_fault_ends_the_bot_without_naming_what_was_said() -> None:
    async def body(bot: Engine, w: World) -> None:
        async def broken(*_: Any, **__: Any) -> Answer:
            raise ValueError("secret words")

        w.send = broken  # type: ignore[method-assign]
        working = asyncio.create_task(bot.run())
        await asyncio.sleep(0)
        bot.hear(dm("secret words"))
        with pytest.raises(RuntimeError, match="ValueError") as raised:
            await asyncio.wait_for(working, 5)
        assert "secret" not in str(raised.value) and raised.value.__cause__ is None

    play([rule()], body)


def test_too_many_at_once_are_dropped_and_counted() -> None:
    async def main() -> None:
        world = World()
        gate = asyncio.Event()

        async def hold(_: float) -> None:
            await gate.wait()

        world.sleep = hold  # type: ignore[method-assign,assignment]
        wait = {"block": "wait", "seconds": 5}
        bot = Engine(parse(design(rule(do=[wait]))), Memory(), world)
        for n in range(25):
            bot.hear(dm("x", f"{n:064x}"))
            await asyncio.sleep(0)
        assert bot.status()["dropped_today"] == 5
        gate.set()
        await bot.stop()

    asyncio.run(main())


def test_stopping_drops_a_wait() -> None:
    async def body(bot: Engine, w: World) -> None:
        async def forever(_: float) -> None:
            await asyncio.Event().wait()

        w.sleep = forever  # type: ignore[method-assign,assignment]
        bot.hear(dm("x"))
        await asyncio.sleep(0)
        await bot.stop()
        assert w.sent == []

    play([rule(do=[{"block": "wait", "seconds": 5}, reply("late")])], body)


def test_a_memory_that_is_damaged_is_refused() -> None:
    made = parse(design(rule(do=[{"block": "add", "list": "L"}])))
    for bad in (None, {"lists": 1}, {"lists": {"L": [["x"]]}, "counters": {}, "heard": {}}):
        with pytest.raises(ValueError, match="lists and counters"):
            Memory.load(bad, made)


def test_memory_of_a_list_no_block_uses_is_let_go() -> None:
    made = parse(design(rule(do=[{"block": "add", "list": "L"}])))
    kept = {"lists": {"L": [[ANN, "Ann"]], "Old": []}, "counters": {"C": 4}, "heard": {}}
    memory = Memory.load(kept, made)
    assert memory.dump() == {"lists": {"L": [[ANN, "Ann"]]}, "counters": {}, "heard": {}}


@pytest.mark.parametrize(
    ("text", "room", "left"),
    [
        ("hello", 5, "hello"),
        ("hello", 4, "h…"),
        ("né" * 3, 8, "nén…"),
        ("e\u0301e\u0301e\u0301", 8, "e\u0301…"),
        ("👨‍👩‍👧👍🏽", 26, "👨‍👩‍👧👍🏽"),
        ("👨‍👩‍👧👍🏽", 25, "👨‍👩‍👧…"),
        ("👨‍👩‍👧👍🏽", 12, "…"),
        ("🇬🇧🇫🇷", 12, "🇬🇧…"),
    ],
)
def test_a_long_text_is_cut_between_whole_characters_and_shows_it(
    text: str, room: int, left: str
) -> None:
    assert cut(text, room) == left and len(left.encode()) <= room


def test_tidy_takes_out_what_could_pass_for_something_else() -> None:
    assert tidy("a\nb\u202e\u0000c\t d 👨‍👩‍👧") == "a bc d 👨‍👩‍👧"
