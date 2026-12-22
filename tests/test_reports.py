"""Item 20 AC10: the console shows the last compact message from each sender, for 24 hours."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from banshee_v import carriers
from banshee_v.channel_keys import ChannelKeys
from banshee_v.data_link import DataLink, NodeKeys
from banshee_v.envelope import COMPACT, TEST, Message
from banshee_v.reports import KEEP_S, MAX_SENDERS, Reports
from banshee_v.settings import load_settings
from banshee_v.web.console import Console
from banshee_v.web.console_page import console_body
from test_app_role import FRIEND_KEY, Host, compact_from, key_of, run
from test_repeater_rule import Clock
from test_web_console import FakeManager, settings_file

FAMILY, WORK = bytes(range(16)), bytes(range(1, 17))
CHANNELS = {FAMILY: "Family", WORK: "Work"}
WALL = 1_765_000_000.0  # 2025-12-06T05:46:40Z


def made() -> tuple[Clock, Reports]:
    clock = Clock()
    start = clock.now
    return clock, Reports(clock=clock, wall=lambda: WALL + clock.now - start)


def say(
    reports: Reports,
    sender: bytes,
    body: dict[str, Any],
    key: bytes = FAMILY,
    where: Any = "private",
) -> None:
    reports.heard((where, key), Message(COMPACT, compact_from(sender, body), 1), None)


def rows(reports: Reports, known: dict[str, str] | None = None) -> list[dict[str, Any]]:
    return reports.snapshot(CHANNELS, lambda: known or {})


def test_the_last_message_from_each_sender_newest_first() -> None:
    clock, reports = made()
    say(reports, b"\x01\x02", {"status": "ok"})
    clock.now += 60
    say(reports, b"\x03\x04", {"readings": {"temperature": 21.5}})
    clock.now += 60
    say(reports, b"\x01\x02", {"status": "arrived", "position": {"latitude": 0, "longitude": 0}})
    first, second = rows(reports)
    assert first == {
        "sender": "0102",
        "name": None,
        "shared": False,
        "channel": "Family",
        "at": "05:48:40 UTC",
        "position": {"latitude": 0, "longitude": 0},
        "status": "arrived",
        "readings": {},
        "units": {},
    }
    assert (second["sender"], second["at"]) == ("0304", "05:47:40 UTC")
    assert second["readings"] == {"temperature": 21.5}


def test_a_sender_is_dropped_24_hours_after_its_last() -> None:
    clock, reports = made()
    say(reports, b"\x01\x02", {"status": "ok"})
    clock.now += KEEP_S - 1
    assert len(rows(reports)) == 1
    clock.now += 1
    assert rows(reports) == []


def test_only_so_many_are_kept_the_oldest_going_first() -> None:
    _, reports = made()
    for n in range(MAX_SENDERS + 1):
        say(reports, n.to_bytes(2, "big"), {"status": "ok"})
    kept = rows(reports)
    assert len(kept) == MAX_SENDERS
    assert "0000" not in {row["sender"] for row in kept}


def test_each_channel_has_its_own_so_one_cannot_overwrite_another() -> None:
    _, reports = made()
    say(reports, b"\x01\x02", {"status": "ok"})
    say(reports, b"\x01\x02", {"status": "need help"}, WORK)
    say(reports, b"\x01\x02", {"status": "fault"}, FRIEND_KEY, "node")
    assert [(r["channel"], r["status"], r["sender"]) for r in rows(reports)] == [
        (None, "fault", FRIEND_KEY[:2].hex()),  # The proven key, not what the message claims.
        ("Work", "need help", "0102"),
        ("Family", "ok", "0102"),
    ]


def test_a_removed_channels_messages_are_not_shown() -> None:
    _, reports = made()
    say(reports, b"\x01\x02", {"status": "ok"})
    assert reports.snapshot({WORK: "Work"}, dict) == []


def test_a_name_only_when_one_node_fits() -> None:
    _, reports = made()
    say(reports, b"\x01\x02", {"status": "ok"})
    one = {"0102" + "aa" * 30: "Hill", "0103" + "aa" * 30: "Other"}
    assert [(r["name"], r["shared"]) for r in rows(reports, one)] == [("Hill", False)]
    two = one | {"0102" + "bb" * 30: "Twin"}
    assert [(r["name"], r["shared"]) for r in rows(reports, two)] == [(None, True)]


def test_other_kinds_are_left_alone_and_names_not_looked_up_for_nothing() -> None:
    _, reports = made()
    reports.heard(("private", FAMILY), Message(TEST, b"hi", 1), None)

    def never() -> dict[str, str]:
        raise AssertionError("asked for names with nothing to name")

    assert reports.snapshot(CHANNELS, never) == []


def test_the_console_gives_them_and_the_page_never_holds_their_text(tmp_path: Path) -> None:
    settings = load_settings(settings_file(tmp_path))
    keys = ChannelKeys(tmp_path / "c.json")
    keys.add("Family")
    link = DataLink(keys, NodeKeys(list), peers=[])
    console = Console(FakeManager(), settings, airtime_used_s=lambda: 0.0, data=link)
    data = compact_from(b"\xbe\xef", {"status": "need help"})
    link.heard(carriers.to_channel(COMPACT, data, 1, keys.key("Family"))[0], -90, 5.0)
    snapshot = console.snapshot()
    (row,) = snapshot["data"]["reports"]
    assert (row["sender"], row["channel"], row["status"]) == ("beef", "Family", "need help")
    page = console_body(snapshot, "token", "v1", editable=True)
    assert 'data-list="reports"' in page
    assert "beef" not in page and "need help" not in page
    assert keys.key("Family").hex() not in str(snapshot)


def test_our_own_nodes_and_contacts_are_named_from_the_running_roles(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        h.data.channels.add("Family")
        settings = load_settings(settings_file(tmp_path))
        console = Console(h.manager, settings, airtime_used_s=lambda: 0.0, data=h.data)
        console.role_names = lambda: ["bot", "two", "other"]  # type: ignore[method-assign]
        said = {"kind": "compact", "status": "ok", "channel": "Family"}
        assert (await h.call("POST", "/v1/data", said))[0] == 200
        data = compact_from(FRIEND_KEY, {"status": "arrived"})
        h.radio.hear(carriers.to_channel(COMPACT, data, 9, h.data.channels.key("Family"))[0])
        shown = [(r["sender"], r["name"]) for r in console.reports()]
        assert shown == [
            (FRIEND_KEY[:2].hex(), "Friend"),
            (key_of("bot")[:2].hex(), "bot node"),
        ]

    run(tmp_path, body)
