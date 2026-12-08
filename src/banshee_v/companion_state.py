"""A companion's contacts, channels, name and settings, kept in one private file across restarts.

openHop's companion keeps these in memory only; its save hooks are left empty for the host to fill.
The radio settings are not kept here: banshee-v's settings file owns them.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
from typing import Any

from openhop_core.companion.companion_radio import CompanionRadio
from openhop_core.companion.frame_server.server import CompanionFrameServer
from openhop_core.companion.models import Channel

VERSION = 1
# Writes wait this long after a change, so a busy mesh costs the SD card one write a minute at most.
SAVE_DELAY_S = 60.0
# Settings the app may change that are not radio settings.
KEPT_PREFS = (
    "node_name",
    "latitude",
    "longitude",
    "advert_loc_policy",
    "multi_acks",
    "telemetry_mode_base",
    "telemetry_mode_location",
    "telemetry_mode_environment",
    "manual_add_contacts",
    "autoadd_config",
    "autoadd_max_hops",
    "path_hash_mode",
)


def read_state(path: Path) -> dict[str, Any] | None:
    """The saved state, or None before the first save; a damaged file stops the start."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise ValueError(f"companion state {path} cannot be read: {err}") from None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ValueError(f"companion state {path} is from another version")
    for key, kind in (("prefs", dict), ("contacts", list), ("channels", list)):
        if not isinstance(data.get(key), kind):
            raise ValueError(f"companion state {path} has no valid {key}")
    return data


def write_state(path: Path, state: dict[str, Any], *, exclusive: bool = False) -> None:
    """Replace the file in one step, owner-only; with exclusive, never replace one that exists."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if exclusive and path.exists():
        raise FileExistsError(f"companion state {path} already exists")
    temporary = path.with_name(f".{path.name}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    fd = os.open(temporary, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"version": VERSION, **state}, handle, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


class PersistentCompanion(CompanionRadio):  # type: ignore[misc]
    """openHop's companion with its save hooks filled: prefs, contacts and channels in one file."""

    def __init__(self, *args: Any, state_file: Path, **kwargs: Any) -> None:
        self._state_file = state_file
        self._saved = read_state(state_file)
        self._dirty = asyncio.Event()
        self._loading = True
        super().__init__(*args, **kwargs)
        if self._saved is not None:
            self.contacts.load_from_dicts(self._saved["contacts"])
            for entry in self._saved["channels"]:
                self.channels.set(
                    entry["index"], Channel(entry["name"], bytes.fromhex(entry["secret"]))
                )
        self._loading = False

    def _load_prefs(self) -> None:
        if self._saved is None:
            return
        for key in KEPT_PREFS:
            if key in self._saved["prefs"]:
                setattr(self.prefs, key, self._saved["prefs"][key])

    def _save_prefs(self) -> None:
        if not self._loading:
            self._dirty.set()

    def mark_changed(self) -> None:
        self._dirty.set()

    def snapshot(self) -> dict[str, Any]:
        channels = []
        for index in range(self.channels.max_channels):
            channel = self.channels.get(index)
            if channel is not None:
                channels.append(
                    {"index": index, "name": channel.name, "secret": channel.secret.hex()}
                )
        return {
            "prefs": {key: getattr(self.prefs, key) for key in KEPT_PREFS},
            "contacts": self.contacts.to_dicts(),
            "channels": channels,
        }

    def save_now(self) -> None:
        self._dirty.clear()
        write_state(self._state_file, self.snapshot())

    async def keep_saved(self, delay_s: float = SAVE_DELAY_S) -> None:
        """Save after changes, at most once per delay; saves any last change when cancelled."""
        try:
            while True:
                await self._dirty.wait()
                await asyncio.sleep(delay_s)
                self.save_now()
        finally:
            if self._dirty.is_set():
                with contextlib.suppress(OSError):
                    self.save_now()


class PersistentFrameServer(CompanionFrameServer):  # type: ignore[misc]
    """Save hooks routed to the state file, plus MeshCore's raw-packet log push."""

    # openHop leaves this push to the host; MeshCore sends it and the Live feed needs it.
    def _setup_push_callbacks(self) -> None:
        super()._setup_push_callbacks()
        self.bridge.add_push_callback("rx_log_data", self._on_rx_log_data)

    def _teardown_push_callbacks(self) -> None:
        super()._teardown_push_callbacks()
        self.bridge.remove_push_callback("rx_log_data", self._on_rx_log_data)

    def _on_rx_log_data(self, snr: float, rssi: int, raw: bytes) -> None:
        self.push_rx_raw(snr, rssi, raw)

    async def _persist_contact(self, contact: Any) -> None:
        self.bridge.mark_changed()

    async def _save_contacts(self) -> None:
        self.bridge.mark_changed()

    async def _save_channels(self) -> None:
        self.bridge.mark_changed()
