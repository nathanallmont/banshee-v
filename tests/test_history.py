"""Item 24 AC2, AC3, AC10, AC12: the 30-day record on disk."""

from __future__ import annotations

from pathlib import Path

from banshee_v.alerts import Alert
from banshee_v.history import KEEP_MINUTES, History, HostMinute, RoleMinute

NOW = 30_000_000  # A minute number, far from 0.


def role(minute: int, name: str = "a", heard: int = 1, state: str = "running") -> RoleMinute:
    return RoleMinute(minute, name, heard, 2, 0.5, 3, state)


def opened(path: Path) -> History:
    history = History(path)
    history.open()
    return history


def test_ac3_a_roles_history_is_summed_by_step_with_gaps_where_nothing_was_kept(
    tmp_path: Path,
) -> None:
    history = opened(tmp_path / "history.db")
    history.save([role(NOW), role(NOW + 1), role(NOW + 10), role(NOW, "b", 99)], [], [], NOW + 10)
    found = history.role_series("a", NOW, NOW + 15, 5)
    assert found["heard"] == [2, None, 1]
    assert found["sent"] == [4, None, 2]
    assert found["airtime_s"] == [1.0, None, 0.5]
    assert found["refused"] == [6, None, 3]
    assert found["down"] == [False, None, False]
    history.close(clean=True)


def test_ac3_a_step_in_which_the_role_was_off_says_so(tmp_path: Path) -> None:
    history = opened(tmp_path / "history.db")
    rows = [role(NOW), role(NOW + 1, state="crashed"), role(NOW + 5, state="stale")]
    history.save(rows, [], [], NOW)
    assert history.role_series("a", NOW, NOW + 10, 5)["down"] == [True, False]
    history.close(clean=True)


def test_ac12_the_hosts_figures_are_kept_and_a_missing_one_stays_missing(tmp_path: Path) -> None:
    history = opened(tmp_path / "history.db")
    rows = [
        HostMinute(NOW, 10.0, 40.0, 50.0, 14.0, False),
        HostMinute(NOW + 1, 30.0, 60.0, 70.0, 13.0, True),
        HostMinute(NOW + 5, None, 60.0, None, 13.0, None),
    ]
    history.save([], rows, [], NOW)
    found = history.host_series(NOW, NOW + 10, 5)
    assert found["cpu"] == [20.0, None]
    assert found["memory"] == [50.0, 60.0]
    assert found["temperature"] == [70.0, None]  # The hottest.
    assert found["disk_free"] == [13.0, 13.0]
    assert found["down"] == [True, None]
    history.close(clean=True)


def test_ac2_the_oldest_goes_after_30_days_alerts_too(tmp_path: Path) -> None:
    history = opened(tmp_path / "history.db")
    old, now = NOW - KEEP_MINUTES - 1, NOW * 60.0
    past = Alert(1, "hot", "", "Hot", old * 60.0, old * 60.0)
    still_on = Alert(2, "disk", "", "Full", old * 60.0, None)
    history.save([role(old)], [HostMinute(old, 1, 1, 1, 1, False)], [past, still_on], old)
    history.save([role(NOW)], [], [Alert(3, "hot", "", "Hot", now, now)], NOW)
    assert history.role_series("a", old, old + 5, 5)["heard"] == [None]
    assert history.host_series(old, old + 5, 5)["cpu"] == [None]
    assert [a.id for a in history.alerts()] == [2, 3]
    history.close(clean=True)


def test_an_alert_saved_again_replaces_its_row(tmp_path: Path) -> None:
    history = opened(tmp_path / "history.db")
    at = NOW * 60.0
    history.save([], [], [Alert(1, "hot", "", "Hot", at, None)], NOW)
    history.save([], [], [Alert(1, "hot", "", "Hot", at, at + 60)], NOW)
    history.close(clean=True)
    again = opened(tmp_path / "history.db")
    assert again.alerts() == [Alert(1, "hot", "", "Hot", at, at + 60)]
    again.close(clean=True)


def test_ac5_the_last_stop_is_known_clean_or_not(tmp_path: Path) -> None:
    path = tmp_path / "history.db"
    first = opened(path)
    assert first.last_stop is None  # Nothing before it: a new install is no restart.
    first.close(clean=True)
    second = opened(path)
    assert second.last_stop == "clean"
    second.close(clean=False)
    third = opened(path)
    assert third.last_stop == "sudden"
    third.close(clean=True)


def test_ac10_a_damaged_file_is_set_aside_and_a_new_one_started(tmp_path: Path) -> None:
    path = tmp_path / "history.db"
    path.write_bytes(b"this is not a database" * 100)
    history = opened(path)
    history.save([role(NOW)], [], [], NOW)
    assert history.role_series("a", NOW, NOW + 5, 5)["heard"] == [1]
    history.close(clean=True)
    assert (tmp_path / "history.db.damaged").read_bytes().startswith(b"this is not")
