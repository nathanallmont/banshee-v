"""Item 24 AC11: this computer's load, memory, heat, power, free storage and time running.

Read from Linux's own files; whatever is missing (another system, another board) is None.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

# The Raspberry Pi firmware's word on power and speed: what is so now, and since it started.
LOW_POWER = 1 << 0
SLOWED = (1 << 1) | (1 << 2) | (1 << 3)  # Speed capped, throttled, or at the heat limit.
SINCE_START = 16  # The same bits, this far up.


@dataclass(frozen=True)
class HostReading:
    """Percentages, °C, bytes and seconds."""

    cpu: float | None = None
    memory: float | None = None
    memory_total: int | None = None
    temperature: float | None = None
    low_power: bool | None = None
    throttled: bool | None = None
    disk_free: float | None = None
    disk_free_bytes: int | None = None
    uptime_s: int | None = None


class Host:
    """Reads it; folder is where banshee-v keeps its state, whose disk is the one that fills."""

    def __init__(self, folder: Path, *, root: Path = Path("/")) -> None:
        self._folder, self._root = folder, root
        self._cpu: tuple[int, int] | None = None  # Busy and all, at the last reading.
        self._bits: int | None = None

    def read(self) -> HostReading:
        memory, total = self._memory()
        low_power, throttled = self._power()
        free, free_bytes = self._disk()
        uptime = self._words("proc/uptime")
        return HostReading(
            cpu=self._load(),
            memory=memory,
            memory_total=total,
            temperature=self._temperature(),
            low_power=low_power,
            throttled=throttled,
            disk_free=free,
            disk_free_bytes=free_bytes,
            uptime_s=_whole(uptime[0].split(".")[0]) if uptime else None,
        )

    def _text(self, path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def _words(self, name: str) -> list[str]:
        return (self._text(self._root / name) or "").split()

    def _load(self) -> float | None:
        """The part of the time since the last reading that the processor was busy."""
        words = self._words("proc/stat")
        ticks = [_whole(word) for word in words[1:9]]
        if words[:1] != ["cpu"] or len(ticks) < 5 or None in ticks:
            return None
        known = [tick or 0 for tick in ticks]
        idle, total = known[3] + known[4], sum(known)
        last, self._cpu = self._cpu, (total - idle, total)
        if last is None or total <= last[1]:
            return None
        return round(min(100.0, max(0.0, 100 * (total - idle - last[0]) / (total - last[1]))), 1)

    def _memory(self) -> tuple[float | None, int | None]:
        words = self._words("proc/meminfo")
        sizes = {
            name: _whole(size)
            for name, size in pairwise(words)
            if name in ("MemTotal:", "MemAvailable:")
        }
        total, free = sizes.get("MemTotal:"), sizes.get("MemAvailable:")
        if not total or free is None:
            return None, None
        return round(100 * (total - free) / total, 1), total * 1024

    def _temperature(self) -> float | None:
        zones = sorted((self._root / "sys/class/thermal").glob("thermal_zone*"))
        kinds = {zone: (self._text(zone / "type") or "") for zone in zones}
        zones.sort(key=lambda zone: not any(w in kinds[zone] for w in ("cpu", "x86_pkg")))
        for zone in zones[:1]:
            heat = _whole((self._text(zone / "temp") or "").strip())
            return None if heat is None else round(heat / 1000, 1)
        return None

    def _power(self) -> tuple[bool | None, bool | None]:
        """Low power and slowed down: now, or at any moment since the last reading."""
        for file in (self._root / "sys/devices/platform").glob("*/*/get_throttled"):
            try:
                bits = int((self._text(file) or "").strip(), 16)
            except ValueError:
                continue
            before, self._bits = self._bits, bits
            new = 0 if before is None else (bits & ~before) >> SINCE_START
            return bool((bits | new) & LOW_POWER), bool((bits | new) & SLOWED)
        for sensor in (self._root / "sys/class/hwmon").glob("hwmon*"):
            if (self._text(sensor / "name") or "").strip() == "rpi_volt":
                alarm = _whole((self._text(sensor / "in0_lcrit_alarm") or "").strip())
                return (None if alarm is None else bool(alarm)), None
        return None, None

    def _disk(self) -> tuple[float | None, int | None]:
        try:
            disk = shutil.disk_usage(self._folder)
        except OSError:
            return None, None
        return (round(100 * disk.free / disk.total, 1) if disk.total else None), disk.free


def _whole(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None
