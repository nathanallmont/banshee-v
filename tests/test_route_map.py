"""Item 18, AC1 to AC3 and AC9: the link map built from packets heard, and its file."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet

from banshee_v import route_map
from banshee_v.budget import AirtimeBudget
from banshee_v.files import write_atomic
from banshee_v.route_map import KEEP_S, RouteMap
from banshee_v.service import on_heard, run_service
from banshee_v.settings import load_settings
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_echoes import trace
from test_repeater_rule import COMPANION, REPEATER, STRANGER, Clock, advert, relayed
from test_roles import LORA
from test_service import ServiceRadio
from test_settings_keys import GOOD, write

WALL = 1_765_000_000.0  # 2025-12-06T05:46:40Z
STRANGER_KEY = bytes(STRANGER.get_public_key()).hex()


def made(file: Path | None = None, **more: Any) -> tuple[Clock, RouteMap]:
    clock = Clock()
    start = clock.now
    return clock, RouteMap(file, clock=clock, wall=lambda: WALL + clock.now - start, **more)


def via(packet: bytes, *hops: str) -> bytes:
    for hop in hops:
        packet = relayed(packet, bytes.fromhex(hop))
    return packet


def as_route(packet: bytes, route: int, payload_type: int | None = None) -> bytes:
    parsed = Packet()
    parsed.read_from(packet)
    parsed.header = (parsed.header & ~0x03) | route
    if payload_type is not None:
        parsed.header = (parsed.header & ~0x3C) | (payload_type << 2)
    return bytes(parsed.write_to())


def links(report: dict[str, Any]) -> dict[tuple[str, str], float | None]:
    return {(link["from"], link["to"]): link["snr"] for link in report["links"]}


# AC1: nodes, the repeaters between them, SNR and time last heard.


def test_ac1_an_advert_heard_directly_is_a_node_no_hops_away() -> None:
    _, routes = made()
    routes.heard(advert(STRANGER, "stranger"), -90, 6.5)
    report = routes.report()
    assert report["nodes"] == [
        {
            "key": STRANGER_KEY,
            "name": "stranger",
            "path": [],
            "hops": 0,
            "snr": 6.5,
            "last_heard": "2025-12-06T05:46:40Z",
        }
    ]
    assert links(report) == {(STRANGER_KEY, "banshee-v"): 6.5}


def test_ac1_a_relayed_advert_gives_the_node_its_path_and_every_link_on_it() -> None:
    _, routes = made()
    routes.heard(via(advert(STRANGER, "stranger"), "5a", "6b"), -100, -3.0)
    report = routes.report()
    (node,) = report["nodes"]
    assert (node["path"], node["hops"], node["snr"]) == (["5a", "6b"], 2, -3.0)
    # Only the last link was heard by our own radio, so only it has an SNR.
    assert links(report) == {
        (STRANGER_KEY, "5a"): None,
        ("5a", "6b"): None,
        ("6b", "banshee-v"): -3.0,
    }


def test_ac1_a_flood_that_does_not_name_its_sender_still_shows_the_repeaters() -> None:
    _, routes = made()
    message = as_route(via(advert(STRANGER, "stranger"), "5a", "6b"), 0x01, 0x05)  # Group text.
    routes.heard(message, -100, 2.0)
    report = routes.report()
    assert report["nodes"] == []
    assert links(report) == {("5a", "6b"): None, ("6b", "banshee-v"): 2.0}


def test_ac1_the_best_path_is_the_fewest_hops_then_the_latest() -> None:
    clock, routes = made()
    theirs = advert(STRANGER, "stranger")
    routes.heard(via(theirs, "5a"), -90, 1.0)
    clock.now += 10
    routes.heard(via(theirs, "6b", "7c"), -90, 9.0)
    (node,) = routes.report()["nodes"]
    assert (node["path"], node["snr"]) == (["5a"], 1.0)
    assert node["last_heard"] == "2025-12-06T05:46:50Z"  # The node, by any path.
    routes.heard(via(theirs, "7c"), -90, 2.0)
    (node,) = routes.report()["nodes"]
    assert (node["path"], node["snr"]) == (["7c"], 2.0)


def test_ac1_paths_with_longer_hashes_are_split_by_their_size() -> None:
    _, routes = made()
    parsed = Packet()
    parsed.read_from(advert(STRANGER, "stranger"))
    parsed.set_path(bytes.fromhex("5a016b02"), 0x42)  # Two hops of two bytes each.
    routes.heard(bytes(parsed.write_to()), -90, 1.0)
    assert routes.report()["nodes"][0]["path"] == ["5a01", "6b02"]


def test_ac1_a_direct_packets_path_is_not_a_route_taken() -> None:
    _, routes = made()
    routes.heard(as_route(via(advert(STRANGER, "stranger"), "5a", "6b"), 0x02), -90, 1.0)
    assert (routes.report()["nodes"], routes.report()["links"]) == ([], [])
    routes.heard(as_route(advert(STRANGER, "stranger"), 0x02), -90, 1.0)  # A zero-hop advert.
    assert routes.report()["nodes"][0]["hops"] == 0


def test_ac1_our_own_packets_heard_back_show_links_but_no_node() -> None:
    _, routes = made(own_keys=lambda: [bytes(COMPANION.get_public_key())])
    routes.heard(via(advert(COMPANION, "companion"), "5a", "6b"), -90, 4.0)
    report = routes.report()
    assert report["nodes"] == []
    assert links(report) == {("5a", "6b"): None, ("6b", "banshee-v"): 4.0}


def test_ac1_a_missing_snr_keeps_the_last_one_known() -> None:
    _, routes = made()
    theirs = advert(STRANGER, "stranger")
    routes.heard(theirs, None, None)
    assert routes.report()["nodes"][0]["snr"] is None
    routes.heard(theirs, -90, 5.0)
    routes.heard(theirs, None, None)
    report = routes.report()
    assert report["nodes"][0]["snr"] == 5.0
    assert links(report) == {(STRANGER_KEY, "banshee-v"): 5.0}


def test_ac1_a_forged_advert_adds_no_node() -> None:
    _, routes = made()
    raw = bytearray(advert(STRANGER, "stranger"))
    raw[-1] ^= 1  # The name no longer matches the signature.
    routes.heard(bytes(raw), -90, 1.0)
    assert (routes.report()["nodes"], routes.report()["links"]) == ([], [])


@pytest.mark.parametrize("packet", [b"", b"\xff", b"\x00", b"\x11\x7f\x01", b"\x11\xc1\x01\x02"])
def test_ac1_an_unreadable_packet_or_path_changes_nothing(packet: bytes) -> None:
    _, routes = made()
    routes.heard(via(advert(STRANGER, "stranger"), "5a"), -90, 1.0)
    before = routes.report()
    routes.heard(packet, -90, 1.0)
    routes.heard(trace(), -90, 1.0)
    assert routes.report() == before


def test_ac1_a_name_with_control_characters_is_cleaned() -> None:
    _, routes = made()
    routes.heard(advert(STRANGER, "bad\x1b[2J\nname"), -90, 1.0)
    assert routes.report()["nodes"][0]["name"] == "bad[2Jname"


def test_ac1_the_map_never_grows_past_its_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(route_map, "MAX_NODES", 2)
    monkeypatch.setattr(route_map, "MAX_LINKS", 3)
    monkeypatch.setattr(route_map, "MAX_PATHS", 2)
    clock, routes = made()
    for seed in range(4):
        who = LocalIdentity(bytes([seed + 40]) * 32)
        for hop in ("5a", "6b", "7c"):
            clock.now += 1
            routes.heard(via(advert(who, f"n{seed}"), hop), -90, 1.0)
    report = routes.report()
    assert {node["name"] for node in report["nodes"]} == {"n2", "n3"}  # The oldest go first.
    assert {tuple(node["path"]) for node in report["nodes"]} == {("7c",)}
    assert len(report["links"]) == 3


# AC2: links not heard for 24 hours drop off.


def test_ac2_links_paths_and_nodes_drop_off_after_24_hours() -> None:
    assert KEEP_S == 24 * 3600
    clock, routes = made()
    routes.heard(via(advert(STRANGER, "stranger"), "5a"), -90, 1.0)
    clock.now += KEEP_S / 2
    routes.heard(via(advert(STRANGER, "stranger"), "6b", "7c"), -90, 2.0)
    routes.heard(via(advert(REPEATER, "repeater"), "5a"), -90, 3.0)
    clock.now += KEEP_S / 2
    report = routes.report()
    # The short path is a day old, so the longer one heard since takes over.
    paths = {node["name"]: node["path"] for node in report["nodes"]}
    assert paths == {"stranger": ["6b", "7c"], "repeater": ["5a"]}
    assert (STRANGER_KEY, "5a") not in links(report)
    assert ("5a", "banshee-v") in links(report)  # Heard again since.
    clock.now += KEEP_S / 2
    assert (routes.report()["nodes"], routes.report()["links"]) == ([], [])


# AC3: the file High Charity reads.


def test_ac3_the_file_holds_the_map_and_when_it_was_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared: list[str] = []
    monkeypatch.setattr("banshee_v.readers.share", lambda path: shared.append(path.name))
    file = tmp_path / "run" / "routes.json"
    clock, routes = made(file)
    routes.write()
    empty = json.loads(file.read_text("utf-8"))
    assert empty == {"version": 1, "time": "2025-12-06T05:46:40Z", "nodes": [], "links": []}
    clock.now += 60
    routes.heard(advert(STRANGER, "stránger"), -90, 1.0)
    routes.write()
    written = json.loads(file.read_text("utf-8"))
    assert written == routes.report()
    assert written["time"] == "2025-12-06T05:47:40Z"
    assert written["nodes"][0]["name"] == "stránger"
    assert len(shared) == 2  # Offered to the readers' group each time (shared-readers AC2).


def test_ac3_the_file_is_set_in_the_service_table(tmp_path: Path) -> None:
    assert load_settings(write(tmp_path, GOOD)).route_map is None
    text = GOOD.replace(
        "health_interval_s = 30\n", 'health_interval_s = 30\nroute_map = "r.json"\n'
    )
    assert load_settings(write(tmp_path, text)).route_map == tmp_path / "r.json"


def test_ac3_the_service_writes_the_map_of_what_it_hears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(route_map, "WRITE_EVERY_S", 0.02)
    text = GOOD.replace(
        "health_interval_s = 30\n", 'health_interval_s = 0.05\nroute_map = "r.json"\n'
    ).replace('bind = "192.0.2.1"\n', "")
    settings = load_settings(write(tmp_path, text))
    radio, file = ServiceRadio(), tmp_path / "r.json"

    async def body() -> None:
        stop = asyncio.Event()
        started = asyncio.Event()

        def notify(message: str) -> None:
            if message == "READY=1":
                started.set()

        task = asyncio.create_task(
            run_service(settings, radio_factory=lambda _: radio, stop=stop, notify=notify)
        )
        await asyncio.wait_for(started.wait(), 5)
        assert radio.rx_callback is not None
        radio.rx_callback(via(advert(STRANGER, "stranger"), "5a"))
        await asyncio.sleep(0.2)
        stop.set()
        await asyncio.wait_for(task, 5)

    asyncio.run(body())
    assert [n["path"] for n in json.loads(file.read_text("utf-8"))["nodes"]] == [["5a"]]


# AC9: a failure in the map never stops anything else.


def test_ac9_a_failing_map_does_not_stop_receiving_or_sending() -> None:
    class Broken(RouteMap):
        def heard(self, packet: bytes, rssi: int | None, snr: float | None) -> None:
            raise RuntimeError("map broken")

    async def body() -> None:
        radio = FakeRadio()
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"companion": 0.05})
        switch = RadioSwitch(radio, budget, LORA, on_heard=on_heard(None, Broken()))
        port = switch.attach("companion")
        got: list[bytes] = []
        port.set_rx_callback(lambda data, *_: got.append(data))
        await switch.start()
        assert radio.rx_callback is not None
        theirs = advert(STRANGER, "stranger")
        radio.rx_callback(theirs)
        await asyncio.sleep(0)
        assert got == [theirs]
        assert await port.send(advert(COMPANION, "companion")) is not None
        await switch.stop()

    asyncio.run(body())


def test_ac9_a_file_that_cannot_be_written_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    file = tmp_path / "routes.json"
    _, routes = made(file)
    real, fails = write_atomic, [OSError("disk full"), ValueError("odd")]

    def flaky(*args: Any, **kwargs: Any) -> None:
        if fails:
            raise fails.pop()
        real(*args, **kwargs)

    monkeypatch.setattr(route_map, "write_atomic", flaky)

    async def body() -> None:
        task = asyncio.create_task(routes.keep_written(0.01))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if file.exists():
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(body())
    assert file.exists()
    assert caplog.text.count("route map could not be written") == 2
