"""Item 18, AC6 and AC7: how far, and how often, the repeater passes a flood on."""

from __future__ import annotations

import asyncio
import tomllib
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.packet import Packet

from banshee_v import edits
from banshee_v.build import build_roles
from banshee_v.listen import ListenRules
from banshee_v.send_rules import HEARD_FLOODS, HeardFloods, RelayLimits
from banshee_v.service import on_heard
from banshee_v.settings import load_settings
from test_listen_before_talk import ListeningRadio, make, until
from test_repeater_role import add_repeater
from test_repeater_role import setup as repeater_settings
from test_repeater_rule import COMPANION, STRANGER, Clock, advert
from test_route_map import as_route, via
from test_settings_keys import GOOD, GUEST, write
from test_virtual_modem import client, teardown, wait_for
from test_virtual_modem import setup as modem_setup

US = "e1"  # Our repeater's path hash.
THEIRS = advert(STRANGER, "stranger")


def limits(max_hops: int = 4) -> tuple[Clock, HeardFloods, RelayLimits]:
    clock = Clock()
    heard = HeardFloods(clock)
    return clock, heard, RelayLimits(max_hops, heard, clock=clock)


# AC6: a flood is relayed only while its hop count is under the limit.


@pytest.mark.parametrize(("hops", "relayed"), [(0, True), (3, True), (4, False), (5, False)])
def test_ac6_a_flood_at_the_hop_limit_is_not_relayed_and_is_counted(
    hops: int, relayed: bool
) -> None:
    _, heard, wanted = limits(4)
    theirs = via(THEIRS, *["5a", "6b", "7c", "8d", "9e"][:hops])
    heard.heard(theirs)
    assert wanted(via(theirs, US)) is relayed
    assert wanted.skipped() == {"hop_limit": 0 if relayed else 1, "already_relayed": 0}


def test_ac6_hops_are_counted_not_path_bytes() -> None:
    _, _, wanted = limits(2)
    parsed = Packet()
    parsed.read_from(THEIRS)
    parsed.set_path(bytes.fromhex("5a01e102"), 0x42)  # Two hops of two bytes, ours the second.
    assert wanted(bytes(parsed.write_to()))


def test_ac6_direct_packets_have_no_limit() -> None:
    _, _, wanted = limits(1)
    assert wanted(as_route(via(THEIRS, "5a", "6b", "7c"), 0x02))


# AC7: not when another repeater has already passed the same flood on.


def test_ac7_a_flood_heard_from_a_second_repeater_is_not_relayed() -> None:
    _, heard, wanted = limits()
    first = via(THEIRS, "5a")
    heard.heard(first)
    heard.heard(via(THEIRS, "6b"))
    assert not wanted(via(first, US))
    assert wanted.skipped() == {"hop_limit": 0, "already_relayed": 1}


def test_ac7_a_flood_heard_from_its_sender_then_a_repeater_is_not_relayed() -> None:
    _, heard, wanted = limits()
    heard.heard(THEIRS)
    heard.heard(via(THEIRS, "5a"))
    assert not wanted(via(THEIRS, US))


def test_ac7_the_copy_being_relayed_does_not_count_against_itself() -> None:
    _, heard, wanted = limits()
    first = via(THEIRS, "5a")
    heard.heard(first)
    heard.heard(first)
    heard.heard(THEIRS)  # The sender's own copy, late: still no other repeater.
    assert wanted(via(first, US))


def test_ac7_other_packets_and_direct_copies_do_not_count() -> None:
    _, heard, wanted = limits()
    first = via(THEIRS, "5a")
    heard.heard(first)
    heard.heard(via(advert(COMPANION, "other"), "6b"))
    heard.heard(as_route(via(THEIRS, "6b"), 0x02))
    heard.heard(b"\xff")
    assert wanted(via(first, US))


def test_ac7_what_was_heard_is_forgotten_after_ten_minutes() -> None:
    clock, heard, wanted = limits()
    heard.heard(via(THEIRS, "5a"))
    heard.heard(via(THEIRS, "6b"))
    clock.now += 601
    assert wanted(via(THEIRS, "5a", US))
    heard.heard(advert(COMPANION, "other"))
    assert len(heard) == 1  # The old one is gone from memory too.


def test_the_repeaters_own_packets_are_never_skipped() -> None:
    """Its own advert, echoed by two repeaters, may still go again."""
    _, heard, wanted = limits(1)
    heard.heard(via(THEIRS, "5a"))
    heard.heard(via(THEIRS, "6b"))
    assert wanted(THEIRS)
    assert wanted(b"\xff")  # Unreadable: the send rule's to refuse, not a limit.


def test_skips_are_counted_for_an_hour() -> None:
    clock, _, wanted = limits(1)
    wanted(via(THEIRS, "5a", US))
    clock.now += 3599
    assert wanted.skipped()["hop_limit"] == 1
    clock.now += 2
    assert wanted.skipped()["hop_limit"] == 0


# In the send path: checked when the guest asks, and again just before it goes on the air.


def test_a_skipped_packet_is_answered_as_not_sent_and_never_reaches_the_radio(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def body() -> None:
        _, _, wanted = limits(2)
        radio, switch, modem, port, _ = await modem_setup(wanted=wanted)
        guest = client(port)
        assert await asyncio.to_thread(guest.begin)
        assert await wait_for(lambda: modem.ready)
        assert await guest.send(via(THEIRS, "5a", "6b", US)) is None
        assert await guest.send(via(THEIRS, "5a", US)) is not None
        assert radio.sent == [via(THEIRS, "5a", US)]
        assert modem.refused == 0  # Skipping is normal, not a broken send rule.
        await teardown(switch, modem, guest)

    asyncio.run(body())
    assert "refused by its send rule" not in caplog.text


@pytest.mark.parametrize("max_wait_s", [5.0, 0.02])  # Waiting its turn; put back and held.
def test_ac7_a_copy_heard_while_waiting_for_a_quiet_channel_stops_the_relay(
    max_wait_s: float,
) -> None:
    async def body() -> None:
        _, heard, wanted = limits()
        first = via(THEIRS, "5a")
        heard.heard(first)
        radio = ListeningRadio()
        switch = make(radio, rules=ListenRules(max_wait_s=max_wait_s, retry_s=0.01))
        await switch.start()
        radio.busy = True
        port = switch._ports["room"]
        relay = asyncio.create_task(port.send(via(first, US), wanted=wanted))
        await until(lambda: len(radio.scans) >= 6)
        heard.heard(via(THEIRS, "6b"))  # The busy channel was another repeater passing it on.
        radio.busy = False
        await relay
        await until(lambda: wanted.skipped()["already_relayed"] == 1)
        assert (await switch.transmit("companion", advert(COMPANION, "c"))).sent
        assert radio.sent == [advert(COMPANION, "c")]
        assert port.packets_out == 0
        await switch.stop()

    asyncio.run(body())


def test_a_failing_check_never_stops_a_send() -> None:
    def broken(packet: bytes) -> bool:
        raise RuntimeError("limits broken")

    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio)
        await switch.start()
        assert (await switch.transmit("room", THEIRS, wanted=broken)).sent
        assert (await switch.transmit("room", advert(COMPANION, "c"))).sent
        await switch.stop()

    asyncio.run(body())


def test_every_flood_heard_reaches_the_record() -> None:
    before = len(HEARD_FLOODS)
    on_heard(None)(via(THEIRS, "5a"), -90, 1.0)
    assert len(HEARD_FLOODS) == before + 1


# The setting.


def test_the_hop_limit_is_four_unless_set_and_only_for_a_repeater(tmp_path: Path) -> None:
    path = repeater_settings(tmp_path)
    add_repeater(path)
    settings = load_settings(path)
    assert {r.name: r.max_hops for r in settings.roles} == {
        "companion": None,
        "second": None,
        "room": None,
        "relay": 4,
    }
    text = path.read_text("utf-8")
    path.write_text(text + "max_hops = 7\n", "utf-8")
    assert load_settings(path).roles[-1].max_hops == 7
    limit = build_roles(load_settings(path))["relay"]._wanted  # type: ignore[attr-defined]
    assert limit.max_hops == 7
    for bad in ("0", "65", "2.5", "true", '"4"'):
        path.write_text(text + f"max_hops = {bad}\n", "utf-8")
        with pytest.raises(ValueError, match="max_hops"):
            load_settings(path)


def test_a_room_server_takes_no_hop_limit(tmp_path: Path) -> None:
    text = GOOD.replace("share = 0.04", "share = 0.03") + GUEST + "max_hops = 4\n"
    with pytest.raises(ValueError, match="max_hops is for a repeater"):
        load_settings(write(tmp_path, text))


def test_the_tile_edit_sets_the_hop_limit(tmp_path: Path) -> None:
    path = repeater_settings(tmp_path)
    add_repeater(path)
    raw: dict[str, Any] = tomllib.loads(path.read_text("utf-8"))
    edits.edit_role("relay", max_hops=2)(raw)
    assert raw["roles"][-1]["max_hops"] == 2
