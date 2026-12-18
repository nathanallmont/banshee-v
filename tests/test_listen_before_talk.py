"""Item 25 AC2 to AC7 (docs/requirements/listen-before-talk.md): listen before each send."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import openhop_core.hardware.usb_radio as usb
import pytest

from banshee_v import service
from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget
from banshee_v.listen import ListenRules, ListenStats
from banshee_v.settings import Settings, load_settings
from banshee_v.switch import RadioSwitch
from banshee_v.web.console import Console
from banshee_v.web.console_page import console_body
from fake_radio import FakeRadio
from test_settings_keys import GOOD, write
from test_web_console import FakeManager, settings_file

LORA = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)
REQ, TXT_MSG, ACK, ADVERT = 0, 2, 3, 4
# Short times so the tests run fast; the rules are the same at 4 s and 200 ms.
RULES = ListenRules(max_wait_s=0.05, retry_s=0.01, bulk_max_queued_s=0.3)


def run(test: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(test())


def packet(kind: int, tag: int = 0) -> bytes:
    return bytes([(kind << 2) | 1, 0]) + bytes(range(1, 20)) + bytes([tag])


class ListeningRadio(FakeRadio):
    """A fake modem with a channel scan: busy while `busy` is true."""

    def __init__(self, *, send_s: float = 0.0) -> None:
        super().__init__(send_s=send_s)
        self.busy = False
        self.scan_raises = False
        self.scans: list[float] = []

    async def perform_cad(self, timeout: float = 1.0) -> bool:
        self.scans.append(asyncio.get_running_loop().time())
        await asyncio.sleep(0)
        if self.scan_raises:
            raise OSError("no answer")
        return self.busy


def make(
    radio: FakeRadio, *, max_queue: int = 32, rules: ListenRules | None = RULES
) -> RadioSwitch:
    budget = AirtimeBudget(
        total_fraction=0.10, window_s=3600.0, shares={"room": 0.05, "companion": 0.05}
    )
    switch = RadioSwitch(radio, budget, LORA, max_queue=max_queue, listen=rules)
    switch.attach("room")
    switch.attach("companion")
    return switch


async def until(check: Callable[[], bool], limit_s: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + limit_s
    while not check():
        assert asyncio.get_running_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.005)


# AC2: listen before every send.


def test_ac2_clear_channel_one_scan_then_sent() -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio)
        await switch.start()
        assert (await switch.transmit("room", packet(TXT_MSG))).sent
        assert len(radio.scans) == 1
        assert switch.listen_stats()["sends"] == 1
        assert switch.listen_stats()["busy"] == 0
        await switch.stop()

    run(body)


def test_ac2_busy_then_clear_waits_a_random_gap_and_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spreads: list[tuple[float, float]] = []

    def uniform(low: float, high: float) -> float:
        spreads.append((low, high))
        return 1.0

    monkeypatch.setattr("banshee_v.switch.random.uniform", uniform)

    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio, rules=ListenRules(max_wait_s=1.0, retry_s=0.02))
        await switch.start()
        radio.busy = True
        task = asyncio.create_task(switch.transmit("room", packet(TXT_MSG)))
        await until(lambda: len(radio.scans) >= 3)
        radio.busy = False
        assert (await task).sent
        # A random gap of half to one and a half times the retry time between scans.
        assert spreads and all(spread == (0.5, 1.5) for spread in spreads)
        gaps = [b - a for a, b in zip(radio.scans, radio.scans[1:], strict=False)]
        # The event loop's clock may wake a sleep up to one tick early (15.6 ms on Windows).
        tick = time.get_clock_info("monotonic").resolution
        assert all(gap >= 0.02 - tick - 0.001 for gap in gaps), gaps
        stats = switch.listen_stats()
        assert stats["busy"] == 1 and stats["forced"] == 0
        assert stats["wait_max_ms"] >= 40
        await switch.stop()

    run(body)


def test_ac2_one_scan_per_send_however_many_roles_hear_it() -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio)
        await switch.start()
        assert (await switch.transmit("room", packet(TXT_MSG))).sent
        assert len(radio.scans) == 1  # The local copy to "companion" never goes on air.
        await switch.stop()

    run(body)


def test_ac2_a_radio_without_a_scan_sends_as_before() -> None:
    async def body() -> None:
        radio = FakeRadio()
        switch = make(radio)
        await switch.start()
        assert (await switch.transmit("room", packet(ADVERT))).sent
        assert switch.listen_stats()["sends"] == 1
        await switch.stop()

    run(body)


def test_ac2_rules_off_means_no_scan() -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio, rules=None)
        await switch.start()
        radio.busy = True
        assert (await switch.transmit("room", packet(ADVERT))).sent
        assert radio.scans == []
        await switch.stop()

    run(body)


# AC3: the give-up depends on class.


@pytest.mark.parametrize("kind", [ACK, TXT_MSG, REQ])
def test_ac3_urgent_and_chat_are_sent_anyway_after_the_wait(kind: int) -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio)
        await switch.start()
        radio.busy = True
        assert (await switch.transmit("room", packet(kind))).sent
        stats = switch.listen_stats()
        assert stats["forced"] == 1 and stats["busy"] == 1
        assert stats["wait_max_ms"] >= 40
        await switch.stop()

    run(body)


def test_ac3_bulk_is_never_forced_and_goes_once_the_channel_clears() -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio)
        await switch.start()
        radio.busy = True
        task = asyncio.create_task(switch.transmit("room", packet(ADVERT)))
        await until(lambda: switch.listen_stats()["put_back"] >= 1)
        assert radio.sent == []
        radio.busy = False
        assert (await task).sent
        stats = switch.listen_stats()
        assert stats["forced"] == 0 and stats["dropped"] == 0
        await switch.stop()

    run(body)


# AC4: Bulk put back waits behind higher classes, keeps its charge, and is dropped after a while.


def test_ac4_bulk_put_back_lets_chat_queued_meanwhile_go_first() -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio, rules=ListenRules(max_wait_s=5.0, retry_s=0.01))
        await switch.start()
        radio.busy = True
        bulk = asyncio.create_task(switch.transmit("room", packet(ADVERT, 1)))
        await until(lambda: len(radio.scans) >= 2)
        chat = asyncio.create_task(switch.transmit("companion", packet(TXT_MSG, 2)))
        await until(lambda: switch.listen_stats()["put_back"] >= 1)
        radio.busy = False
        assert (await chat).sent and (await bulk).sent
        assert radio.sent == [packet(TXT_MSG, 2), packet(ADVERT, 1)]
        await switch.stop()

    run(body)


def test_ac4_bulk_dropped_after_its_time_queued_and_keeps_its_charge() -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio)
        await switch.start()
        radio.busy = True
        result = await switch.transmit("room", packet(ADVERT))
        assert result.reason == "channel_busy"
        assert radio.sent == []
        assert switch.budget.used_s("room") > 0
        stats = switch.listen_stats()
        assert stats["dropped"] == 1 and stats["put_back"] >= 1
        await switch.stop()

    run(body)


def test_ac4_bulk_put_back_into_a_full_queue_is_refused() -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio, max_queue=1, rules=ListenRules(max_wait_s=5.0, retry_s=0.01))
        await switch.start()
        radio.busy = True
        bulk = asyncio.create_task(switch.transmit("room", packet(ADVERT, 1)))
        await until(lambda: len(radio.scans) >= 2)
        chat = asyncio.create_task(switch.transmit("companion", packet(TXT_MSG, 2)))
        assert (await bulk).reason == "queue_full"
        assert switch.listen_stats()["dropped"] == 1
        radio.busy = False
        assert (await chat).sent
        await switch.stop()

    run(body)


def test_ac4_stop_while_bulk_waits_ends_it_as_stopped() -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio, rules=ListenRules(max_wait_s=0.02, retry_s=0.01))
        await switch.start()
        radio.busy = True
        bulk = asyncio.create_task(switch.transmit("room", packet(ADVERT)))
        await until(lambda: switch.listen_stats()["put_back"] >= 1)
        await switch.stop()
        assert (await bulk).reason == "stopped"
        assert radio.sent == []

    run(body)


# AC7: a failed scan never stops a send.


@pytest.mark.parametrize("kind", [ACK, TXT_MSG, ADVERT])
def test_ac7_scan_error_sends_as_today_and_is_counted(kind: int) -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio)
        await switch.start()
        radio.scan_raises = True
        assert (await switch.transmit("room", packet(kind))).sent
        assert switch.listen_stats()["scan_failed"] == 1
        await switch.stop()

    run(body)


def test_modem_gone_after_the_wait_fails_and_is_reported() -> None:
    async def body() -> None:
        radio = ListeningRadio()
        switch = make(radio)
        await switch.start()
        radio.raise_next = True
        assert (await switch.transmit("room", packet(TXT_MSG))).reason == "failed"
        await switch.stop()

    run(body)


# AC5: this hour's figures.


def test_ac5_stats_cover_the_last_hour_only() -> None:
    now = [0.0]
    stats = ListenStats(window_s=3600.0, clock=lambda: now[0])
    stats.sent(0.5, busy=True, forced=False)
    stats.sent(4.0, busy=True, forced=True)
    stats.sent(0.0, busy=False, forced=False)
    stats.note("put_back")
    stats.note("dropped")
    assert stats.snapshot() == {
        "sends": 3,
        "busy": 2,
        "wait_avg_ms": 2250,
        "wait_max_ms": 4000,
        "forced": 1,
        "put_back": 1,
        "dropped": 1,
        "scan_failed": 0,
    }
    now[0] = 3601.0
    assert stats.snapshot()["sends"] == 0
    assert stats.snapshot()["dropped"] == 0


def test_ac5_empty_stats() -> None:
    assert ListenStats().snapshot() == {
        "sends": 0,
        "busy": 0,
        "wait_avg_ms": 0,
        "wait_max_ms": 0,
        "forced": 0,
        "put_back": 0,
        "dropped": 0,
        "scan_failed": 0,
    }


@pytest.mark.parametrize("kwargs", [{"max_wait_s": 0}, {"retry_s": -1}, {"bulk_max_queued_s": 0}])
def test_rules_refuse_zero_or_negative(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        ListenRules(**kwargs)


# AC6: the limits live in [radio] in the settings file.


def _settings(tmp_path: Path, radio_extra: str) -> Settings:
    """The good test settings with extra keys in [radio]."""
    return load_settings(write(tmp_path, GOOD.replace("[radio]\n", "[radio]\n" + radio_extra, 1)))


def test_ac6_defaults_when_missing(tmp_path: Path) -> None:
    settings = _settings(tmp_path, "")
    assert settings.listen_rules == ListenRules(max_wait_s=4.0, retry_s=0.2)


def test_ac6_values_from_the_file(tmp_path: Path) -> None:
    settings = _settings(tmp_path, "lbt_max_wait_s = 2.5\nlbt_retry_ms = 100\n")
    assert settings.listen_rules == ListenRules(max_wait_s=2.5, retry_s=0.1)


@pytest.mark.parametrize(
    "extra",
    [
        "lbt_max_wait_s = 0\n",
        "lbt_max_wait_s = -1\n",
        "lbt_retry_ms = 0\n",
        "lbt_retry_ms = -5\n",
        "lbt_retry_ms = 1.5\n",
        "lbt_max_wait_s = true\n",
        'lbt_max_wait_s = "4"\n',
    ],
)
def test_ac6_zero_negative_or_wrong_type_refused(tmp_path: Path, extra: str) -> None:
    with pytest.raises(ValueError, match=r"radio\.lbt_"):
        _settings(tmp_path, extra)


def test_ac6_the_driver_leaves_listening_to_the_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, "")
    seen: dict[str, Any] = {}

    class Radio:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

    monkeypatch.setattr(usb, "USBLoRaRadio", Radio)
    service.build_radio(settings)
    assert seen["lbt_enabled"] is False


# AC5 on the console.


def test_ac5_the_console_shows_this_hours_channel_figures(tmp_path: Path) -> None:
    settings = load_settings(settings_file(tmp_path))
    stats = ListenStats()
    stats.sent(0.3, busy=True, forced=False)
    stats.note("put_back")
    console = Console(
        FakeManager(), settings, airtime_used_s=lambda: 0.0, listen_stats=stats.snapshot
    )
    snapshot = console.snapshot()
    assert snapshot["listen"]["busy"] == 1
    assert snapshot["listen"]["put_back"] == 1
    page = console_body(snapshot, "token")
    for field in ("listen-busy", "listen-wait", "listen-forced", "listen-held", "listen-failed"):
        assert f'data-f="{field}"' in page


def test_ac5_before_the_radio_starts_there_are_no_channel_figures(tmp_path: Path) -> None:
    console = Console(
        FakeManager(), load_settings(settings_file(tmp_path)), airtime_used_s=lambda: 0.0
    )
    assert console.snapshot()["listen"] is None
