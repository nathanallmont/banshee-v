"""AC4, AC10, AC11: settings saved from the screen are checked, atomic, versioned and kept."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

from banshee_v import settings_file
from banshee_v.settings import load_settings
from banshee_v.settings_file import (
    SettingsConflictError,
    SettingsDamagedError,
    SettingsFile,
    dump,
)
from test_settings_keys import GOOD, GUEST, write
from test_web_console import ADMIN

FULL = GOOD.replace("share = 0.04", "share = 0.03") + GUEST + ADMIN


def rename(name: str) -> Any:
    def edit(raw: dict[str, Any]) -> None:
        raw["roles"][0]["node_name"] = name

    return edit


def test_dump_round_trips_every_table(tmp_path: Path) -> None:
    raw = tomllib.loads(FULL)
    again = tomllib.loads(dump(raw))
    assert again == raw
    original = load_settings(write(tmp_path, FULL))
    assert load_settings(write(tmp_path, dump(raw))) == original


def test_dump_keeps_awkward_strings() -> None:
    raw = {"radio": {"name": 'quote " back \\ tab \t bell \x07 💬'}}
    assert tomllib.loads(dump(raw)) == raw


def test_dump_refuses_what_toml_settings_cannot_hold() -> None:
    with pytest.raises(ValueError, match="infinite"):
        dump({"radio": {"x": float("nan")}})
    with pytest.raises(ValueError, match="NoneType"):
        dump({"radio": {"x": None}})


def test_a_change_is_checked_saved_and_the_old_copy_kept(tmp_path: Path) -> None:
    path = write(tmp_path, FULL)
    file = SettingsFile(path)
    _, version = file.read()
    settings = file.change(version, rename("Renamed"))
    assert settings.roles[0].node_name == "Renamed"
    assert load_settings(path).roles[0].node_name == "Renamed"
    assert file.previous.read_text(encoding="utf-8") == FULL


def test_a_second_save_from_a_stale_page_is_refused(tmp_path: Path) -> None:
    file = SettingsFile(write(tmp_path, FULL))
    _, version = file.read()
    file.change(version, rename("First"))
    with pytest.raises(SettingsConflictError, match="reload"):
        file.change(version, rename("Second"))
    assert load_settings(file.path).roles[0].node_name == "First"


@pytest.mark.parametrize(
    ("name", "message"),
    [("", "roles\\[0\\]\\.node_name: node name must not be empty"), ("x" * 40, "at most 31")],
)
def test_a_refused_change_names_the_field_and_writes_nothing(
    tmp_path: Path, name: str, message: str
) -> None:
    file = SettingsFile(write(tmp_path, FULL))
    _, version = file.read()
    with pytest.raises(ValueError, match=message):
        file.change(version, rename(name))
    assert file.path.read_text(encoding="utf-8") == FULL
    assert not file.previous.exists()


def test_a_full_disk_leaves_the_file_as_it_was(tmp_path: Path, monkeypatch: Any) -> None:
    file = SettingsFile(write(tmp_path, FULL))
    _, version = file.read()

    def full(path: Path, text: str, **_: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(settings_file, "write_atomic", full)
    with pytest.raises(OSError, match="No space"):
        file.change(version, rename("Never"))
    assert file.path.read_text(encoding="utf-8") == FULL


def test_a_damaged_file_is_never_written(tmp_path: Path) -> None:
    file = SettingsFile(write(tmp_path, "[radio\nbroken"))
    with pytest.raises(SettingsDamagedError, match="cannot be read"):
        file.read()
    with pytest.raises(SettingsDamagedError):
        file.change("any", rename("x"))
    assert file.path.read_text(encoding="utf-8") == "[radio\nbroken"
