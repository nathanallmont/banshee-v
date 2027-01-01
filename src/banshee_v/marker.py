"""Item 12: the banshee-v advert marker (docs/requirements/advert-marker.md).

Every banshee-v role's advert carries MeshCore's feature 2 field set to MARK, inside the signed
part. banshee-v keeps the keys of marked nodes it hears, and when, how and under what name it last
heard each, for the admin screen. Only adverts carry it: other packets name their sender by one
byte at most, which many nodes share.
"""

from __future__ import annotations

import json
import logging
import struct
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from banshee_v.files import in_background, log_failure, write_atomic

log = logging.getLogger(__name__)

MARK = 0x5642  # "BV": banshee-v.
LIMIT = 1000  # Marked nodes kept; the oldest heard is dropped first.
SHOWN = 50  # On the admin screen, the latest heard first.
SAME_S = 60.0  # Copies of one advert arrive this close together.
SAVE_S = 3600.0  # When only the time moved on, to spare the SD card.
KINDS = {1: "companion", 2: "repeater", 3: "room server", 4: "sensor"}

ADVERT = 0x04
KEY_BYTES, TIME_BYTES, SIGNATURE_BYTES = 32, 4, 64
HAS_LOCATION, HAS_FEATURE1, HAS_FEATURE2, HAS_NAME = 0x10, 0x20, 0x40, 0x80


@dataclass(frozen=True)
class Advert:
    key: bytes
    marked: bool
    location: tuple[float, float] | None
    name: str | None = None  # The node's own words, printable characters only.
    kind: int = 0  # MeshCore's node type: 1 companion, 2 repeater, 3 room server, 4 sensor.


def _parse(packet: bytes) -> tuple[int, bytes] | None:
    from openhop_core.protocol.packet import Packet

    parsed = Packet()
    try:
        parsed.read_from(packet)
        return int(parsed.get_payload_type()), bytes(parsed.get_payload())
    except Exception:
        return None


def read_advert(packet: bytes) -> Advert | None:
    """A validly signed advert's key, marker, location and name; None for anything else."""
    from openhop_core.protocol.identity import Identity

    found = _parse(packet)
    if found is None or found[0] != ADVERT:
        return None
    payload = found[1]
    start = KEY_BYTES + TIME_BYTES
    appdata = payload[start + SIGNATURE_BYTES :]
    if not appdata:
        return None
    key, signature = payload[:KEY_BYTES], payload[start : start + SIGNATURE_BYTES]
    try:
        if not Identity(key).verify(payload[:start] + appdata, signature):
            return None
    except Exception:
        return None
    flags, at = appdata[0], 1
    location = None
    try:
        if flags & HAS_LOCATION:
            lat, lon = struct.unpack_from("<ii", appdata, at)
            location, at = (lat / 1_000_000, lon / 1_000_000), at + 8
        if flags & HAS_FEATURE1:
            at += 2
        feature2 = 0
        if flags & HAS_FEATURE2:
            feature2, at = struct.unpack_from("<H", appdata, at)[0], at + 2
    except struct.error:
        return None
    name = None
    if flags & HAS_NAME:
        text = appdata[at:].decode("utf-8", "replace")
        name = "".join(ch for ch in text if ch.isprintable()) or None
    return Advert(key=key, marked=feature2 == MARK, location=location, name=name, kind=flags & 0x0F)


@dataclass(frozen=True)
class Seen:
    """How a marked node was last heard."""

    at: float  # By the host's clock, so that it means the same after a restart.
    name: str | None
    kind: int
    hops: int | None
    snr: float | None  # Of the last hop, so it says how well we hear the node only at 0 hops.


def _hops(packet: bytes) -> int | None:
    from openhop_core.protocol.packet import Packet

    parsed = Packet()
    try:
        parsed.read_from(packet)
        return len(parsed.get_path_hashes()) if parsed.is_route_flood() else 0
    except Exception:
        return None


class MarkedNodes:
    """Keys of the marked nodes banshee-v has heard, newest last."""

    def __init__(self, limit: int = LIMIT, *, wall: Callable[[], float] = time.time) -> None:
        self._limit = limit
        self._wall = wall
        self._keys: OrderedDict[bytes, None] = OrderedDict()
        self._seen: dict[bytes, Seen] = {}
        self._file: Path | None = None
        self._seen_file: Path | None = None
        self._seen_saved: dict[bytes, Seen] = {}

    def keep_in(self, file: Path) -> None:
        """Read the record from file and save it there at every change, so a restart keeps it."""
        self._file = file
        self._seen_file = file.with_name(f"{file.stem}-seen.json")
        self._keys.clear()
        self._seen = self._read_seen(self._seen_file)
        self._seen_saved = dict(self._seen)
        if not file.exists():
            return
        try:
            saved = json.loads(file.read_text("utf-8"))
            keys = [bytes.fromhex(key) for key in saved]
            if not isinstance(saved, list) or any(len(key) != KEY_BYTES for key in keys):
                raise ValueError("not a list of 32-byte keys")
        except (ValueError, TypeError, UnicodeDecodeError) as err:
            log.warning("marked nodes file %s is damaged (%s); starting an empty one", file, err)
            return
        for key in keys[-self._limit :]:
            self._keys[key] = None

    @staticmethod
    def _read_seen(file: Path) -> dict[bytes, Seen]:
        """Apart from the keys, whose file an earlier banshee-v must still be able to read."""
        if not file.exists():
            return {}
        try:
            found = {}
            for key, one in json.loads(file.read_text("utf-8")).items():
                name, hops, snr = one["name"], one["hops"], one["snr"]
                found[bytes.fromhex(key)] = Seen(
                    at=float(one["at"]),
                    name=None if name is None else str(name),
                    kind=int(one["kind"]),
                    hops=None if hops is None else int(hops),
                    snr=None if snr is None else float(snr),
                )
            return found
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as err:
            log.warning("marked nodes file %s is damaged (%s); starting an empty one", file, err)
            return {}

    def _save_seen(self) -> None:
        if self._seen_file is None:
            return
        self._seen_saved = dict(self._seen)
        text = json.dumps({key.hex(): asdict(one) for key, one in self._seen.items()}) + "\n"
        in_background(write_atomic, self._seen_file, text).add_done_callback(
            log_failure("marked nodes' names")
        )

    def _note(self, key: bytes, now: Seen) -> None:
        before = self._seen.get(key)
        if (
            before is not None
            and before.hops is not None
            and 0 <= now.at - before.at < SAME_S
            and (now.hops is None or now.hops >= before.hops)
        ):
            now = Seen(now.at, now.name, now.kind, before.hops, before.snr)
        self._seen[key] = now
        saved = self._seen_saved.get(key)
        if (
            saved is None
            or (saved.name, saved.kind) != (now.name, now.kind)
            or not 0 <= now.at - saved.at < SAVE_S
        ):
            self._save_seen()

    def snapshot(
        self,
        ours: Collection[bytes] = (),
        name_of: Callable[[str], str | None] = lambda _key: None,
    ) -> dict[str, Any]:
        """The others, latest heard first. One kept before names were shows what is known."""
        others = [key for key in reversed(self._keys) if key not in ours]
        nodes = []
        for key in others[:SHOWN]:
            seen = self._seen.get(key)
            nodes.append(
                {
                    "key": key.hex(),
                    "name": (seen.name if seen else None) or name_of(key.hex()),
                    "kind": KINDS.get(seen.kind) if seen else None,
                    "at": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(seen.at)) if seen else None,
                    "hops": seen.hops if seen else None,
                    "snr": seen.snr if seen else None,
                }
            )
        return {"count": len(others), "nodes": nodes}

    def _save(self) -> None:
        if self._file is not None:
            text = json.dumps([key.hex() for key in self._keys]) + "\n"
            in_background(write_atomic, self._file, text).add_done_callback(
                log_failure("marked nodes")
            )

    def __len__(self) -> int:
        return len(self._keys)

    def __iter__(self) -> Iterator[bytes]:
        return iter(self._keys)

    def __contains__(self, key: object) -> bool:
        return key in self._keys

    def heard(self, packet: bytes, rssi: int | None, snr: float | None) -> None:
        """Keep a marked advert's key; an unmarked advert from a kept key forgets it."""
        advert = read_advert(packet)
        if advert is None:
            return
        if not advert.marked:
            if self._keys.pop(advert.key, False) is None:
                self._save()
                if self._seen.pop(advert.key, None) is not None:
                    self._save_seen()
            return
        newest = next(reversed(self._keys), None) == advert.key
        self._keys.pop(advert.key, None)
        self._keys[advert.key] = None
        while len(self._keys) > self._limit:
            self._seen.pop(self._keys.popitem(last=False)[0], None)
        self._note(advert.key, Seen(self._wall(), advert.name, advert.kind, _hops(packet), snr))
        if not newest:  # Hearing the newest again changes nothing worth a write.
            self._save()


# One record per service: the switch feeds every packet heard.
MARKED_NODES = MarkedNodes()
