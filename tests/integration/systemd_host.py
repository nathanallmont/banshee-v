"""Run by systemd as banshee-v.service in test_restart_logs: two guests in their own units."""

from __future__ import annotations

import asyncio
import signal

from banshee_v import isolation, logs
from banshee_v.budget import AirtimeBudget
from banshee_v.roles import RoleManager
from banshee_v.service import sd_notify
from banshee_v.switch import RadioSwitch, VirtualRadio
from fake_radio import FakeRadio
from test_roles import LORA

SLOW = "banshee-v-test-slow.service"


class Guest:
    def __init__(self, name: str) -> None:
        self._name = name

    async def run(self, radio: VirtualRadio) -> None:
        await isolation.run_unit(self._name)


async def main() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    under_way: list[asyncio.Task[int]] = []
    loop.add_signal_handler(  # A systemctl still running when banshee-v is told to stop.
        getattr(signal, "SIGUSR1"),  # noqa: B009 (POSIX only)
        lambda: under_way.append(asyncio.create_task(isolation.systemctl("stop", SLOW))),
    )
    budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"a": 0.05, "b": 0.05})
    switch = RadioSwitch(FakeRadio(), budget, LORA)
    manager = RoleManager(switch, {"a": Guest("a"), "b": Guest("b")}, stale_after_s=600)
    await manager.start_all()
    sd_notify("READY=1")
    await stop.wait()
    await manager.stop_all()
    await asyncio.gather(*under_way)


if __name__ == "__main__":
    logs.set_up()
    asyncio.run(main())
