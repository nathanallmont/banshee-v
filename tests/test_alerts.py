"""Item 24 AC5, AC6, AC9, AC13: when an alert starts and clears."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from banshee_v.alerts import CLEAR_AFTER_S, Alert, AlertRules, Alerts, RoleView, View, conditions
from banshee_v.control import radio_level
from banshee_v.edits import alert_rules
from banshee_v.host import HostReading
from banshee_v.settings import load_settings
from banshee_v.settings_file import SettingsFile
from test_settings_keys import GOOD, write

RULES = AlertRules()
FINE = RoleView("running", 5.0, 10.0, 100.0)


def view(**more: Any) -> View:
    base = View(
        modem="ok",
        roles={"a": FINE, "b": FINE},
        names={"a": "Alpha", "b": "Bravo"},
        used_s=20.0,
        limit_s=360.0,
        host=HostReading(temperature=50.0, disk_free=40.0, low_power=False),
    )
    return replace(base, **more)


def raised(rules: AlertRules = RULES, **more: Any) -> dict[tuple[str, str], str]:
    return conditions(rules, view(**more))[0]


def test_nothing_wrong_raises_nothing() -> None:
    assert conditions(RULES, view()) == ({}, frozenset())


def test_ac5_a_used_up_share_by_its_use_or_by_a_refusal() -> None:
    assert ("share", "a") in raised(roles={"a": replace(FINE, used_s=95.0), "b": FINE})
    assert ("share", "a") not in raised(roles={"a": replace(FINE, used_s=94.0), "b": FINE})
    refused = {"a": replace(FINE, used_s=80.0, share_refused=True), "b": FINE}
    assert raised(roles=refused) == {("share", "a"): "Alpha has used up its airtime share"}


def test_ac5_one_quiet_role_is_named_and_all_quiet_is_one_alert() -> None:
    quiet = replace(FINE, idle_s=601.0)
    assert raised(roles={"a": quiet, "b": FINE}) == {
        ("quiet", "a"): "Alpha has heard and sent nothing for 10 minutes"
    }
    assert raised(roles={"a": quiet, "b": quiet}) == {
        ("quiet", ""): "No role has heard or sent anything for 10 minutes"
    }
    off = replace(FINE, state="stopped", idle_s=None)
    assert raised(roles={"a": off, "b": FINE}) == {}


def test_a_role_that_stops_by_itself_is_an_alert() -> None:
    crashed = replace(FINE, state="crashed")
    assert raised(roles={"a": crashed, "b": FINE}) == {("crash", "a"): "Alpha stopped by itself"}


def test_ac5_a_radio_that_is_gone_is_one_alert_and_leaves_quiet_roles_undecided() -> None:
    quiet = replace(FINE, idle_s=9999.0)
    found, unknown = conditions(RULES, view(modem="not connected", roles={"a": quiet}))
    assert found == {("radio", ""): "The radio is not connected"}
    assert unknown == {"quiet"}
    assert raised(modem="not answering") == {("radio", ""): "The radio is not answering"}


def test_while_the_radio_restarts_only_the_host_is_judged() -> None:
    hot = HostReading(temperature=80.0, disk_free=40.0, low_power=False)
    found, unknown = conditions(RULES, view(modem="restarting", roles=None, host=hot))
    assert found == {("hot", ""): "The host computer is hot: 80 °C"}
    assert unknown == {"share", "quiet", "crash", "radio", "total"}


def test_ac5_the_radios_total() -> None:
    assert ("total", "") in raised(used_s=0.9 * 360)
    assert raised(used_s=0.89 * 360) == {}
    # Chat stops short of its ceiling, so a refused message means the same.
    assert ("total", "") in raised(used_s=0.89 * 360, total_refused=True)


def test_ac13_the_host() -> None:
    assert raised(host=HostReading(temperature=74.9)) == {}
    assert ("power", "voltage") in raised(host=HostReading(low_power=True))
    assert ("power", "throttled") in raised(host=HostReading(throttled=True))
    assert raised(host=HostReading(disk_free=9.0)) == {
        ("disk", ""): "Storage is nearly full: 9% free"
    }


def test_a_host_figure_that_cannot_be_read_decides_nothing() -> None:
    found, unknown = conditions(RULES, view(host=None))
    assert found == {}
    assert unknown == {"hot", "power", "disk"}
    assert conditions(RULES, view(host=HostReading()))[1] == {"hot", "power", "disk"}


def test_ac9_each_rule_can_be_turned_off() -> None:
    off = AlertRules(0, 0, 0, 0, 0, radio=False, crash=False, restart=False, power=False)
    bad = RoleView("running", 9999.0, 100.0, 100.0, share_refused=True)
    everything = view(
        roles={"a": bad, "b": replace(bad, state="crashed")},
        used_s=360.0,
        host=HostReading(temperature=99.0, disk_free=1.0, low_power=True, throttled=True),
    )
    assert conditions(off, everything) == ({}, frozenset())
    assert conditions(off, replace(everything, modem="not connected"))[0] == {}


class Times:
    def __init__(self) -> None:
        self.wall, self.mono = 1_000_000.0, 50.0

    def on(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


def held() -> tuple[Alerts, Times]:
    times = Times()
    return Alerts(wall=lambda: times.wall, clock=lambda: times.mono), times


HOT = {("hot", ""): "Hot"}


def test_ac6_a_fault_that_comes_and_goes_is_one_alert() -> None:
    alerts, times = held()
    start = times.wall
    for _ in range(20):
        alerts.update(HOT)
        times.on(60)
        alerts.update({})
        times.on(60)
    assert [(a.started, a.cleared) for a in alerts.newest()] == [(start, None)]
    times.on(CLEAR_AFTER_S)
    alerts.update({})
    (only,) = alerts.newest()
    assert only.cleared == start + 20 * 120 - 60  # When it stopped, not when that was sure.
    assert alerts.active() == []
    alerts.update(HOT)
    assert len(alerts.newest()) == 2


def test_an_undecided_rule_keeps_its_alert_as_it_is() -> None:
    alerts, times = held()
    alerts.update(HOT)
    times.on(9999)
    alerts.update({}, frozenset({"hot"}))
    times.on(9999)
    alerts.update({}, frozenset({"hot"}))
    assert len(alerts.active()) == 1


def test_ac6_restarts_close_together_are_one_alert_with_a_count() -> None:
    alerts, times = held()
    alerts.event("restart", "banshee-v restarted")
    alerts.event("restart", "banshee-v restarted")
    times.on(30)
    alerts.event("restart", "banshee-v restarted")
    (one,) = alerts.newest()
    assert (one.count, one.cleared) == (3, times.wall)
    times.on(3600)
    alerts.event("restart", "banshee-v restarted")
    assert [a.count for a in alerts.newest()] == [1, 3]


def test_ac7_alerts_from_before_a_restart_carry_on() -> None:
    alerts, _ = held()
    alerts.load([Alert(7, "hot", "", "Hot", 900_000.0, None), Alert(3, "disk", "", "F", 1.0, 2.0)])
    alerts.update(HOT)
    assert [a.id for a in alerts.newest()] == [7, 3]
    assert alerts.take_changed() == []
    alerts.update(HOT | {("disk", ""): "Full"})
    assert [a.id for a in alerts.take_changed()] == [8]
    assert alerts.take_changed() == []


def test_ac9_the_rules_have_defaults_and_are_checked(tmp_path: Path) -> None:
    settings = load_settings(write(tmp_path, GOOD))
    assert settings.alerts == AlertRules(quiet_minutes=10)
    changed = GOOD.replace("[health]", "[alerts]\nshare_percent = 0\nrestart = false\n\n[health]")
    rules = load_settings(write(tmp_path, changed)).alerts
    assert (rules.share_percent, rules.restart, rules.total_percent) == (0, False, 90)


@pytest.mark.parametrize(
    "line",
    [
        "share_percent = 101",
        "share_percent = 90.5",
        "total_percent = true",
        "quiet_minutes = 1",
        "hot_c = 20",
        "disk_free_percent = 60",
        "power = 1",
        "other = 1",
    ],
)
def test_ac9_a_bad_rule_is_refused(tmp_path: Path, line: str) -> None:
    with pytest.raises(ValueError, match="alerts"):
        load_settings(write(tmp_path, GOOD.replace("[health]", f"[alerts]\n{line}\n\n[health]")))


def test_ac9_saved_rules_survive_and_do_not_restart_the_radio(tmp_path: Path) -> None:
    file = SettingsFile(write(tmp_path, GOOD))
    before = load_settings(file.path)
    after = file.change(file.read()[1], alert_rules(AlertRules(hot_c=70, power=False)))
    assert load_settings(file.path).alerts == after.alerts == AlertRules(hot_c=70, power=False)
    assert radio_level(after) == radio_level(before)


def test_rules_all_at_their_defaults_leave_no_table_so_an_older_version_still_starts(
    tmp_path: Path,
) -> None:
    file = SettingsFile(write(tmp_path, GOOD))
    file.change(file.read()[1], alert_rules(AlertRules(hot_c=70)))
    file.change(file.read()[1], alert_rules(AlertRules()))
    assert "alerts" not in file.read()[0]
