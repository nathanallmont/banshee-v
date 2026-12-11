"""Slice 3a: settings fail closed; one key file per role, private and never overwritten."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from banshee_v.keys import SEED_BYTES, load_or_create_seed
from banshee_v.settings import Settings, load_settings

GOOD = """
[radio]
spreading_factor = 8
bandwidth_hz = 62500
coding_rate = 8
preamble_symbols = 16
frequency_hz = 869618000
tx_power_dbm = 10

[modem]
kind = "usb"
device = "/dev/ttyACM0"

[service]
health_file = "run/health.json"
health_interval_s = 30

[airtime]
total_fraction = 0.10
window_s = 3600

[health]
stale_after_s = 600

[[roles]]
name = "companion"
kind = "companion"
share = 0.04
key_file = "keys/companion.key"
state_file = "state/companion.json"
node_name = "node"
port = 5000

[[roles]]
name = "second"
kind = "companion"
share = 0.04
key_file = "keys/second.key"
state_file = "state/second.json"
node_name = "node2"
port = 5001
bind = "192.0.2.1"
allow = ["192.168.1.50"]
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "banshee-v.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_good_settings_load_with_defaults_and_paths_beside_the_file(tmp_path: Path) -> None:
    settings: Settings = load_settings(write(tmp_path, GOOD))
    assert settings.lora.spreading_factor == 8
    assert settings.shares == {"companion": 0.04, "second": 0.04}
    first, second = settings.roles
    assert first.bind == "127.0.0.1"
    assert second.bind == "192.0.2.1"
    assert first.key_file == tmp_path / "keys" / "companion.key"
    assert settings.stale_after_s == 600
    assert settings.frequency_hz == 869_618_000
    assert settings.tx_power_dbm == 10
    assert settings.modem.kind == "usb"
    assert settings.modem.device == "/dev/ttyACM0"
    assert settings.health_file == tmp_path / "run" / "health.json"
    assert settings.health_interval_s == 30


@pytest.mark.parametrize(
    ("change", "named"),
    [
        (("port = 5001\n", "port = 5001\ncolour = 1\n"), "colour"),
        (("[health]\nstale_after_s = 600\n", "[health]\n"), "stale_after_s"),
        (("coding_rate = 8", 'coding_rate = "8"'), "coding_rate"),
        (('name = "second"', 'name = "companion"'), "companion"),
        (("port = 5001", "port = 5000"), "5000"),
        (("port = 5001", "port = 80"), "port"),
        (
            (
                'kind = "companion"\nshare = 0.04\nkey_file = "keys/s',
                'kind = "x"\nshare = 0.04\nkey_file = "keys/s',
            ),
            "kind",
        ),
        (
            ('share = 0.04\nkey_file = "keys/second', 'share = 0.07\nkey_file = "keys/second'),
            "share",
        ),
        (("[airtime]", "[extra]\n[airtime]"), "extra"),
        (("tx_power_dbm = 10", "tx_power_dbm = 23"), "tx_power_dbm"),
        (("tx_power_dbm = 10\n", ""), "tx_power_dbm"),
        (("frequency_hz = 869618000", "frequency_hz = 2400000000"), "frequency_hz"),
        (('kind = "usb"', 'kind = "serial"'), "modem.kind"),
        (('device = "/dev/ttyACM0"', 'host = "x"'), "device"),
        (("health_interval_s = 30", "health_interval_s = 0"), "health_interval_s"),
        (('state_file = "state/second.json"\n', ""), "state_file"),
        # Console security AC2: the screen's role name rule holds for the file too.
        (('name = "companion"', 'name = "bad\\"><script>"'), r"roles\[0\]\.name"),
        (('name = "companion"', 'name = "two words"'), r"roles\[0\]\.name"),
    ],
)
def test_bad_settings_are_refused_naming_the_problem(
    tmp_path: Path, change: tuple[str, str], named: str
) -> None:
    old, new = change
    assert old in GOOD
    with pytest.raises(ValueError, match=named):
        load_settings(write(tmp_path, GOOD.replace(old, new, 1)))


def test_no_roles_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="roles"):
        load_settings(write(tmp_path, GOOD.split("[[roles]]")[0]))


def test_a_missing_key_file_is_created_private(tmp_path: Path) -> None:
    path = tmp_path / "keys" / "role.key"
    seed = load_or_create_seed(path)
    assert len(seed) == SEED_BYTES
    assert path.read_bytes() == seed
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_or_create_seed(path) == seed


def test_two_new_keys_differ(tmp_path: Path) -> None:
    assert load_or_create_seed(tmp_path / "a.key") != load_or_create_seed(tmp_path / "b.key")


@pytest.mark.parametrize("size", [0, 31, 33, 63, 65])
def test_a_key_file_of_the_wrong_size_is_refused_and_kept(tmp_path: Path, size: int) -> None:
    path = tmp_path / "role.key"
    path.write_bytes(b"\x01" * size)
    os.chmod(path, 0o600)
    with pytest.raises(ValueError, match="32"):
        load_or_create_seed(path)
    assert path.read_bytes() == b"\x01" * size


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_a_key_file_open_to_others_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "role.key"
    path.write_bytes(b"\x01" * SEED_BYTES)
    os.chmod(path, 0o644)
    with pytest.raises(PermissionError):
        load_or_create_seed(path)


def test_a_network_modem_reads_its_token_from_a_file(tmp_path: Path) -> None:
    text = GOOD.replace(
        'kind = "usb"\ndevice = "/dev/ttyACM0"',
        'kind = "tcp"\nhost = "192.0.2.5"\nport = 5055\ntoken_file = "modem.token"',
    )
    settings = load_settings(write(tmp_path, text))
    assert settings.modem.kind == "tcp"
    assert settings.modem.host == "192.0.2.5"
    assert settings.modem.port == 5055
    assert settings.modem.token_file == tmp_path / "modem.token"


def test_the_example_settings_in_the_repo_load() -> None:
    example = Path(__file__).parent.parent / "deploy" / "banshee-v.example.toml"
    settings = load_settings(example)
    assert [role.name for role in settings.roles] == ["companion"]
    assert all(role.bind == "127.0.0.1" for role in settings.roles)


GUEST = """
[[roles]]
name = "room"
kind = "guest"
share = 0.02
port = 5055
key_file = "keys/room.key"
host_key_file = "keys/room-host.key"
token_file = "keys/room.token"
command = ["openhop-repeater", "--config", "{{config_file}}"]
config_template = "room.yaml.template"
config_file = "state/room.yaml"
send_rule = "room_server"
"""


def test_a_guest_role_loads(tmp_path: Path) -> None:
    settings = load_settings(write(tmp_path, GOOD.replace("share = 0.04", "share = 0.03") + GUEST))
    room = settings.roles[-1]
    assert room.kind == "guest"
    assert room.command == ("openhop-repeater", "--config", "{{config_file}}")
    assert room.config_file == tmp_path / "state" / "room.yaml"
    assert room.send_rule == "room_server"


def test_a_guest_with_an_unknown_send_rule_is_refused(tmp_path: Path) -> None:
    text = GOOD.replace("share = 0.04", "share = 0.03") + GUEST.replace("room_server", "anything")
    with pytest.raises(ValueError, match="send_rule"):
        load_settings(write(tmp_path, text))


def test_meshcore_private_key_matches_the_public_key() -> None:
    from nacl.bindings import crypto_scalarmult_ed25519_base_noclamp
    from openhop_core.protocol.identity import LocalIdentity

    from banshee_v.keys import meshcore_private_key

    seed = bytes(range(32))
    key = meshcore_private_key(seed)
    assert len(key) == 64
    assert crypto_scalarmult_ed25519_base_noclamp(key[:32]) == LocalIdentity(seed).get_public_key()


def test_a_new_seed_is_made_until_acceptable(tmp_path: Path) -> None:
    seen: list[bytes] = []

    def second_try(seed: bytes) -> bool:
        seen.append(seed)
        return len(seen) == 2

    seed = load_or_create_seed(tmp_path / "k.key", second_try)
    assert seed == seen[1]


def test_a_guest_may_have_a_location(tmp_path: Path) -> None:
    base = GOOD.replace("share = 0.04", "share = 0.03") + GUEST
    settings = load_settings(write(tmp_path, base + "latitude = 51.5\nlongitude = -0.12\n"))
    assert settings.roles[-1].location == (51.5, -0.12)
    assert load_settings(write(tmp_path, base)).roles[-1].location is None


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("latitude = 51.5\n", "both latitude and longitude"),
        ("latitude = 91\nlongitude = 0\n", "latitude must be -90 to 90"),
        ("latitude = 0\nlongitude = 181\n", "longitude must be -180 to 180"),
    ],
)
def test_a_bad_guest_location_is_refused(tmp_path: Path, extra: str, message: str) -> None:
    base = GOOD.replace("share = 0.04", "share = 0.03") + GUEST
    with pytest.raises(ValueError, match=message):
        load_settings(write(tmp_path, base + extra))
