"""Item 12: the banshee-v advert marker (docs/requirements/advert-marker.md).

Every banshee-v role's advert carries MeshCore's feature 2 field set to MARK, inside the signed
part. banshee-v keeps the keys of marked nodes it hears, so its repeater can leave their packets
alone. Only packets that carry a sender's whole key can be matched: adverts and anonymous
requests. Other packets name their sender by one byte at most, which many nodes share.
"""

from __future__ import annotations

import json
import logging
import struct
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from banshee_v.files import in_background, log_failure, write_atomic

log = logging.getLogger(__name__)

MARK = 0x5642  # "BV": banshee-v.
LIMIT = 1000  # Marked nodes kept; the oldest heard is dropped first.

ADVERT, ANON_REQ = 0x04, 0x07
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


class MarkedNodes:
    """Keys of the marked nodes banshee-v has heard, newest last."""

    def __init__(self, limit: int = LIMIT) -> None:
        self._limit = limit
        self._keys: OrderedDict[bytes, None] = OrderedDict()
        self._file: Path | None = None

    def keep_in(self, file: Path) -> None:
        """Read the record from file and save it there at every change, so a restart keeps it."""
        self._file = file
        self._keys.clear()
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
            return
        newest = next(reversed(self._keys), None) == advert.key
        self._keys.pop(advert.key, None)
        self._keys[advert.key] = None
        while len(self._keys) > self._limit:
            self._keys.popitem(last=False)
        if not newest:  # Hearing the newest again changes nothing worth a write.
            self._save()

    def is_from(self, packet: bytes, mine: bytes | None = None) -> bool:
        """Whether a packet came from a marked node other than mine, by its whole key."""
        found = _parse(packet)
        if found is None:
            return False
        kind, payload = found
        if kind == ADVERT:
            key = payload[:KEY_BYTES]
            if key == mine:
                return False
            if key in self._keys:
                return True
            advert = read_advert(packet)
            return advert is not None and advert.marked
        if kind == ANON_REQ:
            key = payload[1 : 1 + KEY_BYTES]
            return key != mine and key in self._keys
        return False


# One record per service: the switch feeds every packet heard; repeater rules read it.
MARKED_NODES = MarkedNodes()
