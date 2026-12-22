"""Item 26 AC9: the private channels' keys: made, imported, kept across a restart, never lost."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from banshee_v.carriers import PUBLIC_KEY
from banshee_v.channel_keys import MAX_CHANNELS, ChannelKeys

HEX = "00112233445566778899aabbccddeeff"


def test_made_and_imported_keys_survive_a_restart(tmp_path: Path) -> None:
    file = tmp_path / "keys" / "data-channels.json"
    keys = ChannelKeys(file)
    assert keys.all_keys() == [PUBLIC_KEY]
    keys.add("Family")
    keys.add(" Work ", HEX.upper())
    assert len(keys.key("Family")) == 16
    again = ChannelKeys(file)
    assert again.names() == ["Family", "Work"]
    assert again.key("Family") == keys.key("Family")
    assert again.key("Work").hex() == HEX
    assert again.all_keys() == [PUBLIC_KEY, again.key("Family"), again.key("Work")]
    if sys.platform != "win32":
        assert stat.S_IMODE(file.stat().st_mode) == 0o600


def test_two_new_keys_differ(tmp_path: Path) -> None:
    keys = ChannelKeys(tmp_path / "k.json")
    keys.add("a")
    keys.add("b")
    assert keys.key("a") != keys.key("b")


@pytest.mark.parametrize(
    ("name", "key", "why"),
    [
        ("", "", "name"),
        ("x" * 33, "", "name"),
        ("bad\nname", "", "name"),
        ("FAMILY", "", "already"),
        ("Public", "", "public"),
        ("new", "abc", "32 hex"),
        ("new", "zz" * 16, "32 hex"),
        ("new", HEX, "same key"),
        ("new", PUBLIC_KEY.hex(), "public"),
        ("new", "00" * 16, "zeros"),
    ],
)
def test_a_refused_channel_changes_nothing(tmp_path: Path, name: str, key: str, why: str) -> None:
    keys = ChannelKeys(tmp_path / "k.json")
    keys.add("Family", HEX)
    before = (tmp_path / "k.json").read_bytes()
    with pytest.raises(ValueError, match=why) as refused:
        keys.add(name, key)
    assert HEX not in str(refused.value)
    assert (tmp_path / "k.json").read_bytes() == before
    assert keys.names() == ["Family"]


def test_there_is_a_limit(tmp_path: Path) -> None:
    keys = ChannelKeys(tmp_path / "k.json")
    for n in range(MAX_CHANNELS):
        keys.add(f"c{n}")
    with pytest.raises(ValueError, match=str(MAX_CHANNELS)):
        keys.add("one more")


def test_removing_one_leaves_the_others(tmp_path: Path) -> None:
    keys = ChannelKeys(tmp_path / "k.json")
    keys.add("a", HEX)
    keys.add("b")
    keys.remove("a")
    assert ChannelKeys(tmp_path / "k.json").names() == ["b"]
    with pytest.raises(KeyError):
        keys.remove("a")
    with pytest.raises(KeyError):
        keys.key("a")


@pytest.mark.parametrize("text", ["{", "[]", '{"a": "zz"}', '{"a": 5}', '{"a": "00"}'])
def test_a_damaged_file_is_never_written_over(tmp_path: Path, text: str) -> None:
    file = tmp_path / "k.json"
    file.write_text(text, "utf-8")
    keys = ChannelKeys(file)
    assert keys.all_keys() == [PUBLIC_KEY]
    with pytest.raises(ValueError, match="cannot be read"):
        keys.add("new")
    assert file.read_text("utf-8") == text


def test_a_failed_write_keeps_what_was_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = ChannelKeys(tmp_path / "k.json")
    keys.add("a", HEX)

    def full(*_: object, **__: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("banshee_v.channel_keys.write_atomic", full)
    with pytest.raises(OSError, match="full"):
        keys.add("b")
    with pytest.raises(OSError, match="full"):
        keys.remove("a")
    assert keys.names() == ["a"]
    assert list(json.loads((tmp_path / "k.json").read_text("utf-8"))) == ["a"]
