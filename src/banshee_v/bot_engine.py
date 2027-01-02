"""Item 41: runs a Bot Studio bot: which rule fits what was heard, and what it then does.

The same engine runs live and in the studio's Try it chat; only the World differs. The limits
here are fixed, so no bot can flood the mesh, whatever its blocks say (AC7).
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from bisect import insort
from collections import OrderedDict, defaultdict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple, Protocol

from banshee_v.bot_blocks import Block, Design, room
from banshee_v.classes import BULK, CHAT, Class

HOUR_S = 3600.0
PERSON_GAP_S = 10.0
PERSON_HOUR = 10  # Answers to one person.
CHANNEL_HOUR = 12  # Posts to one channel.
PUBLIC_HOUR = 4
MAX_RUNNING = 20  # Runs at once, most of them waiting; more are dropped.
MAX_LISTED = 100
MAX_HEARD = 1000  # Nodes remembered as heard today; past that, no more are greeted.
MAX_SEEN = 200  # Messages remembered, so one heard twice runs once.
MAX_COUNT = 10**9
RETRY_S = 60.0  # The longest a refused send waits before it is given up.
TRIES = 3
TICK_S = 10.0
LATE_MIN = 3  # A set time missed by more than this many minutes is not sent late.


@dataclass(frozen=True)
class Answer:
    """What became of one send."""

    ok: bool
    reason: str = ""
    wait_s: float | None = None


class World(Protocol):
    """What a bot is run in: the mesh and the time, or the studio's pretend ones."""

    @property
    def node_name(self) -> str: ...
    def wall(self) -> float: ...
    def mono(self) -> float: ...
    def local(self, at: float) -> datetime: ...
    def clock_set(self) -> bool: ...
    async def sleep(self, seconds: float) -> None: ...
    async def send(
        self, text: str, *, to: str | None, channel: str | None, klass: Class
    ) -> Answer: ...
    def has_channel(self, name: str) -> bool: ...
    def is_public(self, name: str) -> bool: ...
    def other_bot(self, key: str, name: str) -> bool: ...


@dataclass(frozen=True)
class Heard:
    """Something that may start a rule. On a channel there is no key: the name proves nothing."""

    kind: str
    text: str = ""
    key: str = ""
    name: str = ""
    channel: str = ""
    at: int = 0  # The sender's own time.
    snr: float = 0.0
    hops: int | None = None  # None: it came by a set path, so how far is not known.


@dataclass(frozen=True)
class Step:
    """One block that ran, and what came of it."""

    where: str
    what: str
    text: str = ""  # A message that went, and the person or channel it went to.
    to: str = ""


class Did(NamedTuple):
    what: str
    text: str = ""
    to: str = ""


@dataclass
class Ran:
    rule: int
    part: str
    steps: list[Step] = field(default_factory=list)


class Memory:
    """A bot's lists and counters, and the nodes it has met today; kept across restarts (AC10)."""

    def __init__(self) -> None:
        self.lists: dict[str, list[tuple[str, str]]] = {}  # Key ("" if unproven) and name.
        self.counters: dict[str, int] = {}
        self.heard: dict[str, str] = {}  # Key, and the day.
        self.on_change: Callable[[], None] = lambda: None

    @classmethod
    def load(cls, data: Any, *designs: Design) -> Memory:
        """What was kept, less what no block uses any more; ValueError if it is damaged."""
        memory = cls()
        used = {k: {n for d in designs for n in d.named(k)} for k in ("list", "counter")}
        try:
            lists, counters, heard = data["lists"], data["counters"], data["heard"]
            for name in used["list"] & lists.keys():
                people = [(key, who) for key, who in lists[name]]
                if not all(isinstance(part, str) for entry in people for part in entry):
                    raise TypeError
                memory.lists[name] = people[:MAX_LISTED]
            for name in used["counter"] & counters.keys():
                memory.counters[name] = int(counters[name])
            memory.heard = {str(key): str(day) for key, day in heard.items()}
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ValueError("the bot's saved lists and counters are damaged") from None
        return memory

    def dump(self) -> dict[str, Any]:
        return {
            "lists": {name: [list(entry) for entry in who] for name, who in self.lists.items()},
            "counters": dict(self.counters),
            "heard": dict(self.heard),
        }

    def has(self, name: str, heard: Heard) -> bool:
        return self._place(name, heard) is not None

    def _place(self, name: str, heard: Heard) -> int | None:
        """By key if it is proven, else by name among the other names that are not."""
        for n, (key, who) in enumerate(self.lists.get(name, [])):
            if key == heard.key and (key or who == tidy(heard.name)):
                return n
        return None

    def add(self, name: str, heard: Heard) -> str:
        people, place = self.lists.setdefault(name, []), self._place(name, heard)
        entry = (heard.key, tidy(heard.name))
        if place is None:
            if len(people) >= MAX_LISTED:
                return f"the list is full ({MAX_LISTED})"
            people.append(entry)
        elif people[place] == entry:
            return "already on the list"
        else:
            people[place] = entry
        self.on_change()
        return "added"

    def remove(self, name: str, heard: Heard) -> str:
        place = self._place(name, heard)
        if place is None:
            return "not on the list"
        del self.lists[name][place]
        self.on_change()
        return "removed"

    def empty(self, name: str) -> str:
        if self.lists.pop(name, None):
            self.on_change()
        return "emptied"

    def count(self, name: str, by: int) -> str:
        now = self.counters.get(name, 0) + by
        self.counters[name] = max(-MAX_COUNT, min(MAX_COUNT, now))
        self.on_change()
        return str(self.counters[name])

    def meet(self, key: str, day: str) -> bool:
        """False if it was already met today, or too many were to remember one more."""
        if self.heard.get(key) == day:
            return False
        if len(self.heard) >= MAX_HEARD:
            self.heard = {k: d for k, d in self.heard.items() if d == day}
            if len(self.heard) >= MAX_HEARD:
                return False
        self.heard[key] = day
        self.on_change()
        return True


class Engine:
    """One bot, running."""

    def __init__(self, design: Design, memory: Memory, world: World) -> None:
        self.design, self.memory, self._world = design, memory, world
        self._runs: set[asyncio.Task[Any]] = set()
        self._fault: asyncio.Event = asyncio.Event()
        self._why = ""
        self._seen: OrderedDict[tuple[str, str, int, str], None] = OrderedDict()
        self._answered: defaultdict[str, deque[float]] = defaultdict(deque)
        self._posted: defaultdict[str, deque[float]] = defaultdict(deque)
        self._minute: int | None = None
        self._fired: dict[int, tuple[str, str]] = {}  # A set time's last day, and time.
        self._last_ran: float | None = None
        self._day, self._today = "", defaultdict[str, int](int)

    # Running.

    async def run(self) -> None:
        """Until cancelled, or a fault in the bot, which is raised without what was said (AC9)."""
        timer = asyncio.create_task(self._keep_time())
        timer.add_done_callback(self._done)
        try:
            await self._fault.wait()
            raise RuntimeError(f"a fault in the bot ({self._why})")
        finally:
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)
            await self.stop()

    async def stop(self) -> None:
        """Whatever was waiting is dropped."""
        runs = list(self._runs)
        for run in runs:
            run.cancel()
        await asyncio.gather(*runs, return_exceptions=True)

    def swap(self, design: Design) -> None:
        """AC11: new blocks from the next message on; what is under way ends with the old ones."""
        self.design = design
        self._fired.clear()

    def _done(self, task: asyncio.Task[Any]) -> None:
        self._runs.discard(task)
        if not task.cancelled() and (err := task.exception()) is not None:
            self._why = self._why or type(err).__name__
            self._fault.set()

    def hear(self, heard: Heard) -> None:
        """Run the rule that fits, without holding up the radio."""
        found = self._pick(heard)
        if found is not None:
            self._start(*found, heard)

    def _start(self, rule: int, part: str, heard: Heard) -> None:
        if len(self._runs) >= MAX_RUNNING:
            self._note("dropped")
            return
        run = asyncio.create_task(self._play(self.design.rules[rule], rule, part, heard))
        self._runs.add(run)
        run.add_done_callback(self._done)

    async def handle(self, heard: Heard) -> Ran | None:
        """As hear, but waits for it to finish and says what ran."""
        found = self._pick(heard)
        return (
            None if found is None else await self._play(self.design.rules[found[0]], *found, heard)
        )

    # Time.

    async def _keep_time(self) -> None:
        while True:
            for rule, part, heard in self._due():
                self._start(rule, part, heard)
            await asyncio.sleep(TICK_S)

    async def tick(self) -> list[Ran]:
        rules = self.design.rules
        return [await self._play(rules[n], n, part, heard) for n, part, heard in self._due()]

    def next_due(self) -> float | None:
        """When a timed rule next comes round, for Try it to jump to."""
        now, found = self._world.wall(), list[float]()
        for when in (rule["when"] for rule in self.design.rules):
            if when["block"] == "every":
                found.append((now // 60 // when["minutes"] + 1) * when["minutes"] * 60)
            elif when["block"] == "time":
                hour, minute = map(int, when["at"].split(":"))
                today = self._world.local(now).replace(hour=hour, minute=minute, second=0)
                days = [today + timedelta(days=n) for n in range(9)]
                fits = (d for d in days if not when["days"] or d.weekday() in when["days"])
                found.extend([at for d in fits if (at := d.timestamp()) // 60 > now // 60][:1])
        return min(found, default=None)

    def _due(self) -> list[tuple[int, str, Heard]]:
        """The timed rules whose moment has come since the last look; never one long gone."""
        minute = int(self._world.wall() // 60)
        last, self._minute = self._minute, minute
        if not self._world.clock_set():
            self._minute = None
            return []
        if last is None or not last < minute <= last + LATE_MIN:
            return []
        found = []
        for n, rule in enumerate(self.design.rules):
            if self._time_has_come(n, rule["when"], range(last + 1, minute + 1)):
                heard = Heard("time")
                if (part := self._part(rule, heard)) is not None:
                    found.append((n, part, heard))
        return found

    def _time_has_come(self, rule: int, when: Block, minutes: range) -> bool:
        if when["block"] == "every":
            return any(minute % when["minutes"] == 0 for minute in minutes)
        if when["block"] != "time":
            return False
        for minute in minutes:
            now = self._world.local(minute * 60)
            fired = (f"{now:%Y-%m-%d}", when["at"])  # Once, also when the clocks go back.
            on_day = not when["days"] or now.weekday() in when["days"]
            if f"{now:%H:%M}" == when["at"] and on_day and self._fired.get(rule) != fired:
                self._fired[rule] = fired
                return True
        return False

    # Which rule.

    def _pick(self, heard: Heard) -> tuple[int, str] | None:
        """The first rule whose When and If fit, or whose Otherwise is wanted."""
        if self._world.other_bot(heard.key, heard.name) or self._again(heard):
            return None
        for n, rule in enumerate(self.design.rules):
            if _starts(rule, heard) and (part := self._part(rule, heard)) is not None:
                if heard.kind == "heard" and not self.memory.meet(heard.key, self._date()):
                    return None
                return n, part
        return None

    def _date(self) -> str:
        return f"{self._world.local(self._world.wall()):%Y-%m-%d}"

    def _again(self, heard: Heard) -> bool:
        if heard.kind not in ("message", "channel"):
            return False
        which = (heard.key or heard.name, heard.channel, heard.at, heard.text)
        if which in self._seen:
            return True
        self._seen[which] = None
        if len(self._seen) > MAX_SEEN:
            self._seen.popitem(last=False)
        return False

    def _part(self, rule: Mapping[str, Any], heard: Heard) -> str | None:
        if all(self._true(block, heard) for block in rule.get("if", [])):
            return "do"
        return "otherwise" if rule.get("otherwise") else None

    def _true(self, block: Block, heard: Heard) -> bool:
        kind = block["block"]
        if kind == "text":
            return _find(block["text"], heard.text, block["how"]) is not None
        if kind == "from":
            if heard.key:
                return bool(block["who"] == heard.key)
            return bool(block["name"]) and block["name"] == heard.name
        if kind == "listed":
            return self.memory.has(block["list"], heard) is block["has"]
        return _in_hours(block, self._world.local(self._world.wall()))

    # What it does.

    async def _play(self, rule: Block, number: int, part: str, heard: Heard) -> Ran:
        ran = Ran(number, part)
        self._note("runs")
        self._last_ran = self._world.wall()
        answered: set[str] = set()  # Several messages to one person are one answer.
        for n, block in enumerate(rule[part]):
            did = await self._do(block, rule, heard, answered)
            ran.steps.append(Step(f"rules.{number}.{part}.{n}", *did))
        return ran

    async def _do(self, block: Block, rule: Block, heard: Heard, answered: set[str]) -> Did:
        kind, memory = block["block"], self.memory
        if kind == "wait":
            await self._world.sleep(block["seconds"])
            return Did(f"waited {block['seconds']} s")
        if kind == "add":
            return Did(memory.add(block["list"], heard))
        if kind == "remove":
            return Did(memory.remove(block["list"], heard))
        if kind == "empty":
            return Did(memory.empty(block["list"]))
        if kind == "count":
            return Did(memory.count(block["counter"], block["by"]))
        space = room(block, rule["when"], self._world.node_name)
        text = self._fill(block["text"], _rest(rule, heard), heard, space)
        if not text.strip():
            return Did("nothing to say")
        # Only an answer to something said goes ahead of Bulk.
        klass: Class = CHAT if heard.kind in ("message", "channel") else BULK
        channel = block["channel"] if kind == "post" else heard.channel if kind == "reply" else ""
        if channel:
            return await self._post(channel, text, klass)
        to = block["who"] if kind == "send" else heard.key
        return await self._message(to, text, klass, answered)

    async def _post(self, channel: str, text: str, klass: Class) -> Did:
        if not self._world.has_channel(channel):
            return Did("no such channel")
        most = PUBLIC_HOUR if self._world.is_public(channel) else CHANNEL_HOUR
        posted = self._last_hour(self._posted, channel)
        if len(posted) >= most:
            self._note("limited")
            return Did(f"not sent: {most} an hour to one channel")
        at = self._world.mono()
        posted.append(at)
        did = await self._deliver(text, None, channel, klass)
        if at in posted:
            posted.remove(at)
        if did.text:
            insort(posted, self._world.mono())  # The hour counts from when it went.
        return did

    async def _message(self, to: str, text: str, klass: Class, answered: set[str]) -> Did:
        past, turn = self._last_hour(self._answered, to), 0.0
        if first := to not in answered:
            now = self._world.mono()
            if len(past) >= PERSON_HOUR:
                self._note("limited")
                return Did(f"not sent: {PERSON_HOUR} answers an hour to one person")
            turn = max(now, past[-1] + PERSON_GAP_S) if past else now
            past.append(turn)  # Its place is kept, so those behind it wait their turn too.
            answered.add(to)
            if turn > now:
                await self._world.sleep(turn - now)
        did = await self._deliver(text, to, None, klass)
        if first and did.text and turn in past:
            past.remove(turn)
            insort(past, self._world.mono())
        return did

    def _last_hour(self, kept: defaultdict[str, deque[float]], who: str) -> deque[float]:
        since = self._world.mono() - HOUR_S
        for name in [name for name, times in kept.items() if times and times[-1] <= since]:
            del kept[name]
        times = kept[who]
        while times and times[0] <= since:
            times.popleft()
        return times

    async def _deliver(self, text: str, to: str | None, channel: str | None, klass: Class) -> Did:
        for left in reversed(range(TRIES)):
            answer = await self._world.send(text, to=to, channel=channel, klass=klass)
            if answer.ok:
                self._note("sent")
                return Did("sent", text, channel or to or "")
            if not left or answer.wait_s is None or answer.wait_s > RETRY_S:
                break
            await self._world.sleep(max(1.0, answer.wait_s))
        self._note("refused")
        return Did(f"not sent: {answer.reason}")

    # Words.

    def _fill(self, parts: list[Any], rest: str, heard: Heard, space: int) -> str:
        """Each part once, so nothing a sender wrote is ever taken for a fill-in."""
        now = self._world.local(self._world.wall())
        values = {
            "name": tidy(heard.name) or heard.key[:8],
            "message": tidy(heard.text),
            "rest": tidy(rest),
            "signal": _signal(heard),
            "time": f"{now:%H:%M}",
            "date": f"{now.day} {now:%B}",
        }

        def words(part: Any, left: int) -> str:
            if isinstance(part, str):
                return part
            if part["fill"] == "counter":
                return str(self.memory.counters.get(part["counter"], 0))
            if part["fill"] == "list":
                return _people(self.memory.lists.get(part["list"], []), left)
            return values[part["fill"]]

        lists = [n for n, p in enumerate(parts) if isinstance(p, dict) and p["fill"] == "list"]
        made = {n: words(part, 0) for n, part in enumerate(parts) if n not in lists}
        left = space - sum(len(text.encode()) for text in made.values())
        for more, n in enumerate(lists):  # Lists share the room the rest leaves.
            made[n] = words(parts[n], left // (len(lists) - more))
            left -= len(made[n].encode())
        return cut("".join(made[n] for n in range(len(parts))), space)

    # What the screen shows.

    def _note(self, what: str) -> None:
        day = self._date()
        if day != self._day:
            self._day = day
            self._today.clear()
        self._today[what] += 1

    def status(self) -> dict[str, Any]:
        """Counts only: what was said is never kept (AC10)."""
        today = self._today if self._day == self._date() else {}
        counted = ("runs", "sent", "limited", "refused", "dropped")
        return {
            "last_ran": self._last_ran,
            **{f"{what}_today": today.get(what, 0) for what in counted},
            "missing_channels": sorted(
                name for name in self.design.named("channel") if not self._world.has_channel(name)
            ),
        }


def _starts(rule: Block, heard: Heard) -> bool:
    when = rule["when"]
    if when["block"] != heard.kind:
        return False
    if heard.kind != "channel":
        return True
    return bool(when["channel"] == heard.channel) and _word(when["word"], heard.text) is not None


def _word(word: str, text: str) -> int | None:
    """Where a whole word ends in the text, in any letter case; None if it is not there."""
    pattern = rf"(?<!\w){re.escape(word.strip())}(?!\w)"
    found = re.search(pattern, text, re.IGNORECASE) if word.strip() else None
    return None if found is None else found.end()


def _find(words: str, text: str, how: str) -> int | None:
    """Where the words end in the text, in any letter case; None if it does not fit."""
    words, pattern = words.strip(), re.escape(words.strip())
    if not words:
        return None
    if how == "is":
        found = re.fullmatch(rf"\s*{pattern}\s*", text, re.IGNORECASE)
    elif how == "starts":
        found = re.match(rf"\s*{pattern}", text, re.IGNORECASE)
    else:
        found = re.search(pattern, text, re.IGNORECASE)
    return None if found is None else found.end()


def _rest(rule: Block, heard: Heard) -> str:
    """What follows the word that was matched, else what follows the first word."""
    if rule["when"]["block"] == "channel":
        end = _word(rule["when"]["word"], heard.text)
    else:
        looks = (b for b in rule.get("if", []) if b["block"] == "text")
        ends = (_find(block["text"], heard.text, block["how"]) for block in looks)
        end = next((found for found in ends if found is not None), None)
    if end is not None:
        return heard.text[end:]
    return heard.text.partition(" ")[2]


def _in_hours(block: Block, now: datetime) -> bool:
    """From up to but not at To; past midnight if To is the earlier, as part of the day before."""
    start, end, at, day = block["from"], block["to"], f"{now:%H:%M}", now.weekday()
    inside = start <= at < end
    if end <= start:
        inside = at >= start or at < end
        if at < end:
            day = (day - 1) % 7
    return inside and (not block["days"] or day in block["days"])


def _signal(heard: Heard) -> str:
    """How well it was heard here, and whether that was the sender or a repeater."""
    level = f"{round(heard.snr)} dB"
    if heard.hops == 0:
        return level
    if heard.hops is None:
        return f"{level} at the last hop"
    return f"{level} after {heard.hops} hop{'s' if heard.hops > 1 else ''}"


def _people(people: list[tuple[str, str]], space: int) -> str:
    """Names while they fit, then how many more."""
    if not people:
        return "nobody yet"
    names = [who or key[:8] for key, who in people]
    shown = ", ".join(names)
    while len(shown.encode()) > space and names:
        names.pop()
        more = f"+{len(people) - len(names)} more"
        shown = f"{', '.join(names)} {more}" if names else more
    return shown


JOINER = "\u200d"


def tidy(text: str) -> str:
    """Another person's words on one line, without marks that could hide or reorder them."""
    spaced = (" " if ch.isspace() else ch for ch in text)
    kept = "".join(ch for ch in spaced if ch.isprintable() or ch == JOINER)
    return " ".join(kept.split())


def _characters(text: str) -> list[str]:
    """Whole characters as people see them: accents, emoji and flags are kept together."""
    found: list[str] = []
    for ch in text:
        last = found[-1] if found else ""
        joins = (
            unicodedata.combining(ch)
            or ch == JOINER
            or "\ufe00" <= ch <= "\ufe0f"
            or "\U0001f3fb" <= ch <= "\U0001f3ff"
            or "\U000e0020" <= ch <= "\U000e007f"
            or last.endswith(JOINER)
            or (_flag(ch) and len(last) == 1 and _flag(last))
        )
        if last and joins:
            found[-1] += ch
        else:
            found.append(ch)
    return found


def _flag(ch: str) -> bool:
    return "\U0001f1e6" <= ch <= "\U0001f1ff"


def cut(text: str, space: int) -> str:
    """The text, or as much as fits with a mark to show there was more."""
    if len(text.encode()) <= space:
        return text
    left, kept = space - len("…".encode()), []
    for ch in _characters(text):
        left -= len(ch.encode())
        if left < 0:
            break
        kept.append(ch)
    return "".join(kept) + "…"
