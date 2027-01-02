"""A new role's key never takes a first public-key byte another role already holds."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest

from banshee_v import keys
from banshee_v.build import _public_key, build_roles
from banshee_v.keys import write_key_file
from banshee_v.settings import load_settings
from test_service import settings_for
from test_settings_keys import GOOD, write


def clashing(seed: bytes) -> bytes:
    """Another seed whose public key starts with the same byte."""
    first = _public_key(seed)[0]
    while True:
        other = secrets.token_bytes(32)
        if other != seed and _public_key(other)[0] == first:
            return other


def test_a_new_key_steps_round_a_first_byte_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_for(tmp_path)
    second = next(r for r in settings.roles if r.name == "second")
    held = secrets.token_bytes(32)
    while _public_key(held)[0] in keys.RESERVED_FIRST_BYTES:
        held = secrets.token_bytes(32)
    second.key_file.parent.mkdir(parents=True, exist_ok=True)
    write_key_file(second.key_file, held)
    # The first seed offered for the new companion clashes with the second role's key.
    offered: Iterator[bytes] = iter([clashing(held)])
    real = secrets.token_bytes
    monkeypatch.setattr(secrets, "token_bytes", lambda n: next(offered, None) or real(n))
    build_roles(load_settings(tmp_path / "s.toml"))
    companion = next(r for r in settings.roles if r.name == "companion")
    made = companion.key_file.read_bytes()
    assert _public_key(made)[0] != _public_key(held)[0]


def test_keys_made_together_never_share_a_first_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = secrets.token_bytes(32)
    while _public_key(first)[0] in keys.RESERVED_FIRST_BYTES:
        first = secrets.token_bytes(32)
    offered: Iterator[bytes] = iter([first, clashing(first)])
    real = secrets.token_bytes
    monkeypatch.setattr(secrets, "token_bytes", lambda n: next(offered, None) or real(n))
    built = build_roles(settings_for(tmp_path))
    assert len(built) == 2  # Built at all means no two roles share a first byte.


APP = """
[[roles]]
name = "bot"
kind = "app"
share = 0.01
key_file = "keys/bot.key"
token_file = "keys/bot.token"
state_file = "state/bot.json"
node_name = "Bot"
port = 5020
advert_interval_hours = 12
"""


def test_item_27_a_new_app_never_shares_a_first_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clash, fresh = b"\x01" * 32, b"\x02" * 32
    write_key_file(tmp_path / "keys" / "companion.key", clash)
    drawn = iter([b"\x05" * 32, clash, fresh])
    monkeypatch.setattr("banshee_v.keys.secrets.token_bytes", lambda _: next(drawn, b"\x07" * 32))
    settings = load_settings(write(tmp_path, GOOD + APP))
    roles = build_roles(settings)
    assert (tmp_path / "keys" / "bot.key").read_bytes() == fresh
    first = {role.public_key()[0] for role in roles.values()}  # type: ignore[attr-defined]
    assert len(first) == 3
    assert len((tmp_path / "keys" / "bot.token").read_text("utf-8")) >= 32


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("advert_interval_hours = 12", "advert_interval_hours = 2"),
        ("advert_interval_hours = 12", 'advert_interval_hours = 12\nbind = "0.0.0.0"'),
        ("advert_interval_hours = 12", "advert_interval_hours = 12\ndata_channels = [5]"),
        ('token_file = "keys/bot.token"\n', ""),
    ],
)
def test_item_27_a_wrong_app_entry_stops_the_start(tmp_path: Path, old: str, new: str) -> None:
    with pytest.raises(ValueError, match="roles"):
        load_settings(write(tmp_path, GOOD + APP.replace(old, new)))


BOT = """
[[roles]]
name = "greeter{n}"
kind = "bot"
share = 0.0001
key_file = "keys/greeter{n}.key"
state_file = "state/greeter{n}.json"
bot_file = "state/greeter{n}.bot.json"
node_name = "Greeter"
advert_interval_hours = 12
"""


def test_item_41_bots_need_no_port_and_keep_their_own_keys(tmp_path: Path) -> None:
    ten = "".join(BOT.format(n=n) for n in range(10))
    settings = load_settings(write(tmp_path, GOOD + ten))
    roles = build_roles(settings)  # Their files are missing, which stops only them.
    assert len(roles) == 12
    assert len({role.public_key()[0] for role in roles.values()}) == 12  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="at most 10 bots"):
        load_settings(write(tmp_path, GOOD + ten + BOT.format(n=10)))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("share = 0.0001", "share = 0.0001\nport = 5020"),
        ('bot_file = "state/greeter0.bot.json"\n', ""),
        ('state_file = "state/greeter0.json"\n', ""),
        ("hours = 12", "hours = 2"),
        ("share = 0.0001", 'share = 0.0001\ntoken_file = "x"'),
    ],
)
def test_item_41_a_wrong_bot_entry_stops_the_start(tmp_path: Path, old: str, new: str) -> None:
    text = BOT.format(n=0)
    assert old in text
    with pytest.raises(ValueError, match="roles"):
        load_settings(write(tmp_path, GOOD + text.replace(old, new)))
