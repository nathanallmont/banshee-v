"""The Radio savings panel: what the layer's features saved, this hour and in 24."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from banshee_v import carriers, compact
from banshee_v.airtime import time_on_air_s
from banshee_v.build import build_roles
from banshee_v.classes import BULK
from banshee_v.data_link import DataLink
from banshee_v.envelope import COMPACT, NOTE, TEST
from banshee_v.listen import ListenStats
from banshee_v.savings import Savings
from banshee_v.send_rules import DirectSends, HeardFloods, RelayLimits
from banshee_v.settings import load_settings
from banshee_v.web.console import Console
from banshee_v.web.console_page import console_body
from test_app_role import Host, key_of, run
from test_relay_counts import THEIRS, Manager
from test_repeater_role import add_repeater
from test_repeater_role import setup as repeater_settings
from test_repeater_rule import STRANGER, Clock
from test_route_map import via

HOUR, DAY = 3600.0, 24 * 3600.0
NOTHING = {
    "bytes": 0,
    "airtime_s": 0.0,
    "compact_sent": 0,
    "compact_heard": 0,
    "notes_sent": 0,
    "notes_heard": 0,
    "chat_sent": 0,
    "chat_heard": 0,
}


def test_each_window_counts_its_own_and_forgets() -> None:
    clock = Clock()
    savings = Savings(clock)
    assert savings.snapshot(HOUR) == savings.snapshot(DAY) == NOTHING
    savings.sent(NOTE, 16, 0.131)
    savings.heard(COMPACT)
    clock.now += HOUR
    savings.sent(COMPACT, 32, 0.262)
    savings.heard(NOTE)
    hour = {**NOTHING, "bytes": 32, "airtime_s": 0.262, "compact_sent": 1, "notes_heard": 1}
    assert savings.snapshot(HOUR) == hour
    assert savings.snapshot(DAY) == {
        "bytes": 48,
        "airtime_s": 0.393,
        "compact_sent": 1,
        "compact_heard": 1,
        "notes_sent": 1,
        "notes_heard": 1,
        "chat_sent": 0,
        "chat_heard": 0,
    }
    clock.now += DAY
    assert savings.snapshot(DAY) == NOTHING


def test_other_kinds_are_not_counted() -> None:
    savings = Savings(Clock())
    savings.sent(TEST, 0, 0.0)
    savings.heard(TEST)
    assert savings.snapshot(DAY) == NOTHING


@pytest.mark.parametrize(
    ("body", "text"),
    [
        ({"status": "ok"}, "ok"),
        (
            {
                "position": {"latitude": 53.01234, "longitude": -1.19875},
                "status": "on my way",
                "readings": {"temperature": 21.5, "battery_voltage": 3.9, "count": 12},
            },
            "on my way, 53.01234 -1.19875, temperature 21.5\u00b0C, battery voltage 3.9V, count 12",
        ),
    ],
)
def test_compact_data_is_compared_with_the_same_thing_as_text(
    body: dict[str, Any], text: str
) -> None:
    assert compact.as_text(compact.from_json(b"\x81\x39", body)) == text


def test_what_an_app_sends_is_counted_once_it_is_all_on_the_air(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        h.data.channels.add("Family")
        key = h.data.channels.key("Family")
        lora = h.switch._lora
        h.data.attach(h.manager.send_as, airtime_s=lambda size: time_on_air_s(lora, size))

        def saved(plain: str) -> tuple[int, float]:
            """Worked out apart: the last packets sent, against the text in the same packet."""
            as_text = carriers.to_channel(NOTE, key_of("bot")[:2] + plain.encode(), 1, key)
            sizes = [len(p) for p in as_text], [len(p) for p in h.radio.sent]
            less, air = (sum(map(f, sizes[0])) - sum(map(f, sizes[1])) for f in (int, on_air))
            return int(less), air

        def on_air(size: float) -> float:
            return time_on_air_s(lora, int(size))

        text = "The road is flooded near the bridge"
        said = {"kind": "note", "text": text, "channel": "Family"}
        assert (await h.call("POST", "/v1/data", said))[0] == 200
        less, air = saved(text)
        now = h.data.savings.snapshot(DAY)
        assert less == 16 and air > 0.1
        assert now == {**NOTHING, "bytes": less, "airtime_s": round(air, 3), "notes_sent": 1}

        h.radio.sent.clear()
        reading = {"kind": "compact", "readings": {"temperature": 21.5, "humidity": 64}}
        assert (await h.call("POST", "/v1/data", {**reading, "channel": "Family"}))[0] == 200
        more, _ = saved("temperature 21.5\u00b0C, humidity 64%")
        now = h.data.savings.snapshot(DAY)
        assert more > 0
        assert (now["bytes"], now["compact_sent"]) == (less + more, 1)

        # To a node that is not ours, which we could not read back.
        stranger = STRANGER.get_public_key().hex()
        assert (await h.call("POST", "/v1/data", {**reading, "to": stranger}))[0] == 200
        assert h.data.savings.snapshot(DAY)["compact_sent"] == 2

        # One that does not shrink saves nothing, but is counted.
        before = h.data.savings.snapshot(DAY)
        assert (await h.call("POST", "/v1/data", {**said, "text": "\u6211"}))[0] == 200
        after = h.data.savings.snapshot(DAY)
        assert after == {**before, "notes_sent": before["notes_sent"] + 1}

        # Heard from others.
        data = compact.pack(compact.from_json(b"\x01\x02", {"status": "ok"}))
        h.radio.hear(carriers.to_channel(COMPACT, data, 9, key)[0])
        assert h.data.savings.snapshot(DAY) == {**after, "compact_heard": 1}

    run(tmp_path, body)


def test_a_note_in_pieces_counts_only_when_the_last_has_gone(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        h.data.channels.add("Family")
        held: list[tuple[str, bytes]] = []

        async def later(role: str, raw: bytes, klass: Any = BULK) -> Any:
            from banshee_v.switch import TxResult

            held.append((role, raw))
            return TxResult("held")

        h.data.attach(later, airtime_s=lambda size: size / 1000)
        text = "".join(chr(0x4E00 + n) for n in range(150))
        said = {"kind": "note", "text": text, "channel": "Family"}
        status, reply = await h.call("POST", "/v1/data", said)
        assert status == 200 and reply["of"] == len(held) > 1
        for role, raw in held:
            assert h.data.savings.snapshot(DAY)["notes_sent"] == 0
            h.data.sent(role, raw)
        assert h.data.savings.snapshot(DAY)["notes_sent"] == 1

    run(tmp_path, body)


def test_the_counts_there_already_now_reach_back_a_day() -> None:
    clock = Clock()
    listen, direct = ListenStats(clock=clock), DirectSends(clock)
    limits = RelayLimits(1, HeardFloods(), clock=clock)
    listen.sent(0.4, busy=True, forced=False)
    direct._sent.append(clock())
    limits(via(THEIRS, "5a", "e1"))
    clock.now += HOUR + 1
    listen.sent(0.0, busy=False, forced=False)
    assert (listen.snapshot()["busy"], listen.snapshot()["sends"]) == (0, 1)
    assert listen.snapshot()["busy_day"] == 1
    assert (direct.count(), direct.count(DAY)) == (0, 1)
    assert limits.skipped() == {"hop_limit": 0, "already_relayed": 0}
    assert limits.skipped(DAY) == {"hop_limit": 1, "already_relayed": 0}
    clock.now += DAY
    assert listen.snapshot()["busy_day"] == 0
    assert direct.count(DAY) == 0
    assert limits.skipped(DAY)["hop_limit"] == 0
    assert not listen._sends and not direct._sent and not limits._skips


def test_the_home_page_shows_them_all(tmp_path: Path) -> None:
    path = repeater_settings(tmp_path)
    add_repeater(path)
    settings = load_settings(path)
    roles: dict[str, Any] = dict(build_roles(settings))
    roles["relay"]._wanted(via(THEIRS, "5a", "6b", "7c", "8d", "e1"))
    skips = roles["relay"]._wanted._skips
    skips[0] = (skips[0][0] - 2 * HOUR, skips[0][1])  # Two hours ago.
    data = DataLink.for_settings(lambda: settings)
    data.savings.sent(NOTE, 16, 0.131)
    console = Console(
        Manager(roles),
        settings,
        airtime_used_s=lambda: 0.0,
        floods_avoided=lambda window_s: 3 if window_s == HOUR else 40,
        listen_stats=lambda: {"busy": 2, "busy_day": 9},
        data=data,
    )
    snapshot = console.snapshot()
    saved = {**NOTHING, "bytes": 16, "airtime_s": 0.131, "notes_sent": 1}
    assert snapshot["savings"] == {
        "hour": {**saved, "floods_avoided": 3, "relays_skipped": 0, "busy": 2},
        "day": {**saved, "floods_avoided": 40, "relays_skipped": 1, "busy": 9},
    }
    for editable in (False, True):  # On show, not behind a button.
        page = console_body(snapshot, "token", "v1", editable=editable)
        for tile in ("airtime", "messages", "floods", "relays", "busy"):
            for field in (f"saved-{tile}", f"saved-{tile}-hour", f"saved-{tile}-more"):
                assert f'data-f="{field}"' in page


def test_before_the_radio_starts_there_is_nothing_and_no_repeater(tmp_path: Path) -> None:
    settings = load_settings(repeater_settings(tmp_path))
    console = Console(None, settings, airtime_used_s=lambda: 0.0)
    nothing = {**NOTHING, "floods_avoided": 0, "relays_skipped": None, "busy": 0}
    assert console.snapshot()["savings"] == {"hour": nothing, "day": nothing}
