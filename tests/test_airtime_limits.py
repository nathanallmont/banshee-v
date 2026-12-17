"""Item 17 AC6 and AC7 (docs/requirements/airtime-scheduler.md): the limits are set on the admin
screen and kept across restarts; the airtime tile and each role card show use split by class."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from banshee_v.budget import AirtimeBudget
from banshee_v.classes import BULK, CHAT, URGENT
from banshee_v.settings import load_settings
from banshee_v.web.console import Console
from test_settings_keys import GOOD, write
from test_web_console import FakeManager, settings_file
from test_web_manage import post
from test_web_manage import run as run_manage

LIMITS = "[airtime]\ntotal_fraction = 0.10\nwindow_s = 3600\n"


def with_limits(lines: str) -> str:
    return GOOD.replace(LIMITS, LIMITS + lines)


# AC6: the settings file holds the limits, with the agreed defaults.


def test_without_limits_in_the_file_the_agreed_defaults_hold(tmp_path: Path) -> None:
    settings = load_settings(write(tmp_path, GOOD))
    assert (settings.bulk_ceiling, settings.chat_ceiling, settings.node_part) == (0.70, 0.90, 0.25)
    assert settings.ceilings == {URGENT: 1.0, CHAT: 0.90, BULK: 0.70}


def test_limits_in_the_file_are_read(tmp_path: Path) -> None:
    text = with_limits("bulk_ceiling = 0.5\nchat_ceiling = 0.8\nnode_part = 0.1\n")
    settings = load_settings(write(tmp_path, text))
    assert settings.ceilings == {URGENT: 1.0, CHAT: 0.8, BULK: 0.5}
    assert settings.node_part == 0.1


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ("bulk_ceiling = 0.95\n", "bulk_ceiling"),
        ("bulk_ceiling = 0\n", "bulk_ceiling"),
        ("chat_ceiling = 1.5\n", "chat_ceiling"),
        ('node_part = "a lot"\n', "node_part"),
        ("node_part = 0\n", "node_part"),
        ("urgent_ceiling = 0.5\n", "airtime"),
    ],
)
def test_bad_limits_are_refused(tmp_path: Path, lines: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_settings(write(tmp_path, with_limits(lines)))


# AC6: the budget follows the limits.


def test_the_budget_applies_each_class_ceiling() -> None:
    budget = AirtimeBudget(
        total_fraction=0.10,
        window_s=100.0,
        shares={"a": 0.10},
        ceilings={URGENT: 1.0, CHAT: 0.8, BULK: 0.5},
    )
    assert budget.request("a", 5.0, klass=BULK).allowed
    assert budget.request("a", 0.5, klass=BULK).reason == "over_total"
    assert budget.request("a", 3.0, klass=CHAT).allowed
    assert budget.request("a", 0.5, klass=CHAT).reason == "over_total"
    assert budget.request("a", 2.0, klass=URGENT).allowed


def test_changed_ceilings_apply_at_once() -> None:
    budget = AirtimeBudget(total_fraction=0.10, window_s=100.0, shares={"a": 0.10})
    assert budget.request("a", 6.0, klass=BULK).allowed
    assert budget.request("a", 1.5, klass=BULK).reason == "over_total"
    budget.set_ceilings({URGENT: 1.0, CHAT: 0.9, BULK: 0.9})
    assert budget.request("a", 1.5, klass=BULK).allowed


@pytest.mark.parametrize(
    "ceilings", [{URGENT: 1.0, CHAT: 0.5, BULK: 0.7}, {URGENT: 0.9, CHAT: 0.9, BULK: 0.7}]
)
def test_ceilings_must_rank_with_urgent_at_the_whole_total(ceilings: dict[Any, float]) -> None:
    budget = AirtimeBudget(total_fraction=0.10, window_s=100.0, shares={"a": 0.10})
    with pytest.raises(ValueError):
        budget.set_ceilings(ceilings)


# AC7: airtime used, split by class.


def test_the_budget_splits_use_by_class_overall_and_per_role() -> None:
    budget = AirtimeBudget(total_fraction=0.10, window_s=100.0, shares={"a": 0.05, "b": 0.05})
    assert budget.request("a", 1.0, klass=URGENT).allowed
    assert budget.request("a", 2.0, klass=CHAT).allowed
    assert budget.request("b", 0.5, klass=BULK).allowed
    assert budget.request("b", 0.25).allowed  # No class given: counted as bulk.
    assert budget.used_by_class() == {URGENT: 1.0, CHAT: 2.0, BULK: 0.75}
    assert budget.used_by_class("a") == {URGENT: 1.0, CHAT: 2.0, BULK: 0.0}


def test_the_console_shows_the_split_and_the_limits(tmp_path: Path) -> None:
    settings = load_settings(settings_file(tmp_path))
    budget = AirtimeBudget(
        total_fraction=settings.total_fraction, window_s=settings.window_s, shares=settings.shares
    )
    assert budget.request("companion", 1.5, klass=CHAT).allowed
    assert budget.request("second", 0.5, klass=URGENT).allowed
    console = Console(
        FakeManager(),
        settings,
        airtime_used_s=budget.used_s,
        airtime_by_class=budget.used_by_class,
    )
    snapshot = console.snapshot()
    assert snapshot["airtime_by_class"] == {"urgent": 0.5, "chat": 1.5, "bulk": 0.0}
    assert snapshot["airtime_limits"] == {"bulk": 0.70, "chat": 0.90, "node_part": 0.25}
    roles = {r["name"]: r for r in snapshot["roles"]}
    assert roles["companion"]["airtime_by_class"] == {"urgent": 0.0, "chat": 1.5, "bulk": 0.0}
    assert roles["second"]["airtime_by_class"] == {"urgent": 0.5, "chat": 0.0, "bulk": 0.0}


# AC6 over HTTP: saved to the file, applied at once without restarting the radio.


def test_limits_are_saved_from_the_screen_and_applied_without_a_restart(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        limits = {"bulk_ceiling": "60", "chat_ceiling": "85", "node_part": "20"}
        status, reply = await post(client, "/airtime", {**form, **limits})
        assert (status, reply["reload"]) == (200, True)
        assert not control.restart.is_set()
        saved = load_settings(control.file.path)  # What the next start reads.
        assert (saved.bulk_ceiling, saved.chat_ceiling, saved.node_part) == (0.6, 0.85, 0.2)
        budget = control._budget
        assert budget.ceiling(BULK) == 0.6 and budget.ceiling(CHAT) == 0.85
        fresh = {**form, "version": control.version()}
        bad = {**limits, "bulk_ceiling": "95"}
        status, reply = await post(client, "/airtime", {**fresh, **bad})
        assert status == 400 and "bulk_ceiling" in reply["message"]
        assert load_settings(control.file.path).bulk_ceiling == 0.6
        status, reply = await post(client, "/airtime", {**fresh, **limits, "node_part": "lots"})
        assert (status, reply["message"]) == (400, "Not saved: per-node part must be a number.")
        assert (await client.post("/airtime", data=limits)).status == 403

    run_manage(tmp_path, body)


def test_the_airtime_panel_shows_the_split_and_the_limits_form(tmp_path: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        home = await (await client.get("/")).text()
        assert 'data-opens="airtime"' in home and 'data-panel="airtime"' in home
        for field in ("split-urgent", "split-chat", "split-bulk"):
            assert f'data-f="{field}"' in home
        assert 'action="/airtime"' in home
        assert 'name="bulk_ceiling" type="number" value="70"' in home
        assert 'name="chat_ceiling" type="number" value="90"' in home
        assert 'name="node_part" type="number" value="25"' in home
        assert 'data-f="airtime_by_class"' in home  # Each role card's own split.

    run_manage(tmp_path, body)


def test_each_role_starts_with_the_saved_limits(tmp_path: Path) -> None:
    text = with_limits("bulk_ceiling = 0.5\nnode_part = 0.1\n")
    settings = load_settings(write(tmp_path, text))
    budget = AirtimeBudget(
        total_fraction=settings.total_fraction,
        window_s=settings.window_s,
        shares=settings.shares,
        ceilings=settings.ceilings,
    )
    assert budget.ceiling(BULK) == 0.5
