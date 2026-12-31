"""Item 39's listening test: damaged packets, and whether anything good came with them."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from banshee_v import damage_watch
from banshee_v.budget import AirtimeBudget
from banshee_v.damage_watch import ASK_EVERY_S, COPIES_S, DamageWatch
from banshee_v.service import on_heard, run_service
from banshee_v.settings import load_settings
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_relay_watch import B, C, direct
from test_repeater_rule import Clock
from test_roles import LORA
from test_service import ServiceRadio
from test_settings_keys import GOOD, write

NONE = {"good": 0, "damaged": 0, "damaged_alone": 0, "alone_runs": 0, "several_alone_runs": 0}


class Air:
    """A watch told, every few seconds, what arrived since the last time."""

    def __init__(self) -> None:
        self.clock = Clock()
        self.watch = DamageWatch(clock=self.clock)
        self.count = 7  # What the radio had counted before we came.
        self.watch.told(self.count)

    def time(self, *steps: str) -> Air:
        """Each step is five seconds: g is a good packet, d a damaged one."""
        for step in steps:
            for packet in step:
                if packet == "g":
                    self.watch.heard(direct(B))
            self.count += step.count("d")
            self.clock.now += ASK_EVERY_S
            self.watch.told(self.count)
        return self

    def counts(self) -> dict[str, int]:
        report = self.watch.report()
        return {name: report[name] for name in NONE}


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        (["", "", ""], {}),
        (["", "d", "", ""], {"damaged": 1, "damaged_alone": 1, "alone_runs": 1}),
        (
            ["", "dd", "", ""],
            {"damaged": 2, "damaged_alone": 2, "alone_runs": 1, "several_alone_runs": 1},
        ),
        (
            ["", "d", "d", "", ""],
            {"damaged": 2, "damaged_alone": 2, "alone_runs": 1, "several_alone_runs": 1},
        ),
        (["", "d", "", "d", "", ""], {"damaged": 2, "damaged_alone": 2, "alone_runs": 2}),
        (["", "dg", "", ""], {"good": 1, "damaged": 1}),
        (["", "g", "dd", "", ""], {"good": 1, "damaged": 2}),
        (["", "dd", "g", "", ""], {"good": 1, "damaged": 2}),
        (
            ["", "dd", "d", "g", ""],
            {
                "good": 1,
                "damaged": 3,
                "damaged_alone": 2,
                "alone_runs": 1,
                "several_alone_runs": 1,
            },
        ),
        (["dd", "", ""], {"damaged": 2}),  # What came before the first answer is unknown.
    ],
)
def test_damage_is_alone_only_with_nothing_good_near_it(
    steps: list[str], expected: dict[str, int]
) -> None:
    assert Air().time(*steps).counts() == {**NONE, **expected}


def test_what_the_radio_counted_before_is_left_out() -> None:
    assert Air().counts() == NONE


# AC5: a radio that restarts or does not answer never adds damage.


def test_a_restarted_radio_starts_a_new_count() -> None:
    air = Air().time("", "d")
    air.count = 0
    air.time("", "", "")
    assert air.counts() == {**NONE, "damaged": 1}
    assert air.time("dd", "", "").counts()["several_alone_runs"] == 1


def test_time_without_an_answer_is_not_measured_or_counted() -> None:
    class Radio:
        status: dict[str, Any] | None = None

        async def get_modem_status(self) -> dict[str, Any] | None:
            return self.status

    async def body() -> dict[str, Any]:
        clock, radio = Clock(), Radio()
        watch = DamageWatch(clock=clock)
        watch.attach(radio)
        for status in ({"crc_errors": 3}, None, {"crc_errors": 9}, {"crc_errors": 9}):
            radio.status = status
            clock.now += ASK_EVERY_S
            await watch.ask()
        return watch.report()

    report = asyncio.run(body())
    assert report["damaged"] == 0 and report["measured_s"] == ASK_EVERY_S
    assert report["running_s"] == 4 * ASK_EVERY_S


def test_a_radio_that_cannot_say_is_reported_so() -> None:
    watch = DamageWatch()
    assert watch.report()["radio_reports"] is None
    watch.attach(FakeRadio())
    asyncio.run(watch.ask())
    assert watch.report()["radio_reports"] is False
    assert watch.report()["measured_s"] == 0


def test_an_answer_from_a_radio_since_replaced_is_dropped() -> None:
    watch = DamageWatch()

    class Slow:
        async def get_modem_status(self) -> dict[str, Any]:
            watch.attach(None)
            return {"crc_errors": 5}

    watch.attach(Slow())
    asyncio.run(watch.ask())
    assert watch._last is None


# How many copies of each good packet come, and AC6: the memory is capped.


def test_copies_of_a_packet_are_counted_once_they_have_had_their_time() -> None:
    clock = Clock()
    watch = DamageWatch(clock=clock)
    for packet, copies in ((b"\x01one", 1), (b"\x02two", 2), (b"\x03many", 5)):
        for hops in range(copies):
            watch.heard(direct(*[B, C, "d1", "e1"][:hops], body=packet))
    assert watch.report()["copies"] == {"1": 0, "2": 0, "3": 0}
    clock.now += COPIES_S
    assert watch.report()["copies"] == {"1": 1, "2": 1, "3": 1}
    assert watch.report()["good"] == 8


def test_a_packet_that_cannot_be_read_is_still_a_good_one() -> None:
    watch = DamageWatch()
    watch.heard(b"")
    assert watch.report()["good"] == 1


def test_a_busy_mesh_cannot_fill_the_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(damage_watch, "MAX_PACKETS", 3)
    watch = DamageWatch(clock=Clock())
    for number in range(10):
        watch.heard(direct(B, body=bytes([number]) * 4))
    assert len(watch._packets) == 3 and watch.report()["copies"]["1"] == 7


# AC3 and AC4: off unless set, counts only, sends nothing, and harmless when it fails.


def with_file(extra: str = "") -> str:
    return GOOD.replace(
        "health_interval_s = 30\n", f'health_interval_s = 0.05\ndamage_watch = "d.json"\n{extra}'
    ).replace('bind = "192.0.2.1"\n', "")


def test_it_is_off_unless_the_settings_name_its_file(tmp_path: Path) -> None:
    assert load_settings(write(tmp_path, GOOD)).damage_watch is None
    assert load_settings(write(tmp_path, with_file())).damage_watch == tmp_path / "d.json"


def test_the_service_asks_the_radio_and_writes_the_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(damage_watch, "WRITE_EVERY_S", 0.02)
    monkeypatch.setattr(damage_watch, "ASK_EVERY_S", 0.02)

    class Radio(ServiceRadio):
        damaged = 0

        async def get_modem_status(self) -> dict[str, Any]:
            return {"crc_errors": self.damaged}

    settings, radio = load_settings(write(tmp_path, with_file())), Radio()

    async def body() -> None:
        stop, started = asyncio.Event(), asyncio.Event()

        def notify(message: str) -> None:
            if message == "READY=1":
                started.set()

        task = asyncio.create_task(
            run_service(settings, radio_factory=lambda _: radio, stop=stop, notify=notify)
        )
        await asyncio.wait_for(started.wait(), 5)
        for _ in range(100):
            await asyncio.sleep(0.05)
            if (tmp_path / "d.json").exists():
                break
        assert radio.rx_callback is not None
        radio.rx_callback(direct(B, C, body=b"\x99secret"))
        radio.damaged = 2
        for _ in range(100):
            await asyncio.sleep(0.05)
            report = json.loads((tmp_path / "d.json").read_text("utf-8"))
            if report["damaged"] and report["good"]:
                break
        stop.set()
        await asyncio.wait_for(task, 5)

    asyncio.run(body())
    text = (tmp_path / "d.json").read_text("utf-8")
    report = json.loads(text)
    assert report["damaged"] == 2 and report["good"] == 1 and report["radio_reports"] is True
    assert "secret" not in text and b"secret".hex() not in text


def test_a_failing_watch_does_not_stop_receiving() -> None:
    class Broken(DamageWatch):
        def heard(self, packet: bytes, rssi: int | None = None, snr: float | None = None) -> None:
            raise RuntimeError("watch broken")

    async def body() -> list[bytes]:
        radio = FakeRadio()
        got: list[bytes] = []
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"companion": 0.05})
        switch = RadioSwitch(radio, budget, LORA, on_heard=on_heard(None, damage=Broken()))
        switch.attach("companion").set_rx_callback(lambda data, *_: got.append(data))
        await switch.start()
        assert radio.rx_callback is not None
        radio.rx_callback(direct(B, C))
        await asyncio.sleep(0.05)
        await switch.stop()
        return got

    assert asyncio.run(body()) == [direct(B, C)]


def test_a_failure_is_logged_once_and_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(damage_watch, "ASK_EVERY_S", 0.01)
    tries: list[int] = []

    class Flaky:
        async def get_modem_status(self) -> dict[str, Any]:
            tries.append(1)
            if len(tries) < 4:
                raise OSError("gone")
            return {"crc_errors": 1}

    async def body() -> None:
        watch = DamageWatch(tmp_path / "d.json")
        watch.attach(Flaky())
        task = asyncio.create_task(watch.run())
        for _ in range(100):
            await asyncio.sleep(0.05)
            if (tmp_path / "d.json").exists():
                break
        task.cancel()

    asyncio.run(body())
    assert (tmp_path / "d.json").exists()
    assert caplog.text.count("the damage watch failed") == 1
