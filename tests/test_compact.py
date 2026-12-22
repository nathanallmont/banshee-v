"""Item 20: readings, positions and statuses in a few bytes (AC1 to AC7)."""

from __future__ import annotations

import math
from typing import Any

import pytest

from banshee_v import carriers, compact
from banshee_v.compact import ANYWAY_S, MEASUREMENTS, STATUSES, CompactError, LastSent, Report
from banshee_v.envelope import COMPACT, Rebuilder, pack

ME = b"\x81\x39"
KEY = bytes(range(16))
PLACE = {"latitude": 53.01234, "longitude": -1.19876}
BLOCK_PACKET = 21  # A data channel packet of one cipher block, on a flood with no hops yet.


def packed(**body: Any) -> bytes:
    return compact.pack(compact.from_json(ME, body))


def through(**body: Any) -> dict[str, Any]:
    return compact.to_json(compact.unpack(packed(**body)))


# AC1.


@pytest.mark.parametrize(
    "body",
    [
        {"position": PLACE, "status": "ok"},
        {"readings": {"temperature": 21.5, "humidity": 64}},
        {"readings": {"temperature": 21.5, "humidity": 64}, "status": "fault"},
    ],
)
def test_ac1_the_common_messages_fit_one_cipher_block(body: dict[str, Any]) -> None:
    (packet,) = carriers.to_channel(COMPACT, packed(**body), 1, KEY)
    assert len(packet) == BLOCK_PACKET


# AC2, AC3.


def test_ac2_what_goes_in_comes_out() -> None:
    body = {
        "position": PLACE,
        "status": "on my way",
        "readings": {"temperature": -3.2, "battery_voltage": 3.91, "count": 12},
    }
    got = through(**body)
    assert got["position"]["latitude"] == pytest.approx(53.01234, abs=1.2 / 111_320)
    assert got["position"]["longitude"] == pytest.approx(-1.19876, abs=2.4 / 111_320)
    assert got["status"] == "on my way"
    assert got["readings"] == {"temperature": -3.2, "battery_voltage": 3.91, "count": 12}
    assert got["units"] == {"temperature": "\u00b0C", "battery_voltage": "V", "count": ""}


def test_ac3_the_numbers_on_the_air_never_change() -> None:
    """Entries may be added; changing one here breaks every node already out there."""
    assert {m.number: (m.name, m.unit, m.per) for m in MEASUREMENTS} == {
        1: ("temperature", "\u00b0C", 10),
        2: ("humidity", "%", 10),
        3: ("pressure", "hPa", 10),
        4: ("battery_voltage", "V", 100),
        5: ("battery_percent", "%", 1),
        6: ("water_level", "m", 100),
        7: ("rain", "mm", 10),
        8: ("wind_speed", "m/s", 10),
        9: ("wind_direction", "\u00b0", 1),
        10: ("count", "", 1),
    }
    assert STATUSES == {
        1: "ok",
        2: "on my way",
        3: "arrived",
        4: "delayed",
        5: "need help",
        6: "low battery",
        7: "fault",
        8: "all clear",
    }


def test_ac3_the_bytes_are_as_published() -> None:
    assert packed(status="ok", readings={"temperature": 21.5}).hex() == "01813901d700"
    body = {"position": {"latitude": 90, "longitude": -180}, "readings": {"count": -2}}
    assert packed(**body).hex() == "208139ffff7f0100800afeff"


# AC4, AC5.


def test_ac4_unknown_numbers_are_given_and_the_rest_still_read() -> None:
    got = compact.to_json(compact.unpack(b"\x1f" + ME + b"\xc8\xfe\xff" + b"\x01\xd7\x00"))
    assert got["status"] == 31
    assert got["readings"] == {"200": -2, "temperature": 21.5}
    assert got["units"] == {"temperature": "\u00b0C"}


DAMAGED = [
    b"",
    b"\x01",
    b"\x01\x81",  # Part of a sender.
    b"\x00" + ME,  # Says nothing.
    b"\x01" + ME + b"\x01",  # Part of a reading.
    b"\x01" + ME + b"\x01\x01\x00\x01\x02\x00",  # The same measurement twice.
    b"\x20" + ME + b"\x00" * 5,  # Part of a position.
    b"\x20" + ME + b"\x00\x00\x80" + b"\x00" * 3,  # Off the end of the scale.
    b"\x41" + ME,  # A layout we do not know.
]


@pytest.mark.parametrize("data", DAMAGED)
def test_ac5_a_damaged_message_is_dropped_and_counted(data: bytes) -> None:
    with pytest.raises(CompactError):
        compact.unpack(data)
    rebuilder = Rebuilder()
    (envelope,) = pack(COMPACT, data, 1, 165)
    assert rebuilder.accept(("private", KEY), envelope) is None
    assert rebuilder.counts()["malformed"] == 1
    (good,) = pack(COMPACT, packed(status="ok"), 2, 165)
    assert rebuilder.accept(("private", KEY), good) is not None


def test_ac5_one_marked_compressed_is_dropped_as_this_kind_never_is() -> None:
    rebuilder = Rebuilder()
    (envelope,) = pack(COMPACT, packed(status="ok"), 1, 165, compressed=True)
    assert rebuilder.accept(("private", KEY), envelope) is None
    assert rebuilder.counts()["malformed"] == 1


def test_ac8_nothing_is_taken_from_the_public_channel_or_the_clear() -> None:
    rebuilder = Rebuilder()
    (envelope,) = pack(COMPACT, packed(status="ok"), 1, 165)
    assert rebuilder.accept(("public", carriers.PUBLIC_KEY), envelope) is None
    assert rebuilder.accept(("clear", KEY), envelope) is None
    assert rebuilder.counts()["not_allowed"] == 2


# Edge cases.


@pytest.mark.parametrize(
    ("latitude", "longitude"), [(0, 0), (90, 180), (-90, -180), (0.0, 180.0), (51.5, -0.0001)]
)
def test_positions_at_the_ends_of_the_scale(latitude: float, longitude: float) -> None:
    got = through(position={"latitude": latitude, "longitude": longitude})["position"]
    assert got["latitude"] == pytest.approx(latitude, abs=0.00001)
    assert got["longitude"] == pytest.approx(longitude, abs=0.000015)
    if (latitude, longitude) in ((0, 0), (90, 180), (-90, -180)):
        assert (got["latitude"], got["longitude"]) == (latitude, longitude)


@pytest.mark.parametrize(
    "value", [math.nan, math.inf, -math.inf, None, True, "21", [], 3276.8, -3276.9, 10**400, 1e308]
)
def test_a_reading_that_cannot_be_sent_is_refused_by_name(value: Any) -> None:
    with pytest.raises(CompactError, match="temperature"):
        packed(readings={"temperature": value})


@pytest.mark.parametrize("value", [-3276.8, 3276.7, 0, -0.0])
def test_the_ends_of_the_scale_are_sent(value: float) -> None:
    assert through(readings={"temperature": value})["readings"]["temperature"] == value


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"readings": {}},
        {"readings": None, "status": None},
        {"readings": [1]},
        {"readings": {"wibble": 1}},
        {"status": "hungry"},
        {"status": 1},
        {"status": ["ok"]},
        {"position": {"latitude": 1}},
        {"position": {"latitude": 90.1, "longitude": 0}},
        {"position": {"latitude": 0, "longitude": -180.1}},
        {"position": {"latitude": math.nan, "longitude": 0}},
        {"position": {"latitude": True, "longitude": 0}},
        {"position": {"latitude": 10**400, "longitude": 0}},
        {"position": [1, 2]},
    ],
)
def test_what_makes_no_sense_is_refused(body: dict[str, Any]) -> None:
    with pytest.raises(CompactError):
        packed(**body)


def test_every_measurement_at_once_still_fits_one_packet() -> None:
    body = {"position": PLACE, "status": "ok", "readings": {m.name: 1 for m in MEASUREMENTS}}
    assert len(carriers.to_channel(COMPACT, packed(**body), 1, KEY)) == 1


# AC6.


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class Sender:
    """An app that sends each reading it is told to, and notes it as gone."""

    def __init__(self) -> None:
        self.clock = Clock()
        self.last = LastSent(self.clock)

    def offer(
        self, value: float, *, after: float = 60.0, step: Any = 0.5, gone: bool = True
    ) -> bool:
        self.clock.now += after
        report = compact.from_json(ME, {"readings": {"temperature": value}})
        due = self.last.due("Family", report.readings, compact.steps({"temperature": step}))
        if due and gone:
            self.last.note("Family", due)
        return bool(due)


def test_ac6_a_reading_that_moved_less_than_its_step_is_left_out() -> None:
    s = Sender()
    assert [s.offer(v) for v in (20.0, 20.4, 19.6, 20.5, 20.1, 20.0)] == [
        True,
        False,
        False,
        True,
        False,
        True,
    ]


def test_ac6_a_slow_creep_is_sent_once_it_adds_up() -> None:
    s = Sender()
    assert [s.offer(20 + n / 10) for n in range(11)] == [n % 5 == 0 for n in range(11)]


@pytest.mark.parametrize("step", [0.3, 0.7, 1.1, 2.3])
def test_ac6_a_move_of_exactly_the_step_counts(step: float) -> None:
    s = Sender()
    assert s.offer(0.0, step=step) and s.offer(step, step=step)


@pytest.mark.parametrize("every", [60.0, 600.0, 1500.0, 2400.0, 3599.0, 3600.0, 7200.0])
def test_ac6_an_unchanged_reading_is_never_silent_for_over_an_hour(every: float) -> None:
    s = Sender()
    s.offer(20.0)
    sent = s.clock.now
    for _ in range(200):
        if s.offer(20.0, after=every):
            assert s.clock.now - sent <= max(ANYWAY_S, every)
            sent = s.clock.now
    assert s.clock.now - sent <= max(ANYWAY_S, every)
    if every == 60.0:  # And not sent much more than it must be.
        assert s.clock.now - 1060 == 200 * 60 and sent == 1060 + 3 * ANYWAY_S


def test_ac6_one_refused_does_not_count_as_sent() -> None:
    s = Sender()
    assert s.offer(20.0, gone=False) and s.offer(20.0) and not s.offer(20.0)


def test_ac6_each_channel_and_measurement_is_its_own() -> None:
    last = LastSent(Clock())
    last.note("Family", {1: 200})
    steps = compact.steps({"temperature": 1, "humidity": 1})
    assert last.due("Family", {1: 200, 2: 500}, steps) == {2: 500}
    assert last.due("Work", {1: 200}, steps) == {1: 200}
    assert last.due("Family", {1: 200}, {}) == {1: 200}  # No step asked for: always sent.


def test_ac6_what_it_remembers_has_a_limit() -> None:
    last = LastSent(Clock())
    for n in range(compact.TARGETS_KEPT + 1):
        last.note(str(n), {1: 200})
    steps = compact.steps({"temperature": 1})
    assert last.due("0", {1: 200}, steps) == {1: 200}
    assert last.due("1", {1: 200}, steps) == {}


@pytest.mark.parametrize(
    "steps",
    [
        [],
        "x",
        {"wibble": 1},
        {"temperature": 0},
        {"temperature": -1},
        {"temperature": math.nan},
        {"temperature": math.inf},
        {"temperature": True},
        {"temperature": None},
        {"temperature": 10**400},
    ],
)
def test_ac6_a_bad_step_is_refused(steps: Any) -> None:
    with pytest.raises(CompactError):
        compact.steps(steps)


def test_a_report_keeps_the_senders_first_two_bytes() -> None:
    assert compact.unpack(packed(status="ok")) == Report(ME, None, 1, {})
