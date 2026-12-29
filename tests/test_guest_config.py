"""A guest's config keeps what openHop and the app save; banshee-v refreshes only its own."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from banshee_v import guest_config, room_passwords
from banshee_v.companion_state import device_version

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
KEY = base64.b64encode(bytes(range(64))).decode()
VALUES = {
    "identity_key": bytes(range(64)).hex(),
    "identity_key_base64": KEY,
    "host_identity_key": KEY,
    "token": "tok",
    "port": "5001",
    "config_file": "x",
    "name": "relay",
    "node_name": "Relay",
    "advert_interval_hours": "12",
}

SOFTWARE = f"banshee-v {device_version()}"


def setup(tmp_path: Path, rule: str = "repeater") -> tuple[Path, Path, Path]:
    name = "repeater" if rule == "repeater" else "room-server"
    template = DEPLOY / f"{name}.example.yaml.template"
    out = tmp_path / "relay.yaml"
    secrets = tmp_path / "relay.passwords.json"
    room_passwords.save(secrets, "adm", "gst")
    guest_config.prepare(template, out, VALUES, secrets, rule)
    return template, out, secrets


def load(path: Path) -> dict:  # type: ignore[type-arg]
    return yaml.safe_load(path.read_text("utf-8"))  # type: ignore[no-any-return]


def save(path: Path, data: dict) -> None:  # type: ignore[type-arg]
    path.write_text(yaml.safe_dump(data, allow_unicode=True), "utf-8")


def test_the_first_start_writes_the_template(tmp_path: Path) -> None:
    _, out, _ = setup(tmp_path)
    data = load(out)
    assert data["repeater"]["mode"] == "forward"
    assert data["repeater"]["security"]["admin_password"] == "adm"


def test_app_changes_survive_a_restart(tmp_path: Path) -> None:
    template, out, secrets = setup(tmp_path)
    data = load(out)
    data["repeater"]["cache_ttl"] = 99
    data["repeater"]["security"]["admin_password"] = "set-in-app"
    data["mesh"] = {"flood_max": 3}
    save(out, data)
    guest_config.prepare(template, out, VALUES, secrets, "repeater")
    kept = load(out)
    # The app's mesh settings stay; banshee-v adds only its advert marker (item 12) and name.
    assert kept["repeater"]["cache_ttl"] == 99
    assert kept["mesh"] == {
        "flood_max": 3,
        "advert_feature2": 0x5642,
        "software_name": SOFTWARE,
    }
    assert kept["repeater"]["security"]["admin_password"] == "set-in-app"
    assert room_passwords.read(secrets)["admin_password"] == "set-in-app"  # Mirrored.


def test_the_guest_says_it_is_banshee_v(tmp_path: Path) -> None:
    template, out, secrets = setup(tmp_path)
    assert load(out)["mesh"]["software_name"] == SOFTWARE  # First start.
    data = load(out)
    data["mesh"]["software_name"] = "something else"
    save(out, data)
    guest_config.prepare(template, out, VALUES, secrets, "repeater")
    assert load(out)["mesh"]["software_name"] == SOFTWARE  # Restored at each start.


def test_banshee_vs_own_settings_are_refreshed(tmp_path: Path) -> None:
    template, out, secrets = setup(tmp_path)
    data = load(out)
    data["modem_tcp"]["port"] = 1
    data["repeater"]["mode"] = "no_tx"
    data["repeater"]["node_name"] = "Renamed in app"
    save(out, data)
    guest_config.prepare(template, out, {**VALUES, "port": "5002"}, secrets, "repeater")
    kept = load(out)
    assert kept["modem_tcp"]["port"] == 5002
    assert kept["repeater"]["mode"] == "forward"
    assert kept["repeater"]["node_name"] == "Relay"


def test_a_password_set_on_the_admin_screen_is_applied_once(tmp_path: Path) -> None:
    template, out, secrets = setup(tmp_path)
    room_passwords.save(secrets, "from-screen", None)
    guest_config.prepare(template, out, VALUES, secrets, "repeater")
    security = load(out)["repeater"]["security"]
    assert (security["admin_password"], security["guest_password"]) == ("from-screen", "gst")
    data = load(out)
    data["repeater"]["security"]["admin_password"] = "later-in-app"
    save(out, data)
    guest_config.prepare(template, out, VALUES, secrets, "repeater")
    assert load(out)["repeater"]["security"]["admin_password"] == "later-in-app"


def test_a_room_server_keeps_its_app_settings_and_never_repeats(tmp_path: Path) -> None:
    template, out, secrets = setup(tmp_path, "room_server")
    data = load(out)
    data["identities"]["room_servers"][0]["settings"]["max_clients"] = 9
    data["identities"]["room_servers"][0]["settings"]["guest_password"] = "app-guest"
    data["repeater"]["mode"] = "forward"
    save(out, data)
    guest_config.prepare(template, out, VALUES, secrets, "room_server")
    kept = load(out)
    settings = kept["identities"]["room_servers"][0]["settings"]
    assert settings["max_clients"] == 9 and settings["guest_password"] == "app-guest"
    assert kept["repeater"]["mode"] == "monitor"


def test_a_damaged_config_is_refused_plainly(tmp_path: Path) -> None:
    template, out, secrets = setup(tmp_path)
    out.write_text("repeater: [unclosed", "utf-8")
    with pytest.raises(ValueError, match="damaged"):
        guest_config.prepare(template, out, VALUES, secrets, "repeater")


def test_an_advert_interval_set_in_the_app_stays_until_the_screen_changes_it(
    tmp_path: Path,
) -> None:
    template, out, secrets = setup(tmp_path)
    data = load(out)
    data["repeater"]["send_advert_interval_hours"] = 24
    save(out, data)
    guest_config.prepare(template, out, VALUES, secrets, "repeater")
    assert load(out)["repeater"]["send_advert_interval_hours"] == 24
    guest_config.prepare(
        template, out, {**VALUES, "advert_interval_hours": "6"}, secrets, "repeater"
    )
    assert load(out)["repeater"]["send_advert_interval_hours"] == 6


def test_upgrading_keeps_an_interval_already_set_in_the_app(tmp_path: Path) -> None:
    template, out, secrets = setup(tmp_path)
    data = load(out)
    data["repeater"]["send_advert_interval_hours"] = 24
    save(out, data)
    (tmp_path / "relay.yaml.screen.json").unlink()  # A config from before the record existed.
    guest_config.prepare(template, out, VALUES, secrets, "repeater")
    assert load(out)["repeater"]["send_advert_interval_hours"] == 24


@pytest.mark.parametrize(
    ("rule", "where"),
    [("repeater", ("repeater",)), ("room_server", ("identities", "room_servers", 0, "settings"))],
)
def test_a_location_from_the_screen_goes_into_the_guests_config(
    tmp_path: Path, rule: str, where: tuple[str | int, ...]
) -> None:
    def at(data: dict) -> tuple[object, object]:  # type: ignore[type-arg]
        for step in where:
            data = data[step]
        return data.get("latitude"), data.get("longitude")

    template, out, secrets = setup(tmp_path, rule)
    assert at(load(out)) == (None, None)  # No location until one is set.
    guest_config.prepare(template, out, VALUES, secrets, rule, location=(51.5, -0.12))
    assert at(load(out)) == (51.5, -0.12)
    # Set from the app later, it stays until the screen changes it again.
    data = load(out)
    node = data
    for step in where:
        node = node[step]
    node["latitude"], node["longitude"] = 52.0, 1.0
    save(out, data)
    guest_config.prepare(template, out, VALUES, secrets, rule, location=(51.5, -0.12))
    assert at(load(out)) == (52.0, 1.0)
    guest_config.prepare(template, out, VALUES, secrets, rule, location=(0.0, 0.0))
    assert at(load(out)) == (0.0, 0.0)  # No location: MeshCore leaves 0, 0 out of the advert.


@pytest.mark.parametrize("rule", ["repeater", "room_server"])
def test_guests_never_write_host_network_or_noise_floor_history(tmp_path: Path, rule: str) -> None:
    """Review 2026-12-11: about 350 MB a day per guest to the SD card, for figures with no use."""
    template, out, secrets = setup(tmp_path, rule)
    quiet = {"network_usage": False, "noise_floor_interval_s": 0}
    assert load(out)["metrics"] == quiet  # First start.
    data = load(out)
    data["metrics"] = {"network_usage": True, "noise_floor_interval_s": 30, "rrd_enabled": False}
    save(out, data)
    guest_config.prepare(template, out, VALUES, secrets, rule)
    assert load(out)["metrics"] == {**quiet, "rrd_enabled": False}  # Restored; others kept.


def test_an_older_template_still_gets_quiet_metrics(tmp_path: Path) -> None:
    old = tmp_path / "old.yaml.template"
    text = (DEPLOY / "repeater.example.yaml.template").read_text("utf-8")
    old.write_text(text.split("# Spares the SD card")[0] + "mesh: {}\n", "utf-8")
    out, secrets = tmp_path / "relay.yaml", tmp_path / "relay.passwords.json"
    room_passwords.save(secrets, "adm", "gst")
    guest_config.prepare(old, out, VALUES, secrets, "repeater")
    assert load(out)["metrics"] == {"network_usage": False, "noise_floor_interval_s": 0}


US = {
    "frequency": 910_525_000,
    "bandwidth": 250_000,
    "spreading_factor": 10,
    "coding_rate": 5,
    "preamble_length": 16,
    "sync_word": 0x12,
}


def _first(tmp_path: Path, rule: str) -> tuple[Path, Path, Path]:
    """A role's files before its first start."""
    room_passwords.save(tmp_path / "g.json", "adm", "gst")
    name = "repeater" if rule == "repeater" else "room-server"
    return DEPLOY / f"{name}.example.yaml.template", tmp_path / "g.yaml", tmp_path / "g.json"


# The virtual modem refuses a guest that asks for other radio settings than the real radio's.
@pytest.mark.parametrize("rule", ["repeater", "room_server"])
def test_a_guest_follows_banshee_vs_radio_settings(tmp_path: Path, rule: str) -> None:
    template, out, secrets = _first(tmp_path, rule)
    for radio in (US, {**US, "spreading_factor": 8}):  # The first start, then a change.
        guest_config.prepare(template, out, VALUES, secrets, rule, radio=radio)
        kept = load(out)["radio"]
        assert {k: kept[k] for k in radio} == radio


@pytest.mark.parametrize("rule", ["repeater", "room_server"])
@pytest.mark.parametrize(
    "name", ["Book Club", 'The "Hill"', "Rpt\\1", "a\\tb", "{{token}}", "Banshee-RS💬", "it's: #1"]
)
def test_a_guest_has_the_name_set_on_the_screen(tmp_path: Path, rule: str, name: str) -> None:
    template, out, secrets = _first(tmp_path, rule)
    for named in (name, name, "Renamed"):
        guest_config.prepare(template, out, {**VALUES, "node_name": named}, secrets, rule)
        data = load(out)
        room = data["identities"]["room_servers"][0]["settings"] if rule != "repeater" else {}
        assert (room or data["repeater"])["node_name"] == named


def test_a_room_with_no_name_on_the_screen_keeps_its_templates(tmp_path: Path) -> None:
    template, out, secrets = _first(tmp_path, "room_server")
    unnamed = {k: v for k, v in VALUES.items() if k != "node_name"}
    for _ in range(2):
        guest_config.prepare(template, out, unnamed, secrets, "room_server")
        assert load(out)["identities"]["room_servers"][0]["settings"]["node_name"] == "My Room"


@pytest.mark.parametrize("rule", ["repeater", "room_server"])
def test_a_guest_waits_for_its_passwords_and_says_so(tmp_path: Path, rule: str) -> None:
    template, out, secrets = _first(tmp_path, rule)
    secrets.unlink()
    with pytest.raises(ValueError, match="no admin and guest password yet: set it on the admin"):
        guest_config.prepare(template, out, VALUES, secrets, rule)
    room_passwords.save(secrets, "adm", None)
    with pytest.raises(ValueError, match="no guest password yet"):
        guest_config.prepare(template, out, VALUES, secrets, rule)
    assert not out.exists()
