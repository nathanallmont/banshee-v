"""Shared readers (docs/requirements/shared-readers.md): health and echo files for one group."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from banshee_v import echoes, readers
from banshee_v.echoes import EchoTracker
from banshee_v.files import write_atomic
from banshee_v.service import write_health

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX groups and modes")
# Looked up at run time: these exist only on POSIX, where the tests using them run.
_getgid = getattr(os, "getgid", lambda: 0)
_getgroups = getattr(os, "getgroups", list)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_no_group_means_no_sharing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readers, "_group_id", lambda name: None)
    assert readers.readers_gid() is None


@posix_only
def test_a_group_banshee_v_is_not_in_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    other = max([*_getgroups(), _getgid()]) + 12345
    monkeypatch.setattr(readers, "_group_id", lambda name: other)
    assert readers.readers_gid() is None


@posix_only
def test_shared_files_are_640_for_the_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(readers, "_group_id", lambda name: _getgid())
    old = os.umask(0o077)  # As the service runs.
    try:
        write_health(tmp_path / "health.json", {"airtime_used_s": 1.0, "airtime_limit_s": 360.0})
        write_atomic(tmp_path / "private.json", "{}")
    finally:
        os.umask(old)
    health = tmp_path / "health.json"
    assert _mode(health) == 0o640 and health.stat().st_gid == _getgid()
    assert _mode(tmp_path / "private.json") == 0o600  # Everything else stays banshee-v only.


@posix_only
def test_without_the_group_health_stays_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(readers, "_group_id", lambda name: None)
    old = os.umask(0o077)
    try:
        write_health(tmp_path / "health.json", {})
    finally:
        os.umask(old)
    assert _mode(tmp_path / "health.json") == 0o600


def test_health_keeps_its_contract(tmp_path: Path) -> None:
    write_health(tmp_path / "health.json", {"airtime_used_s": 1.5, "airtime_limit_s": 360.0})
    data: dict[str, Any] = json.loads((tmp_path / "health.json").read_text("utf-8"))
    assert data["airtime_used_s"] == 1.5 and data["airtime_limit_s"] == 360.0


def test_the_echo_log_and_its_rollover_are_shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared: list[Path] = []
    monkeypatch.setattr(readers, "share", shared.append)
    monkeypatch.setattr(echoes, "MAX_LOG_BYTES", 10)
    tracker = EchoTracker(log_file=tmp_path / "echoes.jsonl")
    tracker._write(['{"at": 1}'])
    tracker._write(['{"at": 2}'])  # Past 10 bytes: the first moves to .1, keeping its mode.
    assert shared == [tmp_path / "echoes.jsonl", tmp_path / "echoes.jsonl"]
    assert (tmp_path / "echoes.jsonl.1").read_text("utf-8") == '{"at": 1}\n'


@posix_only
def test_the_echo_log_is_640_for_the_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readers, "_group_id", lambda name: _getgid())
    old = os.umask(0o077)
    try:
        EchoTracker(log_file=tmp_path / "echoes.jsonl")._write(['{"at": 1}'])
    finally:
        os.umask(old)
    assert _mode(tmp_path / "echoes.jsonl") == 0o640
