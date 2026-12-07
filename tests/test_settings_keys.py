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
node_name = "node"
port = 5000

[[roles]]
name = "second"
kind = "companion"
share = 0.04
key_file = "keys/second.key"
node_name = "node2"
port = 5001
bind = "192.0.2.1"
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


@pytest.mark.parametrize("size", [0, 31, 33, 64])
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
