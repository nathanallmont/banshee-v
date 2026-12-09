"""Repeater role (docs/requirements/repeater.md): added on the screen, built with its own rule."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from banshee_v import edits, room_passwords
from banshee_v.build import build_roles
from banshee_v.settings import load_settings
from test_settings_keys import GOOD, GUEST, write

REPO = Path(__file__).resolve().parents[1]


def setup(tmp_path: Path, *, template: bool = True) -> Path:
    (tmp_path / "room.yaml.template").write_text("port: {{port}}\n", "utf-8")
    if template:
        text = (REPO / "deploy" / "repeater.example.yaml.template").read_text("utf-8")
        (tmp_path / "repeater.yaml.template").write_text(text, "utf-8")
    return write(tmp_path, GOOD.replace("share = 0.04", "share = 0.02") + GUEST)


def add_repeater(path: Path) -> None:
    settings = load_settings(path)
    edit = edits.add_role(settings, "repeater", "relay", "Relay", 5070, 0.02)
    raw = tomllib.loads(path.read_text("utf-8"))
    edit(raw)
    lines = path.read_text("utf-8")
    entry = raw["roles"][-1]
    block = "\n[[roles]]\n" + "".join(f"{k} = {_toml(v)}\n" for k, v in entry.items())
    path.write_text(lines + block, "utf-8")


def _toml(value: object) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\") + '"'
    return str(value)


def test_a_repeater_needs_its_template_on_the_host(tmp_path: Path) -> None:
    settings = load_settings(setup(tmp_path, template=False))
    with pytest.raises(ValueError, match="repeater needs"):
        edits.add_role(settings, "repeater", "relay", "Relay", 5070, 0.02)


def test_a_repeater_is_added_with_its_own_rule_and_template(tmp_path: Path) -> None:
    path = setup(tmp_path)
    add_repeater(path)
    spec = load_settings(path).roles[-1]
    assert spec.kind == "guest" and spec.send_rule == "repeater"
    assert (
        spec.config_template is not None and spec.config_template.name == "repeater.yaml.template"
    )
    assert spec.advert_interval_hours == 12


def test_a_repeater_builds_and_renders_a_complete_forwarding_config(tmp_path: Path) -> None:
    path = setup(tmp_path)
    add_repeater(path)
    settings = load_settings(path)
    spec = settings.roles[-1]
    room_passwords.save(room_passwords.path_for(spec.key_file, spec.name), "adm1n", "gst")
    role = build_roles(settings)["relay"]
    role._prepare()  # type: ignore[attr-defined]
    config = Path(str(spec.config_file)).read_text("utf-8")
    assert "mode: forward" in config and "{{" not in config
    assert 'admin_password: "adm1n"' in config and 'node_name: "Relay"' in config


def test_the_room_server_keeps_its_own_rule(tmp_path: Path) -> None:
    settings = load_settings(setup(tmp_path))
    assert next(r for r in settings.roles if r.kind == "guest").send_rule == "room_server"


def test_the_switch_records_every_packet_it_sends() -> None:
    import asyncio

    from openhop_core.protocol.identity import LocalIdentity
    from openhop_core.protocol.packet_builder import PacketBuilder

    from banshee_v.budget import AirtimeBudget
    from banshee_v.send_rules import OwnPackets
    from banshee_v.switch import RadioSwitch
    from fake_radio import FakeRadio
    from test_virtual_modem import LORA

    own = OwnPackets()
    packet = bytes(
        PacketBuilder.create_self_advert(LocalIdentity(bytes(range(32))), "c").write_to()
    )

    async def body() -> None:
        radio = FakeRadio()
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"companion": 0.05})
        switch = RadioSwitch(radio, budget, LORA, on_sent=own.note)
        port = switch.attach("companion")
        await switch.start()
        await port.send(packet)
        await switch.stop()

    asyncio.run(body())
    assert own.is_ours(packet)


def test_role_names_are_made_from_node_names(tmp_path: Path) -> None:
    settings = load_settings(setup(tmp_path))
    assert edits.role_name_for(settings, "Virtual Repeater", "repeater") == "virtual-repeater"
    assert edits.role_name_for(settings, "Banshee⚡ RS!", "room_server") == "banshee-rs"
    assert edits.role_name_for(settings, "🦊", "room_server") == "room-server"
    taken = settings.roles[0].name
    assert edits.role_name_for(settings, taken, "companion") == f"{taken}-2"
