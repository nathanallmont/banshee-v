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
