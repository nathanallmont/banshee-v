"""A companion's contacts, channels, name and settings, kept in one private file across restarts.

openHop's companion keeps these in memory only; its save hooks are left empty for the host to fill.
The radio settings are not kept here: banshee-v's settings file owns them.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.metadata
import ipaddress
import json
import logging
from pathlib import Path
from typing import Any

from openhop_core.companion.companion_radio import CompanionRadio
from openhop_core.companion.frame_server.server import CompanionFrameServer
from openhop_core.companion.models import Channel

from banshee_v import isolation
from banshee_v.files import write_atomic
from banshee_v.known_paths import KnownPaths, KnownPathSends
from banshee_v.marker import MARK

log = logging.getLogger(__name__)
VERSION = 1
# What the MeshCore app (and anything reading device info) sees as the companion's model.
DEVICE_MODEL = "banshee-v"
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
    if exclusive and path.exists():
        raise FileExistsError(f"companion state {path} already exists")
    write_atomic(path, json.dumps({"version": VERSION, **state}, indent=1))


def set_prefs(path: Path, prefs: dict[str, Any]) -> None:
    """Change saved settings of a stopped companion; a companion never run has nothing to change."""
    state = read_state(path)
    if state is None:
        return
    state.pop("version")
    state["prefs"].update(prefs)
    write_state(path, state)


class PersistentCompanion(KnownPathSends, CompanionRadio):  # type: ignore[misc]
    """openHop's companion with its save hooks filled: prefs, contacts and channels in one file.

    AC16: it shares the host's radio, so it never repeats other nodes' packets (MeshCore's
    client repeat); the app's Repeat Mode save is acknowledged and changes nothing.
    AC17: path_hash_mode is the preset's, for a companion with none saved yet.
    """

    def __init__(
        self,
        *args: Any,
        state_file: Path,
        path_hash_mode: int | None = None,
        paths: KnownPaths | None = None,
        **kwargs: Any,
    ) -> None:
        self.paths = paths
        self._state_file = state_file
        self._path_hash_mode = path_hash_mode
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
        self.prefs.advert_feature2 = MARK  # Item 12: every advert says banshee-v; never saved.
        saved = {} if self._saved is None else self._saved["prefs"]
        if self._path_hash_mode is not None and "path_hash_mode" not in saved:
            self.prefs.path_hash_mode = self._path_hash_mode
        for key in KEPT_PREFS:
            if key in saved:
                setattr(self.prefs, key, saved[key])
        self.prefs.client_repeat = 0

    def supports_client_repeat(self) -> bool:
        return False

    def set_client_repeat(self, value: int) -> None:
        super().set_client_repeat(0)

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


def app_name(raw: bytes) -> str | None:
    """An app's own name made safe to show: printable, at most 32 characters; None if empty."""
    text = raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")
    clean = "".join(ch for ch in text if ch.isprintable()).strip()[:32]
    return clean or None


def device_version() -> str:
    """banshee-v's installed version, for the device info reply."""
    try:
        return importlib.metadata.version("banshee-v")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


class PersistentFrameServer(CompanionFrameServer):  # type: ignore[misc]
    """Save hooks routed to the state file, plus MeshCore's raw-packet log push.

    AC14: only loopback and the allowed addresses may connect, checked before openHop's
    one-client eviction, so a refused address can never push the phone off. Every connection
    is logged, and the address holding the companion is kept for the screen.
    """

    def __init__(self, *args: Any, allow: tuple[str, ...] = (), **kwargs: Any) -> None:
        kwargs.setdefault("device_model", DEVICE_MODEL)
        kwargs.setdefault("device_version", device_version())
        super().__init__(*args, **kwargs)
        self._allow = frozenset(allow)
        self.client: str | None = None
        self.app_name: str | None = None

    def allowed(self, address: str | None) -> bool:
        if not address:
            return False
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        return ip.is_loopback or str(ip) in self._allow

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        address = str(peer[0]) if peer else None
        if not self.allowed(address):
            log.warning("companion port %s refused a client from %s", self.port, address)
            writer.close()
            return
        if isolation.from_guest(peer, writer.get_extra_info("sockname")):
            # Guest isolation AC3: a room server or repeater is on 127.0.0.1 but is not the host.
            log.warning("companion port %s refused a room server or repeater", self.port)
            writer.close()
            return
        log.info("companion port %s: client %s connected", self.port, address)
        self.client, self.app_name = address, None
        try:
            await super()._handle_client(reader, writer)
        finally:
            if self.client == address:
                self.client, self.app_name = None, None
            log.info("companion port %s: client %s left", self.port, address)

    async def _cmd_app_start(self, data: bytes) -> None:
        """MeshCore's app start: version, 6 reserved bytes, then the app's name (kept)."""
        self.app_name = app_name(data[7:]) if len(data) >= 7 else None
        await super()._cmd_app_start(data)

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
