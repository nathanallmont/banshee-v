"""Item 30: find the repeaters in range, check the signal to one, and flood adverts hourly."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet
from openhop_core.protocol.packet_builder import PacketBuilder

from banshee_v import service
from banshee_v.classes import BULK, classify
from banshee_v.files import write_atomic
from banshee_v.repeater_checks import (
    CHECK_GAP_S,
    CHECK_WINDOW_S,
    FIND_GAP_S,
    FIND_WINDOW_S,
    KEEP_S,
    MAX_REPEATERS,
    CheckRefusedError,
    RepeaterChecks,
    signal_levels,
)
from banshee_v.roles import AdvertRefusedError
from banshee_v.route_map import RouteMap
from banshee_v.settings import load_settings
from banshee_v.switch import TxResult
from banshee_v.web.console import Console
from banshee_v.web.console_page import console_body
from test_advert import AdvertRole
from test_repeater_rule import REPEATER, STRANGER, Clock, relayed
from test_roles import Clock as RoleClock
from test_roles import run, settle
from test_roles import setup as roles_setup
from test_service import ServiceRadio, settings_for
from test_web_console import FakeManager, settings_file
from test_web_console import run as run_web

KEY = bytes(REPEATER.get_public_key())
OTHER = bytes(STRANGER.get_public_key())
IS_REPEATER, IS_ROOM = 0x02, 0x03


class Air:
    """Takes what is sent, and says what became of it."""

    def __init__(self, result: TxResult | None = None) -> None:
        self.sent: list[bytes] = []
        self.result: TxResult | None = result or TxResult("sent")

    async def __call__(self, packet: bytes) -> TxResult | None:
        self.sent.append(packet)
        await asyncio.sleep(0)
        return self.result


def made(**more: Any) -> tuple[Clock, RepeaterChecks, Air]:
    clock = Clock()
    start = clock.now
    wall = 1_765_000_000.0  # 2025-12-06T05:46:40Z
    checks = RepeaterChecks(clock=clock, wall=lambda: wall + clock.now - start, **more)
    return clock, checks, Air()


def parsed(data: bytes) -> Packet:
    packet = Packet()
    packet.read_from(data)
    return packet


def tag_of(request: bytes) -> int:
    return int.from_bytes(bytes(parsed(request).payload)[2:6], "little")


def answer(
    request: bytes, key: bytes = KEY, *, snr: float = 5.25, kind: int = 2, tag: int | None = None
) -> bytes:
    wanted = tag_of(request) if tag is None else tag
    return bytes(PacketBuilder.create_discovery_response(wanted, kind, snr, key).write_to())


def returned(trace: bytes, snr: float = -3.5) -> bytes:
    """The trace as the repeater sends it back: the signal it heard added to the path."""
    packet = parsed(trace)
    packet.path = bytearray([int(snr * 4) & 0xFF])
    packet.path_len = 1
    return bytes(packet.write_to())


def repeater_advert(who: LocalIdentity = REPEATER, name: str = "Hill", kind: int = 2) -> bytes:
    from openhop_core.protocol.constants import ADVERT_FLAG_HAS_NAME

    flags = kind | ADVERT_FLAG_HAS_NAME
    return bytes(PacketBuilder.create_advert(local_identity=who, name=name, flags=flags).write_to())


# AC1: find.


def test_find_sends_one_request_for_repeaters_and_lists_who_answers() -> None:
    _, checks, air = made()
    asyncio.run(checks.find(air))
    assert len(air.sent) == 1
    request = parsed(air.sent[0])
    assert request.is_route_direct() and request.get_path_hash_count() == 0  # Never passed on.
    assert bytes(request.payload)[:2] == b"\x80\x04"
    assert len(request.payload) == 6
    assert checks.snapshot()["finding"] is True
    checks.heard(answer(air.sent[0]), -90, 7.0)
    seen = checks.snapshot()
    assert seen["answered"] == 1
    assert seen["repeaters"] == [
        {
            "key": KEY.hex(),
            "name": None,
            "heard_us": 5.25,
            "heard_us_at": "05:46:40 UTC",
            "we_heard": 7.0,
            "we_heard_at": "05:46:40 UTC",
        }
    ]


def test_find_ends_after_its_window_and_the_same_answer_counts_once() -> None:
    clock, checks, air = made()
    asyncio.run(checks.find(air))
    checks.heard(answer(air.sent[0]), -90, 7.0)
    checks.heard(answer(air.sent[0]), -90, 7.0)
    clock.now += FIND_WINDOW_S
    assert checks.snapshot()["finding"] is False
    checks.heard(answer(air.sent[0], OTHER), -90, 7.0)  # Late.
    assert checks.snapshot()["answered"] == 1
    assert len(checks.snapshot()["repeaters"]) == 1


def test_nothing_asked_reads_as_nothing() -> None:
    _, checks, _ = made()
    assert checks.snapshot() == {
        "finding": False,
        "answered": None,
        "asked_at": None,
        "check": None,
        "repeaters": [],
    }


# AC2: check.


def known(**more: Any) -> tuple[Clock, RepeaterChecks, Air]:
    clock, checks, air = made(**more)
    checks.heard(repeater_advert(), -90, 6.0)
    return clock, checks, air


def test_check_sends_one_trace_to_that_repeater_and_shows_both_signals() -> None:
    _, checks, air = known()
    asyncio.run(checks.check(KEY.hex(), air))
    trace = parsed(air.sent[0])
    assert trace.get_payload_type() == 0x09 and trace.is_route_direct()
    assert bytes(trace.payload)[8:] == b"\x02" + KEY[:4]
    assert checks.snapshot()["check"]["state"] == "waiting"
    checks.heard(returned(air.sent[0]), -80, 9.5)
    assert checks.snapshot()["check"] == {
        "key": KEY.hex(),
        "name": "Hill",
        "state": "answered",
        "heard_us": -3.5,
        "we_heard": 9.5,
        "at": "05:46:40 UTC",
    }
    assert checks.snapshot()["repeaters"][0]["heard_us"] == -3.5


def test_check_with_no_answer_says_so() -> None:
    clock, checks, air = known()
    asyncio.run(checks.check(KEY.hex(), air))
    clock.now += CHECK_WINDOW_S
    assert checks.snapshot()["check"]["state"] == "no answer"
    checks.heard(returned(air.sent[0]), -80, 9.5)
    assert checks.snapshot()["check"]["state"] == "no answer"


@pytest.mark.parametrize("key", ["", "zz", KEY.hex()[:8], OTHER.hex(), "../x"])
def test_an_unknown_repeater_is_refused_and_nothing_sent(key: str) -> None:
    _, checks, air = known()
    with pytest.raises(CheckRefusedError, match="not on the list"):
        asyncio.run(checks.check(key, air))
    assert air.sent == []


# AC3: the list.


def test_only_repeaters_whose_own_advert_came_directly_are_listed() -> None:
    _, checks, _ = made()
    checks.heard(repeater_advert(kind=IS_ROOM), -90, 6.0)
    checks.heard(relayed(repeater_advert(STRANGER, "Far")), -90, 6.0)
    assert checks.snapshot()["repeaters"] == []
    checks.heard(repeater_advert(), -90, 6.0)
    listed = checks.snapshot()["repeaters"]
    assert [(r["name"], r["we_heard"], r["heard_us"]) for r in listed] == [("Hill", 6.0, None)]


def test_a_name_from_a_relayed_advert_names_a_repeater_that_answers() -> None:
    _, checks, air = made()
    checks.heard(relayed(repeater_advert()), -90, 6.0)
    asyncio.run(checks.find(air))
    checks.heard(answer(air.sent[0]), -90, 7.0)
    assert checks.snapshot()["repeaters"][0]["name"] == "Hill"


def test_a_later_advert_keeps_when_the_repeater_last_heard_us() -> None:
    clock, checks, air = made()
    asyncio.run(checks.find(air))
    checks.heard(answer(air.sent[0]), -90, 7.0)
    clock.now += 60
    checks.heard(repeater_advert(), -90, 2.0)
    [one] = checks.snapshot()["repeaters"]
    assert (one["heard_us"], one["heard_us_at"]) == (5.25, "05:46:40 UTC")
    assert (one["we_heard"], one["we_heard_at"]) == (2.0, "05:47:40 UTC")


def test_repeaters_are_dropped_after_a_day_and_the_list_has_a_limit() -> None:
    clock, checks, air = made()
    asyncio.run(checks.find(air))
    for n in range(MAX_REPEATERS + 5):
        checks.heard(answer(air.sent[0], n.to_bytes(32, "big")), -90, 7.0)
    keys = {r["key"] for r in checks.snapshot()["repeaters"]}
    assert len(keys) == MAX_REPEATERS and (0).to_bytes(32, "big").hex() not in keys
    clock.now += KEEP_S
    assert checks.snapshot()["repeaters"] == []


# AC4: limits.


def test_find_once_in_ten_minutes_and_check_once_a_minute() -> None:
    clock, checks, air = known()
    asyncio.run(checks.find(air))
    asyncio.run(checks.check(KEY.hex(), air))  # Each has its own limit.
    clock.now += CHECK_GAP_S - 1
    with pytest.raises(CheckRefusedError, match="once a minute; try again in 1 s"):
        asyncio.run(checks.check(KEY.hex(), air))
    with pytest.raises(CheckRefusedError, match="once in 10 minutes; try again in 10 min"):
        asyncio.run(checks.find(air))
    clock.now += 1
    asyncio.run(checks.check(KEY.hex(), air))
    clock.now += FIND_GAP_S - CHECK_GAP_S
    asyncio.run(checks.find(air))
    assert len(air.sent) == 4


def test_two_presses_at_once_send_one_packet() -> None:
    _, checks, air = known()

    async def twice(press: Callable[[], Awaitable[None]]) -> Any:
        return await asyncio.gather(press(), press(), return_exceptions=True)

    for press in (lambda: checks.find(air), lambda: checks.check(KEY.hex(), air)):
        air.sent.clear()
        first, second = asyncio.run(twice(press))
        assert first is None and isinstance(second, CheckRefusedError)
        assert len(air.sent) == 1


def test_a_refused_send_gives_the_reason_and_does_not_use_up_the_limit() -> None:
    _, checks, air = known()
    air.result = TxResult("over_budget", wait_s=30)
    with pytest.raises(CheckRefusedError, match="airtime share is used up; try again in 30 s"):
        asyncio.run(checks.find(air))
    with pytest.raises(CheckRefusedError, match="airtime share"):
        asyncio.run(checks.check(KEY.hex(), air))
    seen = checks.snapshot()
    assert seen["finding"] is False and seen["answered"] is None and seen["check"] is None
    air.result = TxResult("sent")
    asyncio.run(checks.find(air))
    asyncio.run(checks.check(KEY.hex(), air))


def test_a_send_that_raises_does_not_use_up_the_limit() -> None:
    _, checks, air = made()

    async def broken(packet: bytes) -> TxResult | None:
        raise OSError("gone")

    with pytest.raises(OSError):
        asyncio.run(checks.find(broken))
    asyncio.run(checks.find(air))


def test_a_send_held_for_a_quiet_channel_is_waited_for() -> None:
    clock, checks, air = known(held_s=60.0)
    air.result = TxResult("held")
    asyncio.run(checks.find(air))
    asyncio.run(checks.check(KEY.hex(), air))
    clock.now += 60 + CHECK_WINDOW_S - 1
    checks.heard(answer(air.sent[0]), -90, 7.0)
    checks.heard(returned(air.sent[1]), -90, 7.0)
    assert checks.snapshot()["answered"] == 1
    assert checks.snapshot()["check"]["state"] == "answered"


# AC5, AC6: sent as a role, through the switch.


def test_both_packets_are_bulk() -> None:
    _, checks, air = known()
    asyncio.run(checks.find(air))
    asyncio.run(checks.check(KEY.hex(), air))
    assert [classify(packet) for packet in air.sent] == [BULK, BULK]


def test_no_role_running_is_refused_at_once() -> None:
    _, checks, air = made()
    air.result = None
    with pytest.raises(CheckRefusedError, match="no role is running"):
        asyncio.run(checks.find(air))


def test_the_manager_sends_as_a_running_repeater_first() -> None:
    class Repeater(AdvertRole):
        def relays_skipped(self) -> dict[str, int]:
            return {}

    async def main() -> None:
        radio, switch, manager, _ = roles_setup(RoleClock())
        manager._roles["a"], manager._roles["b"] = AdvertRole(), Repeater()
        await switch.start()
        assert await manager.send_check(b"\x11" * 10) is None
        assert radio.sent == []
        await manager.start("a")
        await settle()
        result = await manager.send_check(b"\x11" * 10)
        assert result is not None and result.sent
        await manager.start("b")
        await settle()
        await manager.send_check(b"\x11" * 10)
        health = manager.health()
        assert (health["a"]["packets_out"], health["b"]["packets_out"]) == (1, 1)
        assert health["b"]["airtime_s"] > 0
        await manager.stop_all()
        await switch.stop()

    run(main)


# AC7: only answers to our own request.


def test_answers_that_are_not_ours_are_ignored() -> None:
    _, checks, air = known()
    unasked = PacketBuilder.create_discovery_response(7, 2, 5.0, OTHER).write_to()
    checks.heard(bytes(unasked), -90, 7.0)
    asyncio.run(checks.find(air))
    request = air.sent[0]
    checks.heard(answer(request, OTHER, tag=tag_of(request) ^ 1), -90, 7.0)
    checks.heard(answer(request, OTHER, kind=IS_ROOM), -90, 7.0)
    checks.heard(answer(request, OTHER[:8]), -90, 7.0)
    checks.heard(request, -90, 7.0)
    checks.heard(b"\xff", -90, 7.0)
    checks.heard(b"", None, None)
    assert checks.snapshot()["answered"] == 0
    asyncio.run(checks.check(KEY.hex(), air))
    trace = air.sent[1]
    checks.heard(trace, -90, 7.0)  # Not yet through the repeater.
    forged = parsed(returned(trace))
    forged.payload = bytearray(b"\x00" * 4 + bytes(forged.payload)[4:])
    checks.heard(bytes(forged.write_to()), -90, 7.0)
    assert checks.snapshot()["check"]["state"] == "waiting"


def test_missing_signal_readings_read_as_unknown() -> None:
    _, checks, air = made()
    asyncio.run(checks.find(air))
    checks.heard(answer(air.sent[0], snr=0.0), None, None)
    [one] = checks.snapshot()["repeaters"]
    assert one["we_heard"] is None and one["heard_us"] == 0.0


# AC8: flood adverts once an hour.


def test_a_flood_advert_goes_once_an_hour_but_a_rename_and_zero_hop_still_go() -> None:
    async def main() -> None:
        clock = RoleClock()
        _, switch, manager, _ = roles_setup(clock)
        role = AdvertRole()
        manager._roles["a"] = role
        await switch.start()
        await manager.start("a")
        await settle()
        await manager.advert("a", True)
        clock.now += 60
        with pytest.raises(AdvertRefusedError, match="one mesh advert an hour; try again in 59 m"):
            await manager.advert("a", True)
        await manager.advert("a", False)
        clock.now += 60
        await manager.advert("a", True, renamed=True)
        clock.now += 3599
        with pytest.raises(AdvertRefusedError, match="an hour; try again in 1 s"):
            await manager.advert("a", True)
        clock.now += 1
        await manager.advert("a", True)
        assert role.floods == [True, False, True, True]
        await manager.stop_all()
        await switch.stop()

    run(main)


def test_a_refused_flood_does_not_use_up_the_hour_and_two_at_once_send_one() -> None:
    class Slow(AdvertRole):
        result = TxResult("failed")

        async def advert(self, flood: bool) -> TxResult | None:
            self.floods.append(flood)
            await asyncio.sleep(0)
            return self.result

    async def main() -> None:
        _, switch, manager, _ = roles_setup(RoleClock())
        role = Slow()
        manager._roles["a"] = role
        await switch.start()
        await manager.start("a")
        await settle()
        with pytest.raises(AdvertRefusedError, match="did not send"):
            await manager.advert("a", True)
        role.result = TxResult("sent")
        first, second = await asyncio.gather(
            manager.advert("a", True), manager.advert("a", True), return_exceptions=True
        )
        assert first is None and isinstance(second, AdvertRefusedError)
        assert role.floods == [True, True]
        await manager.stop_all()
        await switch.stop()

    run(main)


# AC9: the route map.


def test_answers_add_their_signal_to_the_route_map() -> None:
    clock = Clock()
    routes = RouteMap(clock=clock, wall=lambda: 0.0)
    _, checks, air = made(on_neighbour=routes.neighbour)
    routes.heard(relayed(repeater_advert()), -90, 1.0)
    asyncio.run(checks.find(air))
    checks.heard(answer(air.sent[0]), -90, 7.0)
    checks.heard(answer(air.sent[0], OTHER), -90, None)
    nodes = {node["key"]: node for node in routes.report()["nodes"]}
    assert (nodes[KEY.hex()]["name"], nodes[KEY.hex()]["hops"]) == ("Hill", 0)
    assert nodes[KEY.hex()]["snr"] == 7.0
    assert nodes[OTHER.hex()]["name"] is None
    links = {(link["from"], link["to"]): link["snr"] for link in routes.report()["links"]}
    assert links[(KEY.hex(), "banshee-v")] == 7.0


# AC10: the screen.


def test_the_buttons_need_sign_in_and_token_and_are_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="banshee_v")
    manager = FakeManager()
    checks = RepeaterChecks()
    checks.heard(repeater_advert(name="<b>Hill</b>"), -90, 6.0)

    async def body(client: Any, token: str, home: str) -> None:
        for action in ("/checks/find", "/checks/signal"):
            assert f'action="{action}"' in home
            refused = await client.post(action, data={"csrf": "wrong", "repeater": KEY.hex()})
            assert refused.status == 403
        assert manager.checked == []
        ask = {"csrf": token, "repeater": KEY.hex()}
        assert (await client.post("/checks/find", data=ask)).status == 200
        assert (await client.post("/checks/signal", data=ask)).status == 200
        assert len(manager.checked) == 2
        again = await client.post("/checks/find", data=ask)
        assert again.status == 409
        assert "try again in" in (await again.json())["message"]
        unknown = await client.post("/checks/signal", data={"csrf": token})
        assert unknown.status == 409
        await client.post("/sign-out", data={"csrf": token})
        assert (await client.post("/checks/find", data=ask)).status == 401

    run_web(tmp_path, body, manager, checks=checks)
    text = caplog.text
    assert "admin asked which repeaters are in range from 127.0.0.1" in text
    assert "admin checked the signal to a repeater from 127.0.0.1" in text


def test_answers_are_logged_by_key_not_by_name(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="banshee_v")
    _, checks, air = known()
    asyncio.run(checks.find(air))
    checks.heard(answer(air.sent[0]), -90, 7.0)
    asyncio.run(checks.check(KEY.hex(), air))
    checks.heard(returned(air.sent[1]), -90, None)
    assert [r.getMessage() for r in caplog.records] == [
        f"repeater {KEY.hex()[:8]} is in range: heard us at 5.2 dB, heard here at 7.0 dB",
        f"repeater {KEY.hex()[:8]} answered a signal check: "
        "heard us at -3.5 dB, heard here at an unknown level",
    ]


def test_the_page_never_holds_a_repeaters_name(tmp_path: Path) -> None:
    """Names are other people's text: the script puts them in as text, never as markup."""
    checks = RepeaterChecks()
    checks.heard(repeater_advert(name="<b>Hill</b>"), -90, 6.0)
    settings = load_settings(settings_file(tmp_path))
    console = Console(FakeManager(), settings, airtime_used_s=lambda: 0.0, checks=checks)
    snapshot = console.snapshot()
    assert snapshot["checks"]["repeaters"][0]["name"] == "<b>Hill</b>"
    assert "Hill" not in console_body(snapshot, "token")


def test_before_the_radio_starts_a_check_is_refused(tmp_path: Path) -> None:
    settings = load_settings(settings_file(tmp_path))
    console = Console(None, settings, airtime_used_s=lambda: 0.0, checks=RepeaterChecks())
    with pytest.raises(CheckRefusedError, match="radio has not started"):
        asyncio.run(console.find_repeaters())


def test_find_works_through_the_running_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    consoles: list[Console] = []

    class Kept(Console):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            consoles.append(self)

    monkeypatch.setattr(service, "Console", Kept)
    stop, ready, radio = asyncio.Event(), asyncio.Event(), ServiceRadio()

    async def main() -> None:
        task = asyncio.create_task(
            service.run_service(
                settings_for(tmp_path),
                radio_factory=lambda _: radio,
                stop=stop,
                notify=lambda note: ready.set() if note == "READY=1" else None,
            )
        )
        await asyncio.wait_for(ready.wait(), 5)
        await consoles[0].find_repeaters()
        [request] = [p for p in radio.sent if parsed(p).get_payload_type() == 0x0B]
        radio.hear(answer(request), -90, 7.0)
        assert consoles[0].snapshot()["checks"]["answered"] == 1
        await consoles[0].check_signal(KEY.hex())
        radio.hear(returned(radio.sent[-1]), -90, 7.0)
        assert consoles[0].snapshot()["checks"]["check"]["state"] == "answered"
        stop.set()
        await task

    asyncio.run(main())


# AC13 to AC16: names kept.


def names_in(checks: RepeaterChecks) -> list[Any]:
    return [one["name"] for one in checks.snapshot()["repeaters"]]


def test_names_outlast_a_restart(tmp_path: Path) -> None:
    file = tmp_path / "state" / "names.json"

    async def main() -> None:
        _, checks, _ = made()
        checks.keep_names_in(file)
        saving = asyncio.create_task(checks.keep_names_saved(0.01))
        checks.heard(repeater_advert(name="Hill \u26f0"), -90, 7.0)
        for _ in range(200):
            await asyncio.sleep(0.01)
            if file.exists():
                break
        assert "Hill \u26f0" in file.read_text("utf-8")
        written = file.stat().st_mtime_ns
        checks.heard(repeater_advert(name="Hill \u26f0"), -90, 7.0)  # Nothing new to write.
        await asyncio.sleep(0.1)
        assert file.stat().st_mtime_ns == written
        saving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await saving

        _, after, air = made()
        after.keep_names_in(file)
        await after.find(air)
        after.heard(answer(air.sent[0]), -90, 7.0)
        assert names_in(after) == ["Hill \u26f0"]

    asyncio.run(main())


def test_a_clean_stop_saves_the_last_name(tmp_path: Path) -> None:
    async def main() -> None:
        _, checks, _ = made()
        checks.keep_names_in(tmp_path / "names.json")
        saving = asyncio.create_task(checks.keep_names_saved(3600))
        checks.heard(repeater_advert(name="Hill"), -90, 7.0)
        await asyncio.sleep(0.05)  # Into its wait before the write.
        assert not (tmp_path / "names.json").exists()
        saving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await saving
        assert "Hill" in (tmp_path / "names.json").read_text("utf-8")

    asyncio.run(main())


@pytest.mark.parametrize(
    "text", ["{", "[]", '{"ab": "Hill"}', '{"' + "zz" * 32 + '": "x"}', '{"' + "ab" * 32 + '": 1}']
)
def test_a_damaged_names_file_is_logged_and_starts_empty(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, text: str
) -> None:
    file = tmp_path / "names.json"
    file.write_text(text, "utf-8")
    _, checks, _ = made()
    checks.keep_names_in(file)
    assert "damaged" in caplog.text
    checks.heard(repeater_advert(name="Hill"), -90, 7.0)
    assert names_in(checks) == ["Hill"]


def test_a_names_file_that_cannot_be_written_is_tried_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    tries: list[int] = []

    def fails_once(*args: Any, **more: Any) -> None:
        tries.append(1)
        if len(tries) == 1:
            raise OSError("disk full")
        write_atomic(*args, **more)

    monkeypatch.setattr("banshee_v.repeater_checks.write_atomic", fails_once)

    async def main() -> None:
        _, checks, _ = made()
        checks.keep_names_in(tmp_path / "names.json")
        saving = asyncio.create_task(checks.keep_names_saved(0.01))
        checks.heard(repeater_advert(name="Hill"), -90, 7.0)
        for _ in range(200):
            await asyncio.sleep(0.01)
            if (tmp_path / "names.json").exists():
                break
        assert "Hill" in (tmp_path / "names.json").read_text("utf-8")
        assert "could not be saved" in caplog.text
        saving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await saving

    asyncio.run(main())


def test_a_contact_names_a_repeater_until_its_advert_is_heard() -> None:
    _, checks, air = made()
    checks.contact_name = {KEY.hex(): "From contacts"}.get
    asyncio.run(checks.find(air))
    checks.heard(answer(air.sent[0]), -90, 7.0)
    assert names_in(checks) == ["From contacts"]
    asyncio.run(checks.check(KEY.hex(), air))
    assert checks.snapshot()["check"]["name"] == "From contacts"
    checks.heard(repeater_advert(name="Heard"), -90, 7.0)
    assert names_in(checks) == ["Heard"]


def test_the_service_keeps_names_and_reads_a_companions_contacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    consoles: list[Console] = []

    class Kept(Console):
        def __init__(self, *args: Any, **more: Any) -> None:
            super().__init__(*args, **more)
            consoles.append(self)

    monkeypatch.setattr(service, "Console", Kept)
    settings = replace(settings_for(tmp_path), marked_nodes_file=tmp_path / "state" / "marked.json")
    names = tmp_path / "state" / "repeater-names.json"

    async def one_run(during: Callable[[Console, ServiceRadio], Awaitable[None]]) -> None:
        stop, ready, radio = asyncio.Event(), asyncio.Event(), ServiceRadio()
        task = asyncio.create_task(
            service.run_service(
                settings,
                radio_factory=lambda _: radio,
                stop=stop,
                notify=lambda note: ready.set() if note == "READY=1" else None,
            )
        )
        await asyncio.wait_for(ready.wait(), 5)
        await during(consoles[-1], radio)
        stop.set()
        await task

    async def first(console: Console, radio: ServiceRadio) -> None:
        radio.hear(repeater_advert(name="Hill"), -90, 7.0)
        assert names_in(console.checks) == ["Hill"]
        # The companion heard the same advert, so it has the repeater as a contact.
        role = console._manager.role("companion")  # type: ignore[union-attr]
        for _ in range(200):
            await asyncio.sleep(0.01)
            if role.contact_name(KEY.hex()):
                break
        assert role.contact_name(KEY.hex()) == "Hill"
        console.checks._names.clear()
        assert names_in(console.checks) == ["Hill"]
        console.checks.heard(repeater_advert(name="Hill"), -90, 7.0)

    async def second(console: Console, radio: ServiceRadio) -> None:
        console.checks.contact_name = lambda _: None  # From the file alone.
        await console.find_repeaters()
        [request] = [p for p in radio.sent if parsed(p).get_payload_type() == 0x0B]
        radio.hear(answer(request), -90, 7.0)
        assert names_in(console.checks) == ["Hill"]

    asyncio.run(one_run(first))
    assert "Hill" in names.read_text("utf-8")
    asyncio.run(one_run(second))


@pytest.mark.parametrize(
    ("spreading_factor", "good", "ok"), [(7, 2.5, -2.5), (8, 0.0, -5.0), (12, -10.0, -15.0)]
)
def test_signal_words_follow_the_spreading_factor(
    spreading_factor: int, good: float, ok: float
) -> None:
    assert signal_levels(spreading_factor) == {"good": good, "ok": ok}


def test_the_console_judges_signals_by_the_radios_own_spreading_factor(tmp_path: Path) -> None:
    settings = load_settings(settings_file(tmp_path))
    settings = replace(settings, lora=replace(settings.lora, spreading_factor=9))
    shown = Console(FakeManager(), settings, airtime_used_s=lambda: 0.0).snapshot()
    assert shown["signal_levels"] == signal_levels(9)
