"""Item 18, AC8: floods avoided and relays skipped this hour, on the console."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from banshee_v import service
from banshee_v.build import build_roles
from banshee_v.send_rules import DirectSends, HeardFloods, RelayLimits
from banshee_v.service import on_sent_by
from banshee_v.settings import load_settings
from banshee_v.web.console import Console
from banshee_v.web.console_page import console_body
from test_repeater_role import add_repeater
from test_repeater_role import setup as repeater_settings
from test_repeater_rule import STRANGER, Clock, advert
from test_route_map import as_route, via
from test_service import ServiceRadio, settings_for
from test_web_console import FakeManager

THEIRS = advert(STRANGER, "stranger")
FLOOD, DIRECT, REGION_FLOOD, REGION_DIRECT = 0x01, 0x02, 0x00, 0x03
TXT_MSG, ACK, ADVERT, GRP_TXT, TRACE = 0x02, 0x03, 0x04, 0x05, 0x09


def packet(route: int, kind: int) -> bytes:
    return as_route(THEIRS, route, kind)


@pytest.mark.parametrize("kind", [0x00, 0x01, TXT_MSG, ACK, 0x07, 0x08])
def test_a_message_sent_direct_is_a_flood_avoided(kind: int) -> None:
    sends = DirectSends()
    sends.note(packet(DIRECT, kind))
    assert sends.count() == 1


@pytest.mark.parametrize(
    "sent",
    [
        packet(FLOOD, TXT_MSG),
        packet(DIRECT, ADVERT),  # Zero-hop: only ever for the neighbours.
        packet(DIRECT, TRACE),  # Always direct.
        packet(FLOOD, GRP_TXT),
        b"\xff",
    ],
)
def test_floods_and_packets_that_never_flood_are_not_counted(sent: bytes) -> None:
    sends = DirectSends()
    sends.note(sent)
    assert sends.count() == 0


def test_floods_avoided_are_counted_for_an_hour() -> None:
    clock = Clock()
    sends = DirectSends(clock)
    sends.note(packet(DIRECT, TXT_MSG))
    clock.now += 3599
    assert sends.count() == 1
    clock.now += 2
    assert sends.count() == 0


def test_only_our_own_packets_count_not_those_a_repeater_passes_on() -> None:
    sends = DirectSends()
    echoed: list[str] = []
    note = on_sent_by(lambda role, _: echoed.append(role), sends, lambda role: role == "relay")
    note("relay", packet(DIRECT, TXT_MSG))
    assert sends.count() == 0
    note("companion", packet(DIRECT, TXT_MSG))
    assert sends.count() == 1
    assert echoed == ["relay", "companion"]  # Echo tracking still sees every send.


def test_every_packet_sent_is_offered_as_banshee_v_data() -> None:
    offered: list[str] = []
    note = on_sent_by(
        None, DirectSends(), lambda role: role == "relay", lambda role, _: offered.append(role)
    )
    note("relay", packet(DIRECT, TXT_MSG))
    note("companion", packet(DIRECT, TXT_MSG))
    assert offered == ["relay", "companion"]


def test_each_skipped_relay_is_logged_with_its_reason(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="banshee_v")
    heard = HeardFloods()
    wanted = RelayLimits(1, heard)
    assert not wanted(via(THEIRS, "5a", "e1"))
    heard.heard(THEIRS)
    heard.heard(via(THEIRS, "5a"))
    assert not wanted(via(THEIRS, "e1"))
    assert [r.getMessage() for r in caplog.records] == [
        "relay skipped: past the 1-hop limit",
        "relay skipped: another repeater has passed it on",
    ]


class Manager(FakeManager):
    def __init__(self, roles: dict[str, Any]) -> None:
        super().__init__()
        self._built = roles

    def role(self, name: str) -> Any:
        return self._built.get(name)


def test_the_console_shows_floods_avoided_and_relays_skipped(tmp_path: Path) -> None:
    path = repeater_settings(tmp_path)
    add_repeater(path)
    settings = load_settings(path)
    roles: dict[str, Any] = dict(build_roles(settings))
    assert roles["companion"] is not None
    assert roles["room"].relays_skipped() is None
    roles["relay"]._wanted(via(THEIRS, "5a", "6b", "7c", "8d", "e1"))
    console = Console(
        Manager(roles), settings, airtime_used_s=lambda: 0.0, floods_avoided=lambda _: 3
    )
    snapshot = console.snapshot()
    assert snapshot["relays"] == {
        "floods_avoided": 3,
        "skipped": {"hop_limit": 1, "already_relayed": 0},
    }
    page = console_body(snapshot, "token")
    for field in ("floods-avoided", "relays-skipped"):
        assert f'data-f="{field}"' in page


def test_with_no_repeater_the_skips_are_none(tmp_path: Path) -> None:
    settings = load_settings(repeater_settings(tmp_path))
    console = Console(None, settings, airtime_used_s=lambda: 0.0)
    assert console.snapshot()["relays"] == {"floods_avoided": 0, "skipped": None}


def test_a_direct_send_reaches_the_console_through_the_running_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    consoles: list[Console] = []

    class Kept(Console):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            consoles.append(self)

    monkeypatch.setattr(service, "Console", Kept)
    stop, ready = asyncio.Event(), asyncio.Event()

    async def body() -> None:
        task = asyncio.create_task(
            service.run_service(
                settings_for(tmp_path),
                radio_factory=lambda _: ServiceRadio(),
                stop=stop,
                notify=lambda note: ready.set() if note == "READY=1" else None,
            )
        )
        await asyncio.wait_for(ready.wait(), 5)
        switch: Any = consoles[0]._manager._switch  # type: ignore[union-attr]
        assert (await switch.transmit("companion", packet(DIRECT, TXT_MSG))).sent
        assert (await switch.transmit("companion", packet(FLOOD, TXT_MSG))).sent
        assert consoles[0].snapshot()["relays"] == {"floods_avoided": 1, "skipped": None}
        assert consoles[0].snapshot()["savings"]["day"]["floods_avoided"] == 1
        assert 0.1 < consoles[0].data._airtime_s(21) < 1  # For the savings panel.
        stop.set()
        await task

    asyncio.run(body())
