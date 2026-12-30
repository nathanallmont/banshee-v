"""Item 24: the minute-by-minute record and its alerts, as the service runs them."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from banshee_v.alerts import AlertRules
from banshee_v.budget import AirtimeBudget
from banshee_v.classes import BULK, CHAT
from banshee_v.history import History
from banshee_v.host import HostReading
from banshee_v.monitor import SAVE_EVERY_S, Monitor
from banshee_v.service import run_service
from banshee_v.settings import load_settings
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_roles import LORA
from test_service import ServiceRadio, settings_for
from test_settings_keys import GOOD
from test_web_console import ADMIN, ANY, free_port


class Roles:
    def __init__(self) -> None:
        self.figures: dict[str, dict[str, Any]] = {}
        self.set("a", 0, 0)

    def set(self, name: str, heard: int, sent: int, state: str = "running") -> None:
        self.figures[name] = {
            "state": state,
            "packets_in": heard,
            "packets_out": sent,
            "idle_s": 1.0,
            "stale": False,
        }

    def health(self) -> dict[str, dict[str, Any]]:
        return self.figures


class Bench:
    """A monitor with hand-moved time and no radio."""

    def __init__(self, path: Path) -> None:
        self.wall, self.mono = 1_800_000_000.0, 100.0
        self.modem = "ok"
        self.roles = Roles()
        self.reading = HostReading(cpu=10.0, memory=20.0, temperature=50.0, disk_free=50.0)
        self.budget = AirtimeBudget(
            total_fraction=0.1, window_s=3600, shares={"a": 0.05}, clock=lambda: self.mono
        )
        self.history = History(path)
        self.monitor = Monitor(
            self.history,
            rules=AlertRules,
            modem=lambda: self.modem,
            name_of=str.upper,
            clean=lambda: True,
            read_host=lambda: self.reading,
            wall=lambda: self.wall,
            clock=lambda: self.mono,
        )
        self.monitor.attach(self.roles.health, self.budget)

    async def on(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds
        await self.monitor.tick()

    async def heard(self) -> list[int | None]:
        found = await self.monitor.series("a", "day")
        return [n for n in found["heard"] if n is not None]


def bench(tmp_path: Path, body: Any) -> None:
    async def main() -> None:
        it = Bench(tmp_path / "history.db")
        await it.monitor.begin()
        try:
            await body(it)
        finally:
            await it.monitor.end()

    asyncio.run(main())


def test_ac1_each_minute_counts_only_what_came_in_it(tmp_path: Path) -> None:
    async def body(it: Bench) -> None:
        it.roles.set("a", 5, 2)
        it.budget.request("a", 1.5)
        it.monitor.refused("a", "over_role_share", BULK)
        await it.on(0)
        await it.on(60)
        it.roles.set("a", 7, 2)
        await it.on(5)
        it.roles.set("a", 1, 0)  # Restarted: its counts start again.
        await it.on(5)
        await it.on(60)
        found = await it.monitor.series("a", "day")
        for key, total in {"heard": 8, "sent": 2, "airtime_s": 1.5, "refused": 1}.items():
            assert sum(n for n in found[key] if n is not None) == total

    bench(tmp_path, body)


def test_ac2_minutes_are_saved_together(tmp_path: Path) -> None:
    async def body(it: Bench) -> None:
        saves: list[int] = []
        real = it.history.save

        def save(roles: Any, *rest: Any) -> None:
            saves.append(len(roles))
            real(roles, *rest)

        it.history.save = save  # type: ignore[method-assign,assignment]
        for _ in range(int(SAVE_EVERY_S / 60) - 1):
            await it.on(60)
        await it.monitor.saved()
        assert saves == []
        for _ in range(3):
            await it.on(60)
            await it.monitor.saved()
        assert len(saves) == 1 and saves[0] >= 9

    bench(tmp_path, body)


def test_ac10_a_disk_that_refuses_keeps_the_minutes_for_the_next_try(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(it: Bench) -> None:
        real, broken = it.history.save, True

        def save(*args: Any) -> None:
            if broken:
                raise sqlite3.OperationalError("disk is full")
            real(*args)

        it.history.save = save  # type: ignore[method-assign,assignment]
        for heard in range(1, 40):
            it.roles.set("a", heard, 0)
            await it.on(60)
            await it.monitor.saved()
        assert caplog.text.count("history could not be saved") == 1  # Said once, not each time.
        broken = False
        await it.on(SAVE_EVERY_S)
        await it.monitor.saved()
        assert sum(n or 0 for n in await it.heard()) == 39

    with caplog.at_level(logging.WARNING):
        bench(tmp_path, body)


def test_ac4_refusals_in_the_last_hour(tmp_path: Path) -> None:
    async def body(it: Bench) -> None:
        it.monitor.refused("a", "over_role_share", BULK)
        it.monitor.refused("a", "queue_full", CHAT)
        assert (it.monitor.refused_hour("a"), it.monitor.refused_hour("b")) == (2, 0)
        await it.on(3601)
        assert it.monitor.refused_hour("a") == 0

    bench(tmp_path, body)


def test_ac5_a_refusal_for_the_share_raises_its_alert_at_once(tmp_path: Path) -> None:
    async def body(it: Bench) -> None:
        it.monitor.refused("a", "over_source_part", BULK)
        await it.on(5)
        assert it.monitor.snapshot()["active"] == []
        it.monitor.refused("a", "over_role_share", BULK)
        await it.on(5)
        (one,) = it.monitor.snapshot()["active"]
        assert one["text"] == "A has used up its airtime share"
        # A Bulk packet refused at its own lower ceiling says nothing about the whole total.
        it.monitor.refused("a", "over_total", BULK)
        await it.on(5)
        assert len(it.monitor.snapshot()["active"]) == 1
        it.monitor.refused("a", "over_total", CHAT)
        await it.on(5)
        assert len(it.monitor.snapshot()["active"]) == 2

    bench(tmp_path, body)


def test_a_radio_just_back_is_given_time_before_its_roles_count_as_quiet(tmp_path: Path) -> None:
    async def body(it: Bench) -> None:
        it.modem = "not connected"
        it.roles.figures["a"]["idle_s"] = 5000.0
        await it.on(5)
        it.modem = "ok"
        await it.on(5)
        assert [a["text"] for a in it.monitor.snapshot()["active"]] == [
            "The radio is not connected"
        ]
        await it.on(601)
        assert any("nothing" in a["text"] for a in it.monitor.snapshot()["active"])

    bench(tmp_path, body)


def test_ac5_ac7_a_restart_is_an_alert_kept_with_the_history(tmp_path: Path) -> None:
    async def nothing(it: Bench) -> None:
        assert it.monitor.listed() == []  # A new install is no restart.

    async def again(it: Bench) -> None:
        (one,) = it.monitor.listed()
        assert (one["text"], one["cleared"]) == ("banshee-v restarted", one["started"])

    bench(tmp_path, nothing)
    bench(tmp_path, again)

    async def sudden() -> None:
        it = Bench(tmp_path / "history.db")
        it.wall += 86400
        await it.monitor.begin()
        it.monitor._clean = lambda: False
        await it.monitor.end()
        it = Bench(tmp_path / "history.db")
        it.wall += 2 * 86400
        await it.monitor.begin()
        assert it.monitor.listed()[0]["text"] == "banshee-v stopped suddenly and started again"
        await it.monitor.end()

    asyncio.run(sudden())


def test_ac12_the_host_is_read_and_kept(tmp_path: Path) -> None:
    async def body(it: Bench) -> None:
        await it.on(60)
        await it.on(60)
        found = await it.monitor.series(None, "day")
        assert 10.0 in found["cpu"] and 50.0 in found["temperature"]
        assert (it.monitor.host_now() or {})["memory"] == 20.0

    bench(tmp_path, body)


def test_the_spans_a_chart_can_show(tmp_path: Path) -> None:
    async def body(it: Bench) -> None:
        for span, step in (("day", 5), ("week", 60), ("month", 180)):
            found = await it.monitor.series("a", span)
            assert found["step_min"] == step
            days = {"day": 1, "week": 7, "month": 30}[span]
            assert len(found["heard"]) == days * 1440 // step
            assert found["start"] + len(found["heard"]) * step * 60 > it.wall
        with pytest.raises(KeyError):
            await it.monitor.series("a", "year")

    bench(tmp_path, body)


def test_ac10_a_failure_in_the_monitor_is_logged_once_and_it_carries_on(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(it: Bench) -> None:
        def broken() -> dict[str, dict[str, Any]]:
            raise RuntimeError("no health")

        it.monitor.attach(broken, it.budget)
        for _ in range(5):
            await it.on(5)
        assert caplog.text.count("alerts and history failed") == 1
        it.monitor.attach(it.roles.health, it.budget)
        it.reading = HostReading(temperature=90.0)
        await it.on(60)
        await it.on(60)
        assert len(it.monitor.snapshot()["active"]) == 1

    bench(tmp_path, body)


def test_the_switch_says_what_it_refused_and_why() -> None:
    async def main() -> None:
        refusals: list[tuple[str, str, int]] = []
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"a": 0.0005})
        switch = RadioSwitch(
            FakeRadio(), budget, LORA, on_refused=lambda *what: refusals.append(what)
        )
        port = switch.attach("a")
        await switch.start()
        budget.set_shares({"a": 0.0005, "rest": 0.0995})
        while await port.send(b"\x15\x00" + b"x" * 100) is not None:
            pass
        await switch.stop()
        assert [(role, why) for role, why, _ in refusals] == [("a", "over_role_share")]

    asyncio.run(main())


def test_a_listener_that_fails_never_stops_the_switch() -> None:
    async def main() -> None:
        def broken(*_: Any) -> None:
            raise RuntimeError("no")

        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"a": 0.00001})
        switch = RadioSwitch(FakeRadio(), budget, LORA, on_refused=broken)
        port = switch.attach("a")
        await switch.start()
        budget.set_shares({"a": 0.00001, "rest": 0.09999})
        assert await port.send(b"\x15\x00" + b"x" * 100) is None
        await switch.stop()

    asyncio.run(main())


def test_ac10_the_service_runs_with_a_history_it_cannot_open(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    extra = ADMIN.replace(ANY, "127.0.0.1").replace("8080", str(free_port()))
    extra += f"https_port = {free_port()}\n"
    text = GOOD.replace('bind = "192.0.2.1"\n', "").replace(
        "health_interval_s = 30", "health_interval_s = 0.05"
    )
    path = tmp_path / "s.toml"
    path.write_text(text + extra, encoding="utf-8")
    settings = load_settings(path)
    assert settings.history_file == tmp_path / "state" / "history.db"
    settings.history_file.mkdir(parents=True)  # A folder in its place.
    notes: list[str] = []

    async def main() -> None:
        stop = asyncio.Event()
        radio = ServiceRadio()
        task = asyncio.create_task(
            run_service(settings, stop=stop, radio_factory=lambda _: radio, notify=notes.append)
        )
        for _ in range(200):
            await asyncio.sleep(0.05)  # Longer than Windows' clock step, so it really waits.
            if notes.count("WATCHDOG=1") > 3 and "history cannot be kept" in caplog.text:
                break
        stop.set()
        await task

    asyncio.run(main())
    assert notes.count("WATCHDOG=1") > 3
    assert "history cannot be kept" in caplog.text


def test_with_no_admin_screen_nothing_is_kept(tmp_path: Path) -> None:
    assert settings_for(tmp_path).history_file is None
