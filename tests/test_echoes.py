"""Item 6 (issue 25): echo tracking, which repeaters pass on each role's packets."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from openhop_core.protocol.packet import Packet

from banshee_v import echoes
from banshee_v.budget import AirtimeBudget
from banshee_v.echoes import EchoTracker
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_repeater_rule import COMPANION, STRANGER, Clock, advert, relayed
from test_roles import LORA


def tracker(log_file: Path | None = None) -> tuple[Clock, EchoTracker]:
    clock = Clock()
    return clock, EchoTracker(log_file, clock=clock, wall=lambda: 1_765_000_000.0)


def trace() -> bytes:
    parsed = Packet()
    parsed.read_from(advert(COMPANION, "companion"))
    parsed.header = (parsed.header & ~0x3C) | (0x09 << 2)  # Payload type: trace.
    return bytes(parsed.write_to())


def test_a_relayed_copy_of_a_sent_packet_is_an_echo_from_the_last_repeater() -> None:
    _, made = tracker()
    ours = advert(COMPANION, "companion")
    made.sent("companion", ours)
    made.heard(relayed(ours, b"\x5a"), -90, 6.5)
    made.heard(relayed(relayed(ours, b"\x5a"), b"\x6b"), -100, -3.0)
    made.heard(relayed(ours, b"\x5a"), -88, 8.0)
    seen = made.snapshot("companion")
    assert (seen["sent"], seen["echoed"]) == (1, 1)  # One packet, heard repeated.
    assert [(r["hash"], r["count"]) for r in seen["repeaters"]] == [("5a", 2), ("6b", 1)]
    first = seen["repeaters"][0]
    assert (first["last_snr"], first["best_snr"]) == (8.0, 8.0)
    assert made.snapshot("room") == {"sent": 0, "echoed": 0, "repeaters": []}


def test_other_nodes_packets_and_late_copies_are_not_echoes() -> None:
    clock, made = tracker()
    ours = advert(COMPANION, "companion")
    made.sent("companion", ours)
    made.heard(relayed(advert(STRANGER, "stranger")), -90, 5.0)
    clock.now += echoes.ECHO_WINDOW_S + 1
    made.heard(relayed(ours), -90, 5.0)
    assert made.snapshot("companion")["echoed"] == 0
    made.heard(b"\x00", None, None)  # Unreadable: ignored.


def test_trace_packets_are_never_counted() -> None:
    _, made = tracker()
    made.sent("companion", trace())
    assert made.snapshot("companion")["sent"] == 0


def test_echoes_go_to_the_log_once_flushed_and_it_rotates(tmp_path: Path) -> None:
    log = tmp_path / "state" / "echoes.jsonl"
    _, made = tracker(log)
    ours = advert(COMPANION, "companion")
    made.sent("companion", ours)
    made.heard(relayed(ours, b"\x5a"), -90, 6.5)
    assert not log.exists()  # Nothing written until the flush.
    made.flush()
    line = json.loads(log.read_text(encoding="utf-8"))
    assert line == {
        "at": "2025-12-06T05:46:40Z",
        "role": "companion",
        "hops": 1,
        "repeater": "5a",
        "rssi": -90,
        "snr": 6.5,
    }
    log.write_text("x" * echoes.MAX_LOG_BYTES, encoding="utf-8")
    made.heard(relayed(ours, b"\x6b"), -91, 6.0)
    made.flush()
    assert (tmp_path / "state" / "echoes.jsonl.1").stat().st_size == echoes.MAX_LOG_BYTES
    assert json.loads(log.read_text(encoding="utf-8"))["repeater"] == "6b"


def test_the_switch_reports_each_role_send_and_each_packet_heard() -> None:
    async def body() -> None:
        _, made = tracker()
        radio = FakeRadio()
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"companion": 0.05})
        switch = RadioSwitch(radio, budget, LORA, on_sent_by=made.sent, on_heard=made.heard)
        port = switch.attach("companion")
        await switch.start()
        ours = advert(COMPANION, "companion")
        assert await port.send(ours) is not None
        assert radio.rx_callback is not None
        radio.rx_callback(relayed(ours, b"\x5a"))
        assert made.snapshot("companion")["echoed"] == 1
        await switch.stop()

    asyncio.run(body())


def test_the_echo_log_is_set_in_the_service_table(tmp_path: Path) -> None:
    from banshee_v.settings import load_settings
    from test_settings_keys import GOOD, write

    assert load_settings(write(tmp_path, GOOD)).echo_log is None
    text = GOOD.replace(
        "health_interval_s = 30\n", 'health_interval_s = 30\necho_log = "e.jsonl"\n'
    )
    assert load_settings(write(tmp_path, text)).echo_log == tmp_path / "e.jsonl"
