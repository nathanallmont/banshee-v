"""Item 20: readings, a position and a status in a few bytes (DATA-FORMAT.md, "Compact").

Encrypted data goes out in 16-byte blocks, and 9 bytes of ours fit in the first: a position with a
status, or two readings. Every message is whole in itself, as any one may be lost.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

SENDER_BYTES = 2
READING_BYTES = 3
HAS_POSITION = 0x20  # The first byte's top three bits are the layout; the rest are the status.
STATUS_BITS = 0x1F
SCALE = 2**23 - 1  # A coordinate is three bytes, signed: this much is 90 or 180 degrees.
LATITUDE, LONGITUDE = 90, 180
HIGHEST = 2**15 - 1

ANYWAY_S = 3600.0  # AC6: an unchanged reading still goes this often, so silence means a fault.
TARGETS_KEPT = 100


class CompactError(ValueError):
    """Compact data that cannot be sent or read; the message says why."""


@dataclass(frozen=True)
class Measurement:
    number: int
    name: str
    unit: str
    per: int  # Steps in one unit: 10 sends tenths.


# AC3: published in DATA-FORMAT.md. Add to these; never change or reuse a number.
MEASUREMENTS = (
    Measurement(1, "temperature", "\u00b0C", 10),
    Measurement(2, "humidity", "%", 10),
    Measurement(3, "pressure", "hPa", 10),
    Measurement(4, "battery_voltage", "V", 100),
    Measurement(5, "battery_percent", "%", 1),
    Measurement(6, "water_level", "m", 100),
    Measurement(7, "rain", "mm", 10),  # In the last hour.
    Measurement(8, "wind_speed", "m/s", 10),
    Measurement(9, "wind_direction", "\u00b0", 1),  # Where it blows from.
    Measurement(10, "count", "", 1),
)
STATUSES = {
    1: "ok",
    2: "on my way",
    3: "arrived",
    4: "delayed",
    5: "need help",
    6: "low battery",
    7: "fault",
    8: "all clear",
}
_BY_NUMBER = {m.number: m for m in MEASUREMENTS}
_BY_NAME = {m.name: m for m in MEASUREMENTS}
_STATUS_NUMBERS = {name: number for number, name in STATUSES.items()}


@dataclass(frozen=True)
class Report:
    """One message, in the numbers that go on the air."""

    sender: bytes  # The first two bytes of its key.
    position: tuple[int, int] | None = None
    status: int = 0  # 0 is none.
    readings: Mapping[int, int] = field(default_factory=dict)  # By measurement number.


def pack(report: Report) -> bytes:
    first = report.status | (HAS_POSITION if report.position else 0)
    parts = [bytes([first]), report.sender]
    parts += [part.to_bytes(3, "little", signed=True) for part in report.position or ()]
    parts += [
        bytes([number]) + value.to_bytes(2, "little", signed=True)
        for number, value in report.readings.items()
    ]
    return b"".join(parts)


def unpack(data: bytes) -> Report:
    """CompactError if it is damaged; a measurement or status we do not know is kept (AC4)."""
    start = 1 + SENDER_BYTES
    if len(data) < start:
        raise CompactError("too short")
    layout, status = data[0] & ~STATUS_BITS, data[0] & STATUS_BITS
    if layout not in (0, HAS_POSITION):
        raise CompactError("not a layout we know")
    position = None
    rest = data[start:]
    if layout == HAS_POSITION:
        if len(rest) < 6:
            raise CompactError("part of a position")
        position = _signed(rest[:3]), _signed(rest[3:6])
        if min(position) < -SCALE:
            raise CompactError("not a place")
        rest = rest[6:]
    if len(rest) % READING_BYTES:
        raise CompactError("part of a reading")
    readings = {
        rest[at]: _signed(rest[at + 1 : at + READING_BYTES])
        for at in range(0, len(rest), READING_BYTES)
    }
    if len(readings) * READING_BYTES != len(rest):
        raise CompactError("one measurement twice")
    if position is None and not status and not readings:
        raise CompactError("it says nothing")
    return Report(data[1:start], position, status, readings)


def _signed(data: bytes) -> int:
    return int.from_bytes(data, "little", signed=True)


def readable(data: bytes, compressed: bool) -> bool:
    if compressed:  # This kind never is.
        return False
    try:
        unpack(data)
    except CompactError:
        return False
    return True


# To and from an app's JSON (AC2).


def from_json(sender: bytes, body: Mapping[str, Any]) -> Report:
    """What an app asked to send, in numbers for the air; CompactError says what is wrong."""
    position, status, readings = (body.get(key) for key in ("position", "status", "readings"))
    if status is not None and (not isinstance(status, str) or status not in _STATUS_NUMBERS):
        raise CompactError(f"status must be one of: {', '.join(_STATUS_NUMBERS)}")
    if readings is not None and not isinstance(readings, dict):
        raise CompactError("readings must be names and numbers")
    if position is None and status is None and not readings:
        raise CompactError("give a position, a status or readings")
    return Report(
        sender,
        None if position is None else _place(position),
        0 if status is None else _STATUS_NUMBERS[status],
        {_measurement(name).number: _steps_of(name, value) for name, value in readings.items()}
        if readings
        else {},
    )


def _measurement(name: str) -> Measurement:
    found = _BY_NAME.get(name)
    if found is None:
        raise CompactError(f"no such measurement: {name[:40]}")
    return found


def _steps_of(name: str, value: Any) -> int:
    per = _measurement(name).per
    # Written so that not-a-number fails it, and nothing too big is rounded.
    if _number(value) and abs(value) * per <= HIGHEST + 1:
        steps: int = round(value * per)
        if -HIGHEST - 1 <= steps <= HIGHEST:
            return steps
    raise CompactError(f"{name} must be a number from {(-HIGHEST - 1) / per} to {HIGHEST / per}")


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _place(position: Any) -> tuple[int, int]:
    if not isinstance(position, dict):
        raise CompactError("position must have a latitude and a longitude")
    return (
        _coordinate(position, "latitude", LATITUDE),
        _coordinate(position, "longitude", LONGITUDE),
    )


def _coordinate(position: Mapping[str, Any], name: str, most: int) -> int:
    value = position.get(name)
    if not _number(value) or not abs(value) <= most:  # type: ignore[arg-type]
        raise CompactError(f"{name} must be a number from -{most} to {most}")
    return round(value / most * SCALE)  # type: ignore[operator]


def to_json(report: Report) -> dict[str, Any]:
    """What an app is given; numbers we have no name for come as numbers (AC4)."""
    place = None
    if report.position is not None:
        latitude, longitude = report.position
        place = {
            "latitude": round(latitude * LATITUDE / SCALE, 6),
            "longitude": round(longitude * LONGITUDE / SCALE, 6),
        }
    known = {n: _BY_NUMBER[n] for n in report.readings if n in _BY_NUMBER}
    return {
        "position": place,
        "status": STATUSES.get(report.status, report.status) if report.status else None,
        "readings": {
            known[n].name if n in known else str(n): value / known[n].per if n in known else value
            for n, value in report.readings.items()
        },
        "units": {m.name: m.unit for m in known.values()},
    }


def as_text(report: Report) -> str:
    """The same thing as somebody might write it, to say what packing it saved."""
    said = to_json(report)
    place, status, units = said["position"], said["status"], said["units"]
    parts = [] if status is None else [str(status)]
    if place is not None:
        parts.append(f"{place['latitude']:.5f} {place['longitude']:.5f}")
    parts += [
        f"{name.replace('_', ' ')} {value:g}{units.get(name, '')}"
        for name, value in said["readings"].items()
    ]
    return ", ".join(parts)


def named(sender: bytes, nodes: Iterable[tuple[str, str]]) -> dict[str, Any]:
    """Who sent it: sender is its key's first two bytes, or all of it when proven, and nodes the
    keys (hex) and names known. Two nodes can share two bytes, so then neither is named."""
    fits = [name for key, name in nodes if key.startswith(sender.hex())]
    return {
        "sender": sender[:SENDER_BYTES].hex(),
        "name": (fits[0] or None) if len(fits) == 1 else None,
        "shared": len(fits) > 1,
    }


# Only if changed (AC6).


def steps(asked: Any) -> dict[int, int]:
    """The least move worth sending, for each measurement an app gave one."""
    if not isinstance(asked, dict):
        raise CompactError("only_if_changed must be names and numbers")
    found = {}
    for name, value in asked.items():
        least = _steps_of(name, value)
        if value <= 0:
            raise CompactError(f"{name}'s step must be more than 0")
        found[_measurement(name).number] = max(1, least)
    return found


def names(readings: Mapping[int, int]) -> list[str]:
    return [_BY_NUMBER[n].name for n in readings]


@dataclass
class _Last:
    value: int
    at: float
    offered_at: float


class LastSent:
    """The last reading sent to each channel or node, to leave out one that has hardly moved."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._sent: OrderedDict[str, dict[int, _Last]] = OrderedDict()

    def due(
        self, target: str, readings: Mapping[int, int], least: Mapping[int, int]
    ) -> dict[int, int]:
        """The readings to send now: those with no step, moved by it, or silent for an hour."""
        sent = self._sent.get(target, {})
        return {
            number: value
            for number, value in readings.items()
            if number not in least
            or number not in sent
            or self._is_due(sent[number], value, least[number])
        }

    def _is_due(self, last: _Last, value: int, least: int) -> bool:
        now = self._clock()
        gap, last.offered_at = now - last.offered_at, now
        # Also when the next one, as far off as this was from the one before, would be too late.
        late = now - last.at >= ANYWAY_S or now - last.at + gap > ANYWAY_S
        return late or abs(value - last.value) >= least

    def note(self, target: str, readings: Mapping[int, int]) -> None:
        """These went out."""
        now = self._clock()
        sent = self._sent.setdefault(target, {})
        sent.update({number: _Last(value, now, now) for number, value in readings.items()})
        self._sent.move_to_end(target)
        while len(self._sent) > TARGETS_KEPT:
            self._sent.popitem(last=False)

    def clear(self) -> None:
        self._sent.clear()
