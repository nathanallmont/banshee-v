"""Run by systemd as banshee-v.service in test_restart_logs: two guests in their own units."""

from __future__ import annotations

import asyncio
import signal

from banshee_v import isolation
from banshee_v.budget import AirtimeBudget
from banshee_v.roles import RoleManager
from banshee_v.service import sd_notify
from banshee_v.switch import RadioSwitch, VirtualRadio
from fake_radio import FakeRadio
from test_roles import LORA


class Guest:
    def __init__(self, name: str) -> None:
        self._name = name

    async def run(self, radio: VirtualRadio) -> None:
        await isolation.run_unit(self._name)


async def main() -> None:
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"a": 0.05, "b": 0.05})
    switch = RadioSwitch(FakeRadio(), budget, LORA)
    manager = RoleManager(switch, {"a": Guest("a"), "b": Guest("b")}, stale_after_s=600)
    await manager.start_all()
    sd_notify("READY=1")
    await stop.wait()
    await manager.stop_all()


if __name__ == "__main__":
    try:
        from banshee_v.logs import set_up  # type: ignore[import-not-found]
    except ImportError:  # Before item 29.
        import logging

        logging.basicConfig(level=logging.INFO, format="level=%(levelname)s msg=%(message)s")
    else:
        set_up()
    asyncio.run(main())
