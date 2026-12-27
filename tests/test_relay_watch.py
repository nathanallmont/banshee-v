"""The safety net's listening test: each repeater's turn, and how it is counted."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol import PacketBuilder
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet

from banshee_v import relay_watch
from banshee_v.budget import AirtimeBudget
from banshee_v.relay_watch import (
    CANT_TELL,
    COULD,
    COULD_NOT,
    GROUPS,
    KEEP_S,
    LONGEST_S,
    MISSED,
    PASSED_ON,
    UNSURE,
    WAIT_S,
    RelayWatch,
)
from banshee_v.send_rules import OwnPackets
from banshee_v.service import on_heard, run_service
from banshee_v.settings import load_settings
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_repeater_rule import STRANGER, Clock, advert
from test_roles import LORA
from test_route_map import WALL, via
from test_service import ServiceRadio
from test_settings_keys import GOOD, write

TEXT, ACK, TRACE, MULTIPART = 0x02, 0x03, 0x09, 0x0A
LEAST = -10.0
B, C, D = "b1", "c1", "d1"


def direct(*hops: str, body: bytes = b"\x99\x01hello", kind: int = TEXT) -> bytes:
    """A direct packet with these repeaters still to go; its first byte says who it is for."""
    packet = Packet()
    packet.header = (kind << 2) | 0x02
    packet.payload = bytearray(body)
    packet.payload_len = len(body)
    size = len(bytes.fromhex(hops[0])) if hops else 1
    packet.set_path(bytes.fromhex("".join(hops)), ((size - 1) << 6) | len(hops))
    return bytes(packet.write_to())


def node(first: int, start: int = 0) -> LocalIdentity:
    """An identity whose public key starts with this byte, from the seeds after start."""
    for seed in range(start, start + 10_000):
        identity = LocalIdentity(seed.to_bytes(32, "big"))
        if bytes(identity.get_public_key())[0] == first:
            return identity
    raise AssertionError("no such key")


def repeater_advert(identity: LocalIdentity, name: str = "r") -> bytes:
    from openhop_core.protocol.constants import ADVERT_FLAG_IS_REPEATER

    packet = PacketBuilder.create_flood_advert(identity, name, flags=ADVERT_FLAG_IS_REPEATER)
    return bytes(packet.write_to())


class Mesh:
    """A watch that already hears B and C well."""

    def __init__(self, **more: Any) -> None:
        self.clock = Clock()
        start = self.clock.now
        self.watch = RelayWatch(
            least_snr=LEAST,
            clock=self.clock,
            wall=lambda: WALL + self.clock.now - start,
            **more,
        )
        self.floods = 0
        for hop in (B, C):
            self.hear_repeater(hop)

    def hear_repeater(self, hop: str, snr: float = 5.0, times: int = 3) -> None:
        for _ in range(times):
            self.floods += 1
            self.watch.heard(via(advert(STRANGER, f"s{self.floods}"), hop), -90, snr)

    def hear(self, *packets: bytes) -> None:
        for packet in packets:
            self.watch.heard(packet, -90, 5.0)

    def turns(self) -> dict[str, int]:
        self.clock.now += WAIT_S
        return {group: n for group, n in self.watch.report()["turns"].items() if n}

    def packets(self) -> dict[str, int]:
        return {name: n for name, n in self.watch.report()["packets"].items() if n}


# AC1: every turn goes in exactly one group.


def test_a_repeater_heard_passing_it_on() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, D), direct(D))
    # D is not one we normally hear, so its own turn says nothing.
    assert mesh.turns() == {PASSED_ON: 1, CANT_TELL: 1}
    assert mesh.packets() == {"judged": 1}


def test_a_silent_repeater_with_a_later_copy_was_missed_by_us() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, C, D), direct(D))
    assert mesh.turns() == {MISSED: 1, CANT_TELL: 1}
    report = mesh.watch.report()
    assert (report["missed_part"], report["both_heard"]) == (1.0, 0)


def test_the_part_we_miss_counts_the_turns_where_both_were_heard() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, C, D), direct(C, D), direct(D))
    mesh.hear(direct(B, C, D, body=b"\x99\x02"), direct(D, body=b"\x99\x02"))
    mesh.turns()
    report = mesh.watch.report()
    assert (report["both_heard"], report["missed_part"]) == (1, 0.5)


def test_lost_with_the_next_stop_in_reach() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, C))
    assert mesh.turns() == {COULD: 1}
    assert mesh.packets() == {"judged": 1, COULD: 1}
    assert mesh.watch.report()["repeaters"] == {B: {COULD: 1}}


def test_lost_with_the_next_stop_never_heard_or_too_weak() -> None:
    mesh = Mesh()
    mesh.hear_repeater(D, snr=LEAST - 1)
    mesh.hear(direct(B, "e1"), direct(B, D, body=b"\x99\x02"))
    assert mesh.turns() == {COULD_NOT: 2}


def test_a_next_stop_not_heard_for_a_day_is_out_of_reach() -> None:
    mesh = Mesh()
    mesh.clock.now += KEEP_S
    mesh.hear_repeater(B)
    mesh.hear(direct(B, C))
    assert mesh.turns() == {COULD_NOT: 1}


def test_lost_on_the_last_hop_looks_at_who_it_is_for() -> None:
    mesh = Mesh()
    near = node(0x99)
    mesh.hear(advert(near, "near"))
    mesh.hear(direct(B), direct(B, body=b"\x77\x01"))
    assert mesh.turns() == {COULD: 1, UNSURE: 1}


def test_a_lost_confirmation_on_the_last_hop_is_unsure() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, body=b"\x01\x02\x03\x04", kind=ACK))
    assert mesh.turns() == {UNSURE: 1}


def test_a_repeater_we_do_not_normally_hear_cannot_be_judged() -> None:
    mesh = Mesh()
    mesh.hear_repeater(D, times=2)
    mesh.hear(direct(D, C))
    assert mesh.turns() == {CANT_TELL: 1}
    assert mesh.packets() == {}


def test_a_repeater_not_heard_for_a_day_is_not_one_we_normally_hear() -> None:
    mesh = Mesh()
    mesh.clock.now += KEEP_S
    mesh.hear(direct(B, C))
    assert mesh.turns() == {CANT_TELL: 1}


def test_passing_packets_on_does_not_make_a_repeater_one_we_normally_hear() -> None:
    mesh = Mesh()
    for n in range(4):
        body = bytes([0x99, n])
        mesh.hear(direct(D, C, body=body), direct(C, body=body))
    assert mesh.turns()[CANT_TELL] == 4


def test_a_short_id_two_repeaters_share_cannot_be_judged() -> None:
    mesh = Mesh()
    first, second = node(0xB1), node(0xB1, start=10_000)
    mesh.hear(repeater_advert(first))
    mesh.hear(direct(B, C))
    assert mesh.turns() == {CANT_TELL: 1}  # Heard as "b1" before; its key is new to us.
    mesh.hear_repeater(B)
    mesh.hear(direct(B, C, body=b"\x99\x02"))
    assert mesh.turns() == {CANT_TELL: 1, COULD: 1}
    mesh.hear(repeater_advert(second))
    mesh.hear(direct(B, C, body=b"\x99\x03"))
    assert mesh.turns() == {CANT_TELL: 2, COULD: 1}


def test_a_companion_sharing_a_repeaters_short_id_changes_nothing() -> None:
    mesh = Mesh()
    mesh.hear(advert(node(0xB1), "phone"))
    mesh.hear(direct(B, C))
    assert mesh.turns() == {COULD: 1}


def test_ids_of_two_bytes_are_read() -> None:
    mesh = Mesh()
    mesh.hear(direct("b1b2", "c1c2"), direct("c1c2"))
    assert set(mesh.watch.report()["repeaters"]) == set()
    mesh.turns()
    assert set(mesh.watch.report()["repeaters"]) == {"b1b2", "c1c2"}


# What is counted once, or left out.


def test_the_same_copy_heard_twice_is_one_turn() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, C), direct(B, C))
    assert mesh.turns() == {COULD: 1}


def test_a_copy_that_comes_before_the_one_it_was_made_from_counts() -> None:
    mesh = Mesh()
    mesh.hear(direct(D), direct(B, D))
    assert mesh.turns() == {PASSED_ON: 1, CANT_TELL: 1}


def test_a_copy_after_the_wait_is_too_late() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, C))
    mesh.clock.now += WAIT_S
    mesh.hear(direct(C))
    assert mesh.watch.report()["turns"][COULD] == 1


def test_each_repeater_has_its_own_time() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, C, D))
    mesh.clock.now += WAIT_S - 1
    mesh.hear(direct(C, D))
    mesh.clock.now += WAIT_S - 1
    mesh.hear(direct(D))
    assert mesh.turns() == {PASSED_ON: 2, CANT_TELL: 1}


def test_one_packet_is_not_followed_for_ever() -> None:
    mesh = Mesh()
    for n in range(int(LONGEST_S)):
        mesh.hear(direct(f"{n + 1:02x}", B, body=b"\x99same"))
        mesh.clock.now += 1.0
    mesh.watch.report()
    assert not mesh.watch._waiting


def test_a_senders_own_retry_is_a_new_packet() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, C), direct(B, C, body=b"\x99\x02again"))
    assert mesh.packets() == {}
    assert mesh.turns() == {COULD: 2}
    assert mesh.packets() == {"judged": 2, COULD: 2}


def test_turns_of_our_own_nodes_are_left_out() -> None:
    mesh = Mesh(own_keys=lambda: [bytes.fromhex(B + "00")])
    mesh.hear(direct(B, C))
    assert mesh.turns() == {}


def test_a_packet_our_own_repeater_passed_on_is_left_out() -> None:
    own = OwnPackets()
    mesh = Mesh(we_sent=own.is_ours)
    mesh.hear(direct(B, C))
    own.note(direct(C))
    assert mesh.turns() == {}
    mesh.hear(direct(C, D))  # The same packet again.
    assert mesh.turns() == {}


def test_one_of_our_own_nodes_is_in_reach() -> None:
    mesh = Mesh(own_keys=lambda: [bytes.fromhex("9900")])
    mesh.hear(direct(B))
    assert mesh.turns() == {COULD: 1}


@pytest.mark.parametrize("kind", [TRACE, MULTIPART])
def test_packets_that_change_on_the_way_are_left_out(kind: int) -> None:
    mesh = Mesh()
    mesh.hear(direct(B, C, kind=kind, body=bytes(12)))
    assert mesh.turns() == {}


def test_floods_and_packets_with_no_repeater_left_have_no_turns() -> None:
    mesh = Mesh()
    mesh.hear(via(advert(STRANGER, "flood"), B, C), direct())
    assert mesh.turns() == {}


@pytest.mark.parametrize("packet", [b"", b"\xff", b"\x0a\x05\xb1"])
def test_unreadable_packets_are_ignored(packet: bytes) -> None:
    mesh = Mesh()
    mesh.hear(packet)
    assert mesh.turns() == {}


# AC3, AC5: what is kept.


def test_the_report_holds_counts_and_repeater_ids_only() -> None:
    mesh = Mesh()
    mesh.hear(direct(B, C, body=b"\x99\x01secret"), direct(C, body=b"\x99\x01secret"))
    mesh.turns()
    report = mesh.watch.report()
    assert set(report) == {
        "version",
        "time",
        "running_s",
        "packets",
        "turns",
        "both_heard",
        "missed_part",
        "repeaters",
    }
    assert (report["version"], report["running_s"]) == (1, 10)
    assert set(report["turns"]) == set(GROUPS)
    assert set(report["repeaters"]) == {B, C}
    text = json.dumps(report)
    assert "secret" not in text and bytes(STRANGER.get_public_key()).hex() not in text


def test_what_is_kept_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay_watch, "MAX_WAITING", 3)
    monkeypatch.setattr(relay_watch, "MAX_NODES", 2)
    mesh = Mesh()
    for n in range(10):
        mesh.hear(direct(f"{n:02x}", C, body=bytes([0x99, n])))
        mesh.hear_repeater(f"{n + 100:02x}", times=1)
        mesh.hear(advert(LocalIdentity(bytes([n + 1] * 32)), f"n{n}"))
    assert len(mesh.watch._waiting) == 3
    mesh.turns()
    assert mesh.watch.report()["packets"]["dropped"] == 7
    assert len(mesh.watch._heard) <= 2 and len(mesh.watch._nodes) <= 2
    assert len(mesh.watch.report()["repeaters"]) <= 2


# AC4: off unless set, written while running, and harmless when it fails.


def test_it_is_off_unless_the_settings_name_its_file(tmp_path: Path) -> None:
    assert load_settings(write(tmp_path, GOOD)).relay_watch is None
    text = GOOD.replace(
        "health_interval_s = 30\n", 'health_interval_s = 30\nrelay_watch = "w.json"\n'
    )
    assert load_settings(write(tmp_path, text)).relay_watch == tmp_path / "w.json"


def test_the_service_writes_what_it_counted_and_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relay_watch, "WRITE_EVERY_S", 0.02)
    monkeypatch.setattr(relay_watch, "WAIT_S", 0.05)
    text = GOOD.replace(
        "health_interval_s = 30\n", 'health_interval_s = 0.05\nrelay_watch = "w.json"\n'
    ).replace('bind = "192.0.2.1"\n', "")
    settings = load_settings(write(tmp_path, text))
    radio = ServiceRadio()

    async def body() -> None:
        stop, started = asyncio.Event(), asyncio.Event()

        def notify(message: str) -> None:
            if message == "READY=1":
                started.set()

        task = asyncio.create_task(
            run_service(settings, radio_factory=lambda _: radio, stop=stop, notify=notify)
        )
        await asyncio.wait_for(started.wait(), 5)
        assert radio.rx_callback is not None
        radio.rx_callback(direct(B, C))
        await asyncio.sleep(0.3)
        stop.set()
        await asyncio.wait_for(task, 5)

    asyncio.run(body())
    report = json.loads((tmp_path / "w.json").read_text("utf-8"))
    assert report["turns"][CANT_TELL] == 1


def test_a_failing_watch_does_not_stop_receiving() -> None:
    class Broken(RelayWatch):
        def heard(self, packet: bytes, rssi: int | None, snr: float | None) -> None:
            raise RuntimeError("watch broken")

    async def body() -> list[bytes]:
        radio = FakeRadio()
        got: list[bytes] = []
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"companion": 0.05})
        broken = on_heard(None, watch=Broken(least_snr=LEAST))
        switch = RadioSwitch(radio, budget, LORA, on_heard=broken)
        switch.attach("companion").set_rx_callback(lambda data, *_: got.append(data))
        await switch.start()
        assert radio.rx_callback is not None
        radio.rx_callback(direct(B, C))
        await asyncio.sleep(0.05)
        await switch.stop()
        return got

    assert asyncio.run(body()) == [direct(B, C)]


def test_a_failed_write_is_tried_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay_watch, "WRITE_EVERY_S", 0.01)
    file, tries = tmp_path / "w.json", []

    def flaky(path: Path, text: str, **more: Any) -> None:
        tries.append(path)
        if len(tries) == 1:
            raise OSError("full")
        path.write_text(text, encoding="utf-8")

    monkeypatch.setattr(relay_watch, "write_atomic", flaky)

    async def body() -> None:
        task = asyncio.create_task(RelayWatch(file, least_snr=LEAST).keep_written())
        await asyncio.sleep(0.2)
        task.cancel()

    asyncio.run(body())
    assert json.loads(file.read_text("utf-8"))["version"] == 1
