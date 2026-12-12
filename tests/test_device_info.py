"""Each companion tells the MeshCore app it is banshee-v, with banshee-v's version."""

from __future__ import annotations

import asyncio
import importlib.metadata
from pathlib import Path

import pytest

from banshee_v.companion_state import DEVICE_MODEL, PersistentFrameServer, device_version
from test_repeat_and_path_hash import companion

MODEL = slice(20, 60)
VERSION = slice(60, 80)


def text(field: bytes) -> str:
    return field.split(b"\0", 1)[0].decode()


def device_info(tmp_path: Path) -> bytes:
    sent: list[bytes] = []

    async def body() -> None:
        server = PersistentFrameServer(companion(tmp_path), "aa", port=0)
        server._write_frame = sent.append
        await server._cmd_device_query(b"\x09")

    asyncio.run(body())
    return sent[0]


def test_the_model_is_banshee_v(tmp_path: Path) -> None:
    assert DEVICE_MODEL == "banshee-v"
    assert text(device_info(tmp_path)[MODEL]) == "banshee-v"


def test_the_version_is_banshee_vs_own(tmp_path: Path) -> None:
    # The installed package's version; "unknown" when run from source (as in CI).
    assert text(device_info(tmp_path)[VERSION]) == device_version()


def test_an_uninstalled_banshee_v_says_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    assert device_version() == "unknown"


def test_the_frame_keeps_meshcores_layout(tmp_path: Path) -> None:
    frame = device_info(tmp_path)
    assert frame[0] == 13  # RESP_CODE_DEVICE_INFO
    assert len(frame) == 82
