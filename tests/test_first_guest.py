"""The first room server or repeater of a fresh install is added on the admin screen."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from banshee_v import edits
from banshee_v.settings import load_settings
from test_web_manage import post, run

DEPLOY = Path(__file__).parents[1] / "deploy"
PASSWORDS = {"admin_password": "a-pass", "guest_password": "g-pass"}


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """What the installer leaves: the guest program, and both templates beside the settings."""
    python = tmp_path / "guest-python"
    python.touch()
    monkeypatch.setattr(edits, "GUEST_PYTHON", str(python), raising=False)
    return python


def templates(folder: Path) -> None:
    for name in ("room-server", "repeater"):
        shutil.copy(DEPLOY / f"{name}.example.yaml.template", folder / f"{name}.yaml.template")


def first(tmp_path: Path, kind: str, installed: Path) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        folder = control.settings.roles[0].key_file.parent.parent
        templates(folder)
        home = await (await client.get("/")).text()
        assert 'value="room_server"' in home and 'value="repeater"' in home
        assert "companion, room server, repeater or app" in home
        add = {"kind": kind, "node_name": "Hall", "port": "5011", "share": "1", **PASSWORDS}
        status, reply = await post(client, "/roles/add", {**form, **add})
        assert status == 200, reply
        role = load_settings(control.file.path).roles[-1]
        assert (role.kind, role.send_rule) == ("guest", kind)
        assert role.command[0] == str(installed)
        assert role.config_template is not None and role.config_file is not None
        assert role.config_template.name == f"{kind.replace('_', '-')}.yaml.template"
        assert role.config_file == folder / "hall.yaml"

        # The next one is copied from it, with its own kind's template.
        other = "repeater" if kind == "room_server" else "room_server"
        fresh = {**form, "version": control.version()}
        add |= {"kind": other, "node_name": "Shed", "port": "5012"}
        status, reply = await post(client, "/roles/add", {**fresh, **add})
        assert status == 200, reply
        role = load_settings(control.file.path).roles[-1]
        assert role.send_rule == other and role.config_template is not None
        assert role.config_template.name == f"{other.replace('_', '-')}.yaml.template"

    run(tmp_path, body)


@pytest.mark.parametrize("kind", ["room_server", "repeater"])
def test_the_first_guest_is_added_on_the_screen(tmp_path: Path, installed: Path, kind: str) -> None:
    first(tmp_path, kind, installed)


@pytest.mark.parametrize("missing", ["program", "templates"])
def test_without_the_guest_program_the_screen_says_to_run_the_installer(
    tmp_path: Path, installed: Path, missing: str
) -> None:
    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        if missing == "program":
            templates(control.settings.roles[0].key_file.parent.parent)
            installed.unlink()
        home = await (await client.get("/")).text()
        assert 'value="room_server"' not in home
        before = control.file.path.read_text("utf-8")
        add = {"kind": "room_server", "node_name": "Hall", "port": "5011", "share": "1"}
        status, reply = await post(client, "/roles/add", {**form, **add, **PASSWORDS})
        assert status == 400 and "deploy/install.sh" in reply["message"]
        assert control.file.path.read_text("utf-8") == before
        keys = control.settings.roles[0].key_file.parent
        assert not (keys / "hall.passwords.json").exists()

    run(tmp_path, body)
