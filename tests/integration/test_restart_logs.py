"""Item 29 AC2 to AC4 with real systemd and the real units: what a restart and a crash log.

Only on CI's Linux: it installs units named banshee-v, so it must never run on a real host.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
HOME = "/opt/banshee-v-test"
UNITS = "/etc/systemd/system"
GUESTS = [f"banshee-v-guest@{name}.service" for name in ("a", "b")]
SLOW_TO_STOP = "trap 'sleep 3; exit 0' TERM; while :; do sleep 0.2; done"
OPEN = "User=root\nGroup=root\nSupplementaryGroups=\nReadWritePaths=\nCapabilityBoundingSet=~\n"

pytestmark = pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") != "true" or not Path("/run/systemd/system").exists(),
    reason="needs CI's own Linux with systemd",
)


def sudo(*words: str, given: str | None = None, check: bool = True) -> str:
    done = subprocess.run(  # noqa: S603
        ["sudo", *words],  # noqa: S607
        input=given,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert not check or done.returncode == 0, (words, done.stdout, done.stderr)
    return done.stdout


def journal(since: str) -> list[tuple[int, str]]:
    sudo("journalctl", "--sync")
    lines = sudo("journalctl", "-u", "banshee-v", f"--after-cursor={since}", "-o", "json")
    entries = [json.loads(line) for line in lines.splitlines()]
    found = [(int(e["PRIORITY"]), str(e["MESSAGE"])) for e in entries if "_PID" in e]
    print(*found, sep="\n")
    return found


def now() -> str:
    sudo("journalctl", "--sync")
    return sudo("journalctl", "-n", "1", "--show-cursor").rsplit("-- cursor: ", 1)[1].strip()


def until(true: Callable[[], bool]) -> None:
    for _ in range(100):
        if true():
            return
        time.sleep(0.2)
    raise AssertionError("it did not happen")


def running() -> bool:
    return all(
        sudo("systemctl", "is-active", unit, check=False).strip() == "active" for unit in GUESTS
    )


@pytest.fixture
def host() -> Iterator[None]:
    assert not Path(UNITS, "banshee-v.service").exists()
    sudo("mkdir", "-p", HOME, f"{UNITS}/banshee-v.service.d", f"{UNITS}/banshee-v-guest@.service.d")
    sudo("cp", "-r", str(ROOT / "src"), str(ROOT / "tests"), HOME)
    for name in ("banshee-v.service", "banshee-v-guest@.service"):
        sudo("cp", str(ROOT / "deploy" / name), UNITS)
    start = f"{sys.executable} {HOME}/tests/integration/systemd_host.py"
    sudo(
        "tee",
        f"{UNITS}/banshee-v.service.d/test.conf",
        given=f"[Service]\n{OPEN}Environment=PYTHONPATH={HOME}/src:{HOME}/tests\n"
        f"ExecStart=\nExecStart={start}\n",
    )
    sudo(
        "tee",
        f"{UNITS}/banshee-v-guest@.service.d/test.conf",
        given=f"[Service]\n{OPEN}ExecStartPre=\nExecStart=\n"
        f'ExecStart=/bin/sh -c "{SLOW_TO_STOP}"\n',
    )
    sudo("systemctl", "daemon-reload")
    try:
        yield
    finally:
        sudo("systemctl", "stop", "banshee-v", check=False)
        for name in ("banshee-v.service", "banshee-v-guest@.service"):
            sudo("rm", "-r", f"{UNITS}/{name}", f"{UNITS}/{name}.d")
        sudo("rm", "-r", HOME)
        sudo("systemctl", "daemon-reload")


def test_a_systemctl_under_way_at_the_stop_is_not_cut_off(host: None) -> None:
    """The empty error of 2026-12-23: systemd ended it along with banshee-v."""
    since = now()
    slow = SLOW_TO_STOP.replace("3", "8")
    sudo("systemd-run", "--unit=banshee-v-test-slow", "--collect", "/bin/sh", "-c", slow)
    sudo("systemctl", "start", "banshee-v")
    until(running)
    sudo("systemctl", "kill", "-s", "USR1", "--kill-whom=main", "banshee-v")
    time.sleep(0.5)
    sudo("systemctl", "stop", "banshee-v")
    logged = journal(since)
    assert [text for priority, text in logged if priority <= 4] == []


def test_a_restart_logs_nothing_wrong_and_a_crash_is_an_error(host: None) -> None:
    since = now()
    sudo("systemctl", "start", "banshee-v")
    until(running)
    for wait in (0.0, 0.7, 1.4):  # At different points between banshee-v's looks at its guests.
        time.sleep(wait)
        sudo("systemctl", "restart", "banshee-v")
        until(running)
    logged = journal(since)
    assert any("role a stopped" in text for _, text in logged)
    assert [text for priority, text in logged if priority <= 4 or "ERROR" in text] == []

    since = now()
    sudo("systemctl", "kill", "-s", "KILL", GUESTS[0])
    until(lambda: any("role a crashed" in text for _, text in journal(since)))
    wrong = [text for priority, text in journal(since) if priority == 3]
    assert "role a crashed" in wrong[0] and "RuntimeError" in wrong[-1]
    assert not any("role b" in text for text in wrong)
