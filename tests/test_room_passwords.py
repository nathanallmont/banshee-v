"""Item 79: a room server's passwords, set on the screen, kept privately, used at every start."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from banshee_v import room_passwords
from banshee_v.build import build_roles
from banshee_v.control import Control
from banshee_v.settings import load_settings
from banshee_v.settings_file import SettingsFile
from test_settings_keys import GOOD, GUEST, write

TEMPLATE = 'admin: "{{admin_password}}"\nguest: "{{guest_password}}"\nport: {{port}}\n'


@pytest.mark.parametrize(
    ("password", "message"),
    [
        ("", "1 to 15"),
        ("x" * 16, "1 to 15"),
        ('say"hi', "quotes"),
        (r"back\slash", "quotes"),
        ("it's", "quotes"),
        ("tab\there", "quotes"),
        ("café", "quotes"),
    ],
)
def test_a_password_meshcore_cannot_hold_is_refused(password: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        room_passwords.check(password, "admin password")


def test_passwords_are_saved_privately_and_a_blank_keeps_the_old(tmp_path: Path) -> None:
    path = room_passwords.path_for(tmp_path / "keys" / "room.key", "room")
    assert room_passwords.read(path) == {}
    room_passwords.save(path, "Adm1n-pass!", "guest")
    room_passwords.save(path, None, "guest2")
    assert room_passwords.read(path) == {
        "admin_password": "Adm1n-pass!",
        "guest_password": "guest2",
    }
    assert path.name == "room.passwords.json"
    with pytest.raises(ValueError, match="1 to 15"):
        room_passwords.save(path, "x" * 16, None)
    assert room_passwords.read(path)["admin_password"] == "Adm1n-pass!"  # Unchanged.
    path.write_text(json.dumps({"admin_password": 'bad"'}), "utf-8")
    with pytest.raises(ValueError):
        room_passwords.read(path)


def setup(tmp_path: Path) -> Path:
    (tmp_path / "room.yaml.template").write_text(TEMPLATE, "utf-8")
    return write(tmp_path, GOOD.replace("share = 0.04", "share = 0.03") + GUEST)


def test_the_room_starts_with_the_passwords_saved_now(tmp_path: Path) -> None:
    settings = load_settings(setup(tmp_path))
    room = build_roles(settings)["room"]
    prepare = room._prepare  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="placeholder"):
        prepare()  # No passwords saved: fails closed, never starts with an empty one.
    path = room_passwords.path_for(tmp_path / "keys" / "room.key", "room")
    room_passwords.save(path, "first", "g1")
    prepare()
    assert 'admin: "first"' in (tmp_path / "state" / "room.yaml").read_text("utf-8")
    room_passwords.save(path, "second", None)
    prepare()  # A restart re-reads them.
    config = (tmp_path / "state" / "room.yaml").read_text("utf-8")
    assert 'admin: "second"' in config and 'guest: "g1"' in config


def test_control_sets_room_passwords_only_for_rooms(tmp_path: Path) -> None:
    path = setup(tmp_path)
    settings = load_settings(path)
    control = Control(SettingsFile(path), settings, build_roles)

    async def body() -> None:
        with pytest.raises(KeyError):
            await control.set_room_passwords("nobody", "a", None)
        with pytest.raises(ValueError, match="room servers and repeaters only"):
            await control.set_room_passwords("companion", "a", None)
        with pytest.raises(ValueError, match="type a new"):
            await control.set_room_passwords("room", None, None)
        assert "saved" in await control.set_room_passwords("room", "new-admin", "new-guest")

    asyncio.run(body())
    saved = room_passwords.read(room_passwords.path_for(tmp_path / "keys" / "room.key", "room"))
    assert saved == {"admin_password": "new-admin", "guest_password": "new-guest"}
    with pytest.raises(ValueError, match="already a role"):
        control.save_new_room_passwords("room", "x", "y")
    control.save_new_room_passwords("room2", "x", "y")
    assert (tmp_path / "keys" / "room2.passwords.json").exists()
