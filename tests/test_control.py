"""AC10, AC15: a saved change restarts only the roles it touches; radio changes restart all."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from banshee_v.budget import AirtimeBudget
from banshee_v.control import Control
from banshee_v.edits import role_entry
from banshee_v.roles import Role, RoleManager
from banshee_v.settings import Settings, load_settings
from banshee_v.settings_file import SettingsConflictError, SettingsFile
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_advert import AdvertRole
from test_roles import LORA, settle
from test_settings_keys import GOOD, write


class Built:
    """A build_roles stand-in: fresh fake roles each call, so a swap is visible."""

    def __init__(self) -> None:
        self.calls = 0
        self.fail = False

    def __call__(self, settings: Settings) -> Mapping[str, Role]:
        if self.fail:
            raise ValueError("key file keys/x.key gives a public key MeshCore refuses")
        self.calls += 1
        return {spec.name: AdvertRole() for spec in settings.roles}


async def started(
    tmp_path: Path, text: str = GOOD
) -> tuple[Control, RoleManager, AirtimeBudget, Built]:
    path = write(tmp_path, text)
    settings = load_settings(path)
    built = Built()
    budget = AirtimeBudget(
        total_fraction=settings.total_fraction, window_s=settings.window_s, shares=settings.shares
    )
    switch = RadioSwitch(FakeRadio(), budget, LORA)
    manager = RoleManager(switch, built(settings), stale_after_s=600)
    control = Control(SettingsFile(path), settings, built)
    control.attach(manager, budget, settings)
    await switch.start()
    await manager.start_all()
    await settle()
    return control, manager, budget, built


def set_role(name: str, **fields: Any) -> Any:
    def edit(raw: dict[str, Any]) -> None:
        role_entry(raw, name).update(fields)

    return edit


def test_a_rename_restarts_that_role_only_and_adverts(tmp_path: Path) -> None:
    async def main() -> None:
        control, manager, _, _ = await started(tmp_path)
        first, second = manager._roles["companion"], manager._roles["second"]
        message = await control.change(control.version(), set_role("companion", node_name="New"))
        assert message == "Saved. Restarted companion."
        assert manager._roles["companion"] is not first
        assert manager._roles["second"] is second  # Untouched.
        assert manager.running("companion") and manager.running("second")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if "companion" in manager.advert_sent:
                break
        assert manager._roles["companion"].floods == [True]  # type: ignore[attr-defined]
        assert control.settings.roles[0].node_name == "New"
        assert not control.restart.is_set()
        await manager.stop_all()

    asyncio.run(main())


def test_a_stopped_role_stays_stopped_when_changed(tmp_path: Path) -> None:
    async def main() -> None:
        control, manager, _, _ = await started(tmp_path)
        await manager.stop("second")
        await control.change(control.version(), set_role("second", node_name="Quiet"))
        assert not manager.running("second")
        assert "second" not in manager.advert_sent
        await manager.stop_all()

    asyncio.run(main())


def test_a_share_change_reaches_the_budget(tmp_path: Path) -> None:
    async def main() -> None:
        control, manager, budget, _ = await started(tmp_path)
        await control.change(control.version(), set_role("second", share=0.02))
        assert budget._share_s["second"] == pytest.approx(0.02 * control.settings.window_s)
        with pytest.raises(ValueError, match="more than the total"):
            await control.change(control.version(), set_role("second", share=0.9))
        assert control.settings.roles[1].share == 0.02
        await manager.stop_all()

    asyncio.run(main())


def test_a_radio_change_asks_for_a_radio_restart(tmp_path: Path) -> None:
    async def main() -> None:
        control, manager, _, _ = await started(tmp_path)

        def power(raw: dict[str, Any]) -> None:
            raw["radio"]["tx_power_dbm"] = 5

        message = await control.change(control.version(), power)
        assert message == "Saved. The radio restarts with the new settings."
        assert control.restart.is_set()
        assert control.settings.tx_power_dbm == 5
        await manager.stop_all()

    asyncio.run(main())


def test_remove_and_add_a_role(tmp_path: Path) -> None:
    async def main() -> None:
        control, manager, budget, _ = await started(tmp_path)
        key = tmp_path / "keys" / "x.key"
        key.parent.mkdir(exist_ok=True)
        key.write_bytes(b"k")

        def remove(raw: dict[str, Any]) -> None:
            raw["roles"] = [r for r in raw["roles"] if r["name"] != "second"]

        await control.change(control.version(), remove)
        assert "second" not in manager._roles
        assert "second" not in budget._share_s
        assert key.exists()

        def add(raw: dict[str, Any]) -> None:
            entry = dict(role_entry(raw, "companion"), name="third", port=5009, node_name="Third")
            entry["key_file"], entry["state_file"] = "keys/third.key", "state/third.json"
            raw["roles"].append(entry)

        assert await control.change(control.version(), add) == "Saved. Restarted third."
        assert manager.running("third")
        await manager.stop_all()

    asyncio.run(main())


def test_refusals_change_nothing(tmp_path: Path) -> None:
    async def main() -> None:
        control, manager, _, built = await started(tmp_path)
        before = control.file.path.read_text(encoding="utf-8")
        stale = control.version()
        await control.change(stale, set_role("companion", node_name="Once"))
        with pytest.raises(SettingsConflictError):
            await control.change(stale, set_role("companion", node_name="Twice"))
        after_first = control.file.path.read_text(encoding="utf-8")
        assert after_first != before
        built.fail = True
        with pytest.raises(ValueError, match="MeshCore refuses"):
            await control.change(control.version(), set_role("companion", node_name="Never"))
        assert control.file.path.read_text(encoding="utf-8") == after_first
        assert control.settings.roles[0].node_name == "Once"
        await manager.stop_all()

    asyncio.run(main())
