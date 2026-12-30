"""Item 24 AC11: this computer's own figures, read from Linux's files."""

from __future__ import annotations

from pathlib import Path

from banshee_v.host import Host

MEMINFO = "MemTotal:  4000000 kB\nMemFree:  100 kB\nMemAvailable:  3000000 kB\n"


def put(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def pi(root: Path, throttled: str = "0") -> Host:
    put(root, "proc/stat", "cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 1 1 1 1\n")
    put(root, "proc/meminfo", MEMINFO)
    put(root, "proc/uptime", "93784.55 1000.0\n")
    put(root, "sys/class/thermal/thermal_zone0/type", "cpu-thermal\n")
    put(root, "sys/class/thermal/thermal_zone0/temp", "51234\n")
    put(root, "sys/devices/platform/soc/soc-firmware/get_throttled", f"{throttled}\n")
    return Host(root, root=root)


def test_every_figure(tmp_path: Path) -> None:
    host = pi(tmp_path)
    first = host.read()
    assert first.cpu is None  # It takes two readings.
    put(tmp_path, "proc/stat", "cpu  150 0 100 850 0 0 0 0 0 0\n")
    now = host.read()
    assert now.cpu == 50.0
    assert (now.memory, now.memory_total) == (25.0, 4_096_000_000)
    assert now.temperature == 51.2
    assert now.uptime_s == 93784
    assert (now.low_power, now.throttled) == (False, False)
    assert now.disk_free is not None and 0 < now.disk_free < 100


def test_power_and_throttling_now_or_since_the_last_reading(tmp_path: Path) -> None:
    host = pi(tmp_path, "50000")  # Both happened at some time before: old news.
    assert (host.read().low_power, host.read().throttled) == (False, False)
    put(tmp_path, "sys/devices/platform/soc/soc-firmware/get_throttled", "50005\n")
    assert (now := host.read()).low_power and now.throttled


def test_a_dip_between_two_readings_is_seen_once(tmp_path: Path) -> None:
    host = pi(tmp_path, "0")
    host.read()
    put(tmp_path, "sys/devices/platform/soc/soc-firmware/get_throttled", "10000\n")
    assert host.read().low_power is True
    assert host.read().low_power is False


def test_the_kernels_voltage_alarm_stands_in_when_the_firmwares_word_is_missing(
    tmp_path: Path,
) -> None:
    host = pi(tmp_path)
    (tmp_path / "sys/devices/platform/soc/soc-firmware/get_throttled").unlink()
    put(tmp_path, "sys/class/hwmon/hwmon1/name", "rpi_volt\n")
    put(tmp_path, "sys/class/hwmon/hwmon1/in0_lcrit_alarm", "1\n")
    now = host.read()
    assert (now.low_power, now.throttled) == (True, None)


def test_a_computer_without_these_files_gives_nothing_and_no_error(tmp_path: Path) -> None:
    now = Host(tmp_path, root=tmp_path / "nowhere").read()
    assert (now.cpu, now.memory, now.temperature, now.low_power) == (None, None, None, None)
    assert now.disk_free is not None


def test_a_file_with_nonsense_in_it_gives_nothing(tmp_path: Path) -> None:
    host = pi(tmp_path)
    for name in ("proc/stat", "proc/meminfo", "proc/uptime"):
        put(tmp_path, name, "what\n")
    put(tmp_path, "sys/class/thermal/thermal_zone0/temp", "\n")
    now = host.read()
    assert (now.cpu, now.memory, now.uptime_s, now.temperature) == (None, None, None, None)
