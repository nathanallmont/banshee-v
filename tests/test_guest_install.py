"""Item 5: the installer moves room servers and repeaters to guest-venv (guest-install.md AC4)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from banshee_v import guest_install
from banshee_v.guest_install import BACKUP_SUFFIX, NEW, OLD, main, move_settings

GUEST = """
[[roles]]
name = "{name}"
kind = "guest"
command = ["{venv}/bin/python", "-m", "repeater.main", "--config", "{{{{config_file}}}}"]
"""


def settings(tmp_path: Path, *roles: tuple[str, str]) -> Path:
    path = tmp_path / "banshee-v.toml"
    text = '# banshee-v settings\n[service]\nhealth_file = "h.json"\n'
    for name, venv in roles:
        text += GUEST.format(name=name, venv=venv)
    path.write_text(text, "utf-8")
    return path


def test_guest_commands_move_to_guest_venv_and_a_backup_is_kept(tmp_path: Path) -> None:
    path = settings(tmp_path, ("room", OLD), ("relay", OLD))
    before = path.read_text("utf-8")
    assert move_settings(path)
    after = path.read_text("utf-8")
    assert OLD not in after and after.count(f"{NEW}/bin/python") == 2
    assert after == before.replace(OLD, NEW)  # Nothing else changes, comments included.
    assert path.with_name(path.name + BACKUP_SUFFIX).read_text("utf-8") == before


def test_settings_with_no_guest_on_room_venv_are_left_alone(tmp_path: Path) -> None:
    path = settings(tmp_path, ("other", "/srv/elsewhere"))
    before = path.read_text("utf-8")
    assert not move_settings(path)
    assert path.read_text("utf-8") == before
    assert not path.with_name(path.name + BACKUP_SUFFIX).exists()


def test_running_twice_changes_nothing_more_and_keeps_the_first_backup(tmp_path: Path) -> None:
    path = settings(tmp_path, ("room", OLD))
    original = path.read_text("utf-8")
    assert move_settings(path)
    assert not move_settings(path)
    assert path.with_name(path.name + BACKUP_SUFFIX).read_text("utf-8") == original


def test_a_similar_path_is_not_touched(tmp_path: Path) -> None:
    path = settings(tmp_path, ("room", OLD + "-2"))
    assert not move_settings(path)


def test_the_rewritten_settings_keep_their_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = settings(tmp_path, ("room", OLD))
    owned: list[tuple[str, int, int]] = []
    monkeypatch.setattr(
        guest_install, "_chown", lambda p, uid, gid: owned.append((Path(p).name, uid, gid))
    )
    stat = path.stat()
    move_settings(path)
    assert sorted(owned) == sorted(
        [
            (path.name, stat.st_uid, stat.st_gid),
            (path.name + BACKUP_SUFFIX, stat.st_uid, stat.st_gid),
        ]
    )


def test_the_command_reports_what_it_did(tmp_path: Path, capsys: Any) -> None:
    path = settings(tmp_path, ("room", OLD))
    assert main([str(path)]) == 0
    assert "guest-venv" in capsys.readouterr().out
    assert main([str(path)]) == 0
    assert "nothing to move" in capsys.readouterr().out
    assert main([str(tmp_path / "missing.toml")]) == 0  # A fresh host has no settings yet.


def test_a_settings_file_that_will_not_load_after_the_move_is_put_back(tmp_path: Path) -> None:
    path = settings(tmp_path, ("room", OLD))
    path.write_text(path.read_text("utf-8") + "[broken\n", "utf-8")
    before = path.read_text("utf-8")
    with pytest.raises(ValueError, match="not valid TOML"):
        move_settings(path)
    assert path.read_text("utf-8") == before
    assert os.path.exists(path)
