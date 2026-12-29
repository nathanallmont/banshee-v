"""Item 22 part 1 (docs/requirements/backbone.md): one other banshee-v site, over the internet.

One site makes a code and listens; the other takes the code and connects. The connection is TLS
1.3. The code holds the listener's certificate fingerprint, so the one who connects knows who
answered, and a secret, sent first inside TLS, so the listener knows who connected before it reads
anything more. The first connection swaps the code's secret for a new one: a code works once.

Then frames: two bytes of length, one of type, the body. They carry the nodes each site hosts, as
their own signed adverts, and encrypted messages and confirmations between those nodes. Once both
owners say so (item 34), each site's repeater also passes the other what ordinary radios say.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import logging
import random
import re
import secrets
import ssl
import struct
import time
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from banshee_v import tls
from banshee_v.cells import (
    ADDRESSED,
    CHAT_NODE,
    REPEATER,
    Crossing,
    Heard,
    Listed,
    Tally,
    may_cross,
)
from banshee_v.cells import STAMP as STAMPED
from banshee_v.files import in_background, log_failure, write_atomic
from banshee_v.link_sends import ACK, ADVERT, TXT, packet_of, read
from banshee_v.marker import read_advert
from banshee_v.send_rules import HeardPackets, OwnPackets

log = logging.getLogger(__name__)
PORT = 8444  # Suggested; the owner may choose another.
SPEAKS = (1, 1)  # This protocol's version, and the oldest it can still talk to.
HELLO, KEPT, NODES, PACKET, PING, END, HEARD = 1, 2, 3, 4, 5, 6, 7
ROUTER, CARRY = 8, 9  # Item 34.
MAX_FRAME = 16_384
MAX_NODES = 64
MAX_PAYLOAD = 184  # MeshCore's.
FLOOD = 1  # MeshCore's route type.
SECRET_BYTES = 32
KEY_BYTES = 32
CODE = "BV1-"
CODE_S = 24 * 3600.0
MAX_UNPROVEN = 8
MAX_UNPROVEN_EACH = 4
PROVE_S = 10.0
TICK_S = 10.0
DEAD_S = 45.0  # The other end sends something each tick.
RETRY_S = (2.0, 60.0)
RATE, BURST = 5.0, 20  # Messages and confirmations a second taken, and at once.
FRAME_RATE, FRAME_BURST = 20.0, 200  # Anything at all: more than this is not banshee-v.
LIST_RATE, LIST_BURST = 0.5, 10  # Lists of nodes a second: each entry's signature is checked.
TELL_AT_ONCE = 64  # Nodes heard, told in one tick.
CARRY_RATE, CARRY_BURST = 1.0, 20  # Packets a second given to our repeater; airtime is AC10.
STAMP = struct.Struct(">d")  # AC11: when it was written, by the sender's own clock.
LATE_S = 5.0  # Longer on the way than usual: held up by a line that was down, so dropped.
QUIET_S = 25.0  # Nothing from the other site for two ticks: as good as down for the radio areas.
MAX_PICKED = 20  # AC9: nodes of the other area announced here.
ANNOUNCE_GAP_S = 60.0  # Between two of them, so that messages have most of the airtime.
ANNOUNCE_AGAIN_S = 2 * 3600.0  # One that did not get on the air; the repeater forgets in an hour.
MAX_SHOWN = 30  # Nodes of each area, on the console.
MAX_UNSENT = 65_536
REFUSED_EVERY_S = 600.0
DAY_S = 24 * 3600.0
_ADDRESS = re.compile(r"[A-Za-z0-9:](?:[A-Za-z0-9.:-]{0,251}[A-Za-z0-9])?")


class LinkError(ValueError):
    """Why the link could not be set up, in words for the screen."""


def make_code(address: str, port: int, fingerprint: bytes, secret: bytes) -> str:
    if not _ADDRESS.fullmatch(address):
        raise LinkError("the address must be a name or an IP address, with nothing else in it")
    body = fingerprint + secret + struct.pack(">H", port) + address.encode()
    return CODE + base64.urlsafe_b64encode(body).decode().rstrip("=")


def read_code(code: str) -> tuple[str, int, bytes, bytes]:
    """Address, port, certificate fingerprint and secret."""
    text = "".join(code.split())
    try:
        if not text.startswith(CODE):
            raise ValueError
        inner = text[len(CODE) :].encode("ascii")
        body = base64.b64decode(inner + b"=" * (-len(inner) % 4), altchars=b"-_", validate=True)
        fingerprint, secret, rest = body[:32], body[32:64], body[64:]
        (port,), address = struct.unpack(">H", rest[:2]), rest[2:].decode("ascii")
        if not port or not _ADDRESS.fullmatch(address):
            raise ValueError
    except (ValueError, struct.error, binascii.Error):
        raise LinkError("that is not a link code; copy all of it from the other site") from None
    return address, port, fingerprint, secret


def frame(kind: int, body: bytes = b"") -> bytes:
    return struct.pack(">HB", len(body), kind) + body


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    size, kind = struct.unpack(">HB", await reader.readexactly(3))
    if size > MAX_FRAME:
        raise ValueError("a frame too long")
    return kind, await reader.readexactly(size)


def packed_packet(to: bytes, frm: bytes, kind: int, payload: bytes) -> bytes:
    return to + frm + bytes([kind]) + payload


def packed_nodes(adverts: list[bytes]) -> bytes:
    return b"".join(bytes([len(advert)]) + advert for advert in adverts)


def _unpacked_nodes(body: bytes) -> list[bytes]:
    found, at = [], 0
    while at < len(body):
        end = at + 1 + body[at]
        if end > len(body):
            raise ValueError("a node list cut short")
        found.append(body[at + 1 : end])
        at = end
    return found


def packed_heard(nodes: list[tuple[int, bytes]], *, afresh: bool = False) -> bytes:
    """Item 34: nodes one site hears, each as minutes since it was heard and its advert. afresh:
    forget those told before."""
    entries = (struct.pack(">HB", age, len(advert)) + advert for age, advert in nodes)
    return bytes([afresh]) + b"".join(entries)


def _unpacked_heard(body: bytes) -> tuple[bool, list[tuple[int, bytes]]]:
    found, at = [], 1
    while at < len(body):
        if at + 3 > len(body):
            raise ValueError("a node list cut short")
        age, size = struct.unpack_from(">HB", body, at)
        if at + 3 + size > len(body):
            raise ValueError("a node list cut short")
        found.append((age, body[at + 3 : at + 3 + size]))
        at += 3 + size
    if not body:
        raise ValueError("an empty node list")
    return bool(body[0]), found


def _hop(raw: bytes) -> tuple[bool, bytes] | None:
    """Whether a packet is a flood, and the start of the key of the repeater that sent it last, or
    for a direct one of the next to have it; None if it names none."""
    from openhop_core.protocol.packet import Packet

    packet = Packet()
    try:
        packet.read_from(raw)
        hops = packet.get_path_hashes()
    except Exception:
        return None
    if not hops:
        return None
    flood = bool(packet.is_route_flood())
    return flood, hops[-1 if flood else 0]


def _said(at: float) -> str:
    return time.strftime("%d %b %H:%M UTC", time.gmtime(at))


def _less_moved(nodes: dict[bytes, Listed], other: dict[bytes, Listed]) -> dict[bytes, Listed]:
    """Those of one cell whose newer advert was not heard in the other."""
    return {k: n for k, n in nodes.items() if k not in other or other[k].stamp <= n.stamp}


def _shown(nodes: dict[bytes, Listed], first: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The latest heard first, after those whose keys are in first."""
    first = first or {}
    latest = sorted(
        nodes.items(), key=lambda item: (item[0].hex() not in first, -item[1].at, item[1].name)
    )[: max(MAX_SHOWN, len(first))]
    return {
        "count": len(nodes),
        "nodes": [
            {"name": n.name, "kind": n.kind, "key": k.hex()[:8], "id": k.hex()} for k, n in latest
        ],
    }


def _check_announced(saved: dict[str, Any]) -> None:
    """AC9: what the file says of nodes picked and announced, or ValueError or TypeError."""
    picked, announced = saved.get("picked", {}), saved.get("announced", {})
    if not isinstance(picked, dict) or not isinstance(announced, dict):
        raise ValueError
    if any(len(bytes.fromhex(key)) != KEY_BYTES for key in (*picked, *announced)):
        raise ValueError
    if not all(isinstance(name, str) for name in picked.values()):
        raise ValueError
    for at, stamp in announced.values():
        float(at), int(stamp)


def _passed_on(advert: bytes, by: bytes) -> bytes:
    """A flooded advert as it leaves the repeater with this key."""
    from openhop_core.protocol.packet_utils import PathUtils

    packet = packet_of(ADVERT, advert)
    packet.header = ADVERT << 2 | FLOOD
    packet.path, packet.path_len = bytearray(by[:1]), PathUtils.encode_path_len(1, 1)
    return bytes(packet.write_to())


class _Allowance:
    """So many a second, with a burst."""

    def __init__(self, rate: float, burst: int) -> None:
        self._rate, self._burst = rate, float(burst)
        self._left, self._at = float(burst), time.monotonic()

    def take(self) -> bool:
        now = time.monotonic()
        self._left = min(self._burst, self._left + (now - self._at) * self._rate)
        self._at = now
        if self._left < 1:
            return False
        self._left -= 1
        return True


class _Lag:
    """How much longer than usual a frame took, though the two sites' clocks share nothing.

    Only the last few minutes are compared, as the clocks also drift apart."""

    def __init__(self) -> None:
        self._offsets: deque[float] = deque(maxlen=30)

    def note(self, now: float, stamp: float) -> None:
        self._offsets.append(now - stamp)

    def of(self, now: float, stamp: float) -> float:
        return now - stamp - min(self._offsets) if self._offsets else 0.0


@dataclass(eq=False)
class _Peer:
    """The other site, proven and connected."""

    writer: asyncio.StreamWriter
    software: str
    heard_at: float  # Anything at all from it.
    lag: _Lag = field(default_factory=_Lag)
    packets: _Allowance = field(default_factory=lambda: _Allowance(RATE, BURST))
    frames: _Allowance = field(default_factory=lambda: _Allowance(FRAME_RATE, FRAME_BURST))
    lists: _Allowance = field(default_factory=lambda: _Allowance(LIST_RATE, LIST_BURST))
    carried: _Allowance = field(default_factory=lambda: _Allowance(CARRY_RATE, CARRY_BURST))
    router: bytes = b""  # Item 34: its repeater's key, while it carries.
    told_router: bytes = b""
    told: list[bytes] | None = None  # Our nodes, as last sent.
    told_heard: dict[bytes, int] = field(default_factory=dict)  # Item 34: each advert's stamp.
    told_unshared: bool = False

    def write(self, data: bytes) -> bool:
        transport = self.writer.transport
        if transport.is_closing() or transport.get_write_buffer_size() > MAX_UNSENT:
            return False
        self.writer.write(data)
        return True


class Router(Protocol):
    """This site's repeater."""

    router_key: bytes

    def hear_by_link(self, packet: bytes) -> None: ...


@dataclass(frozen=True)
class _Node:
    name: str
    advert: bytes


class SiteLink:
    """This site's end; it outlives restarts of the radio. A failure in it stays in it (AC9)."""

    speaks = SPEAKS

    def __init__(self, folder: Path, *, software: str) -> None:
        self._file = folder / "site-link.json"
        self._cert, self._key = folder / "site-link-cert.pem", folder / "site-link-key.pem"
        self._software = software
        self._clock, self._wall = time.monotonic, time.time
        self._nodes: Callable[[], Mapping[bytes, Any]] = dict
        self._airtime_s: Callable[[int], float] = lambda _size: 0.0
        self._changed = asyncio.Event()
        self._peer: _Peer | None = None
        self._unproven: dict[asyncio.StreamWriter, str] = {}
        self._far: dict[bytes, _Node] = {}
        # Item 34: the nodes each site's radio hears. Ours only while the owner shares them.
        self._heard_here, self._heard_there = Heard(), Heard()
        self._crossing = Crossing()
        self._tally = Tally()  # AC12.
        # AC9: adverts given to our repeater and not yet seen on the air: when, and which.
        self._offered: dict[bytes, tuple[float, bytes]] = {}
        self._announce_at = -ANNOUNCE_GAP_S
        self._router: Callable[[], Router | None] = lambda: None
        self._radio_there: Callable[[], bool] = lambda: True
        self._carried = OwnPackets()  # Either way, so none crosses twice or comes back.
        self._came = OwnPackets()  # AC10: those from the other site.
        self._by_radio = HeardPackets()  # AC7: what our radio has heard itself.
        self._since: float | None = None
        self._note = ""
        self._refused_at = -REFUSED_EVERY_S
        self._events: deque[tuple[float, str, float]] = deque()
        self._tasks: set[asyncio.Task[None]] = set()
        self._damaged = False
        self._saved: dict[str, Any] | None = None
        if self._file.exists():
            self._saved = self._read()
        self._kept = self._saved  # As on the disk, while a later change is being written.
        self._writing: Future[None] | None = None

    def _read(self) -> dict[str, Any] | None:
        try:
            saved = json.loads(self._file.read_text("utf-8"))
            for name in ("secret", "code", "fingerprint"):
                if name in saved and len(bytes.fromhex(saved[name])) != SECRET_BYTES:
                    raise ValueError
            if saved["way"] not in ("listen", "connect") or not saved["secret"]:
                raise ValueError
            int(saved["port"]), str(saved["address"])
            if saved["way"] == "connect":
                bytes.fromhex(saved["fingerprint"])
            _check_announced(saved)
            return dict(saved)
        except (OSError, ValueError, KeyError, TypeError):
            self._damaged = True  # Left as it is, to be looked at by hand.
            self._note = f"the link's file {self._file.name} cannot be read; the link is off"
            log.error("site link file %s cannot be read; the link is off", self._file)
            return None

    def _save(self, saved: dict[str, Any] | None) -> None:
        """In force at once and written behind it; kept() waits for that."""

        def write() -> None:
            if saved is None:
                self._file.unlink(missing_ok=True)
            else:
                write_atomic(self._file, text)
            self._kept = saved

        text = json.dumps(saved) + "\n"
        self._saved, self._writing = saved, (writing := in_background(write))
        writing.add_done_callback(log_failure("site link"))

    async def _written(self) -> None:
        if self._writing is not None:
            await asyncio.shield(asyncio.wrap_future(self._writing))

    async def kept(self) -> None:
        """After an owner's change: OSError if the disk refused it, and then it is undone."""
        try:
            await self._written()
        except OSError:
            self._saved = self._kept
            self._restart("the disk refused the last change")
            raise

    def attach(
        self,
        nodes: Callable[[], Mapping[bytes, Any]],
        airtime_s: Callable[[int], float],
        router: Callable[[], Router | None] = lambda: None,
        radio_there: Callable[[], bool] = lambda: True,
    ) -> None:
        """nodes: the companions and apps on the air now, by key. router: the repeater."""
        self._radio_there = radio_there
        self._nodes, self._airtime_s, self._router = nodes, airtime_s, router

    # Setting up (AC1).

    def _may_set_up(self) -> None:
        if self._damaged:
            raise LinkError(f"{self._file.name} cannot be read; remove it by hand first")
        if self._saved is not None and "code" not in self._saved:
            raise LinkError("this site is linked already; end that link first")

    async def offer(self, address: str, port: int) -> str:
        """Listen, and make the code that lets one other site connect."""
        self._may_set_up()
        code, secret = secrets.token_bytes(SECRET_BYTES), secrets.token_bytes(SECRET_BYTES)
        make_code(address, port, code, code)  # Refuses a wrong address before anything is made.
        try:
            shown = await asyncio.to_thread(
                tls.ensure_certificate, self._cert, self._key, subject="banshee-v", names=None
            )
        except tls.CertificateError as err:
            raise LinkError(str(err)) from None
        self._save(
            {
                "way": "listen",
                "address": address,
                "port": port,
                "secret": secret.hex(),
                "code": code.hex(),
                "made": self._wall(),
            }
        )
        self._restart("")
        await self.kept()
        log.info("site link: a code was made; listening on port %d", port)
        return make_code(address, port, bytes.fromhex(shown.replace(":", "")), code)

    def join(self, code: str) -> None:
        address, port, fingerprint, secret = read_code(code)
        self._may_set_up()
        self._save(
            {
                "way": "connect",
                "address": address,
                "port": port,
                "secret": secret.hex(),
                "fingerprint": fingerprint.hex(),
            }
        )
        self._restart("connecting")
        log.info("site link: connecting to the site that made the code")

    def end(self, note: str = "") -> None:
        """Either owner, at any time; the other site is told if it is there."""
        if self._damaged:
            raise LinkError(f"{self._file.name} cannot be read; remove it by hand first")
        if self._peer is not None and not note:
            self._peer.write(frame(END))
        self._save(None)
        self._restart(note)
        log.info("site link ended%s", f": {note}" if note else "")

    def _restart(self, note: str) -> None:
        self._drop_peer()
        self._far, self._since, self._note = {}, None, note
        self._heard_here.clear()
        self._heard_there.clear()
        self._tally.clear()
        self._offered.clear()
        self._changed.set()

    def _drop_peer(self) -> None:
        peer, self._peer = self._peer, None
        if peer is not None:
            peer.writer.close()
            self._since = self._wall()

    # Running.

    async def run(self) -> None:
        """Serve or connect as saved, until cancelled; start again at each change."""
        try:
            while True:
                self._changed.clear()
                saved = self._saved
                work = asyncio.create_task(self._work(saved))
                changed = asyncio.create_task(self._changed.wait())
                try:
                    await asyncio.wait({work, changed}, return_when=asyncio.FIRST_COMPLETED)
                    if not changed.done():  # It failed: say so, and try again shortly.
                        with contextlib.suppress(TimeoutError):
                            async with asyncio.timeout(RETRY_S[1] / 2):
                                await asyncio.shield(changed)
                finally:
                    for task in (work, changed):
                        task.cancel()
                    await asyncio.gather(work, changed, return_exceptions=True)
        finally:
            self._drop_peer()
            for task in list(self._tasks):
                task.cancel()

    async def _work(self, saved: dict[str, Any] | None) -> None:
        try:
            if saved is None:
                await asyncio.Event().wait()
            elif saved["way"] == "listen":
                await self._listen(saved)
            else:
                await self._connect(saved)
        except OSError as err:
            reason = err.strerror or type(err).__name__
            self._note = f"port {saved['port'] if saved else ''} cannot be used: {reason}"
            log.warning("site link: %s", self._note)
        except Exception:
            self._note = "it stopped with an error; see the log"
            log.exception("site link stopped; it is tried again shortly")

    async def _listen(self, saved: dict[str, Any]) -> None:
        try:
            await asyncio.to_thread(
                tls.ensure_certificate, self._cert, self._key, subject="banshee-v", names=None
            )
            context = tls.server_context(self._cert, self._key)
        except tls.CertificateError as err:
            self._note = str(err)
            log.error("site link: %s", err)
            return
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        serving: set[asyncio.Task[Any]] = set()

        async def incoming(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            task = asyncio.current_task()
            if task is not None:
                serving.add(task)
                task.add_done_callback(serving.discard)
            with contextlib.suppress(asyncio.CancelledError):
                await self._incoming(reader, writer, context)

        # Every address: which of them the other site can reach is the owner's router's business.
        server = await asyncio.start_server(incoming, port=int(saved["port"]))
        self._note = ""
        try:
            while True:
                await asyncio.sleep(TICK_S)
                if self._code_ran_out():
                    self.end("the code was not used within 24 hours; make a new one")
        finally:
            server.close()
            for task in list(serving):
                task.cancel()
            await asyncio.gather(*serving, return_exceptions=True)

    def _code_ran_out(self) -> bool:
        saved = self._saved or {}
        return "code" in saved and self._wall() > float(saved.get("made", 0)) + CODE_S

    async def _incoming(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, context: ssl.SSLContext
    ) -> None:
        """AC2: nothing past the proof is read until the proof is right."""
        address = str((writer.get_extra_info("peername") or ("?",))[0])
        waiting = list(self._unproven.values())
        if len(waiting) >= MAX_UNPROVEN or waiting.count(address) >= MAX_UNPROVEN_EACH:
            writer.close()
            return
        self._unproven[writer] = address
        try:
            async with asyncio.timeout(PROVE_S):
                # Nothing before this may wait, or the first bytes would miss the TLS reader.
                await writer.start_tls(context, ssl_handshake_timeout=PROVE_S)
                proof = await reader.readexactly(SECRET_BYTES)
                by_code = self._proves(proof)
                if by_code is None:
                    self._refuse(address)
                    writer.close()
                    return
                theirs = await self._hello(reader)
                ours = self._our_hello()
                fits = self._fits(theirs)
                if fits and by_code and self._saved is not None:
                    ours["secret"] = self._saved["secret"]
                writer.write(frame(HELLO, json.dumps(ours).encode()))
                await writer.drain()
        except (OSError, EOFError, ValueError, TimeoutError):
            writer.close()
            return
        finally:
            self._unproven.pop(writer, None)
        if not fits:
            writer.close()
            return
        if not by_code:
            self._code_used()  # It holds the new secret, even if it could not say so last time.
        await self._talk(reader, writer, theirs)

    def _proves(self, proof: bytes) -> bool | None:
        """Whether by the code (True) or the secret that replaced it (False); None for neither."""
        saved = self._saved
        if saved is None:
            return None
        if hmac.compare_digest(proof, bytes.fromhex(saved["secret"])):
            return False
        if "code" in saved and not self._code_ran_out():
            return True if hmac.compare_digest(proof, bytes.fromhex(saved["code"])) else None
        return None

    def _refuse(self, address: str) -> None:
        if self._clock() - self._refused_at >= REFUSED_EVERY_S:
            self._refused_at = self._clock()
            log.warning("site link refused %s; more like it are not logged for a while", address)

    def _code_used(self) -> None:
        if self._saved is not None and "code" in self._saved:
            self._save({k: v for k, v in self._saved.items() if k not in ("code", "made")})

    async def _connect(self, saved: dict[str, Any]) -> None:
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        # Not vouched for by anyone: the code's fingerprint is what it is checked against.
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        wait = RETRY_S[0]
        while True:
            started = self._clock()
            writer = None
            try:
                async with asyncio.timeout(PROVE_S * 1.5):
                    reader, writer = await asyncio.open_connection(
                        saved["address"], int(saved["port"]), ssl=context
                    )
                    theirs = await self._prove(reader, writer, saved)
                if theirs is not None:
                    await self._talk(reader, writer, theirs)
            except asyncio.IncompleteReadError:
                self._note = (
                    "the other site refused: the code was used already or ran out, "
                    "or the link was ended there"
                )
            except (OSError, ValueError, TimeoutError):
                self._note = "the other site cannot be reached"
            finally:
                if writer is not None:
                    writer.close()
            if self._clock() - started > RETRY_S[1]:
                wait = RETRY_S[0]
            await asyncio.sleep(wait * random.uniform(0.7, 1.0))  # noqa: S311 - only spreads tries.
            wait = min(RETRY_S[1], wait * 2)

    async def _prove(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, saved: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Check who answered, then say who we are; None if we cannot talk."""
        cert = writer.get_extra_info("ssl_object").getpeercert(binary_form=True) or b""
        if not hmac.compare_digest(
            hashlib.sha256(cert).digest(), bytes.fromhex(saved["fingerprint"])
        ):
            self._note = "what answered there is not the site that made the code"
            return None
        hello = json.dumps(self._our_hello()).encode()
        writer.write(bytes.fromhex(saved["secret"]) + frame(HELLO, hello))
        theirs = await self._hello(reader)
        if not self._fits(theirs):
            return None
        new = theirs.get("secret")
        if new is not None:
            if not isinstance(new, str) or len(bytes.fromhex(new)) != SECRET_BYTES:
                raise ValueError("not a secret")
            saved["secret"] = new
            self._save({**(self._saved or saved), "secret": new})
            await self._written()  # The other site forgets the code once it is told.
        writer.write(frame(KEPT))
        return theirs

    def _our_hello(self) -> dict[str, Any]:
        return {"v": self.speaks[0], "min": self.speaks[1], "software": self._software}

    @staticmethod
    async def _hello(reader: asyncio.StreamReader) -> dict[str, Any]:
        kind, body = await read_frame(reader)
        hello = json.loads(body)
        if (
            kind != HELLO
            or not isinstance(hello, dict)
            or not isinstance(hello.get("v"), int)
            or not isinstance(hello.get("min"), int)
        ):
            raise ValueError("not a greeting")
        software = "".join(ch for ch in str(hello.get("software", "?")) if ch.isprintable())
        return {**hello, "software": software[:32]}

    def _fits(self, theirs: dict[str, Any]) -> bool:
        """AC11: some version both can speak."""
        newest, oldest = self.speaks
        if min(newest, theirs["v"]) >= max(oldest, theirs["min"]):
            return True
        self._note = (
            f"the other site runs banshee-v {theirs['software']}, a version this one "
            f"({self._software}) cannot link with; update the older one"
        )
        return False

    # Talking.

    async def _talk(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, theirs: dict[str, Any]
    ) -> None:
        self._drop_peer()  # The newest wins: the old one may be dead and not know it.
        peer = self._peer = _Peer(writer, theirs["software"], self._clock())
        self._since, self._note = self._wall(), ""
        log.info("site link up; the other site runs banshee-v %s", peer.software)
        ticking = asyncio.create_task(self._tick(peer))
        try:
            while self._peer is peer:
                # Not wait_for: Python 3.11's can miss being cancelled as a frame arrives.
                async with asyncio.timeout(DEAD_S):
                    kind, body = await read_frame(reader)
                if not peer.frames.take():
                    raise ValueError("far too much")
                if self._peer is peer:
                    peer.heard_at = self._clock()
                    self._take(kind, body)
        except (OSError, EOFError, TimeoutError):
            pass
        except ValueError as err:
            log.warning("site link closed: the other site sent %s", err)
        finally:
            ticking.cancel()
            if self._peer is peer:
                self._drop_peer()
                self._note = "the connection was lost"
                log.info("site link down")
            writer.close()

    async def _tick(self, peer: _Peer) -> None:
        while True:
            try:
                mine = list(self._nodes().values())[:MAX_NODES]
                adverts = [found for node in mine if (found := await node.advert_for_link())]
                if adverts != peer.told and peer.write(frame(NODES, packed_nodes(adverts))):
                    peer.told = adverts
                self._introduce()
            except Exception:
                log.exception("site link: this site's nodes could not be told")
            self._tell_heard(peer)
            self._tell_router(peer)
            try:
                self._announce_next()
            except Exception:
                log.exception("site link: a node could not be announced")
            peer.write(frame(PING, STAMP.pack(self._clock())))
            await asyncio.sleep(TICK_S)

    def _take(self, kind: int, body: bytes) -> None:
        """One frame from the other site. A type not known is a newer version's: left alone."""
        if kind == PACKET:
            self._packet_heard(body)
        elif kind in (NODES, HEARD):
            # Not left unread: a list is told once, so one missed would stay missing.
            if self._peer is not None and not self._peer.lists.take():
                raise ValueError("far too many lists")
            if kind == NODES:
                self._nodes_heard(body)
            else:
                self._heard_there_told(body)
        elif kind == PING:
            if self._peer is not None and len(body) == STAMP.size:
                self._peer.lag.note(self._clock(), STAMP.unpack(body)[0])
        elif kind == CARRY:
            self._carry_told(body)
        elif kind == ROUTER:
            if self._peer is not None:
                if len(body) not in (0, KEY_BYTES):
                    raise ValueError("a repeater's key cut short")
                self._peer.router = body
        elif kind == KEPT:
            self._code_used()
        elif kind == END:
            self.end("the other site ended the link")

    def _nodes_heard(self, body: bytes) -> None:
        """AC7: the nodes the other site hosts, each by its own signature."""
        far: dict[bytes, _Node] = {}
        ours = self._nodes()
        for payload in _unpacked_nodes(body)[:MAX_NODES]:
            before = next((k for k, n in self._far.items() if n.advert == payload), None)
            if before is not None:
                far[before] = self._far[before]
                continue
            found = read_advert(bytes(packet_of(ADVERT, payload).write_to()))
            if found is None or found.kind != 1 or not found.name or found.key in ours:
                continue
            far[found.key] = _Node(found.name, payload)
        self._far = far
        self._introduce()

    def _introduce(self) -> None:
        """Give our companions and apps the other site's adverts, as if they had heard them."""
        for node in self._nodes().values():
            for key, far in self._far.items():
                if node.link_adverts.get(key) != far.advert:
                    node.link_adverts[key] = far.advert
                    self._deliver(node, ADVERT, far.advert, key, lambda _ack: None)

    def _packet_heard(self, body: bytes) -> None:
        """AC6, AC8: only a message or confirmation between two hosted nodes, and not too many."""
        to, frm = body[:KEY_BYTES], body[KEY_BYTES : 2 * KEY_BYTES]
        kind, payload = body[2 * KEY_BYTES : 2 * KEY_BYTES + 1], body[2 * KEY_BYTES + 1 :]
        node = self._nodes().get(to)
        if node is None or frm not in self._far or not kind:
            return
        if kind[0] == TXT:
            if not 4 <= len(payload) <= MAX_PAYLOAD or payload[:2] != to[:1] + frm[:1]:
                return
        elif kind[0] != ACK or not 4 <= len(payload) <= 6:
            return
        if self._peer is not None and not self._peer.packets.take():
            return

        def confirm(ack: bytes) -> None:
            if self.send(frm, to, ACK, ack):
                self._count("received", 0.0)

        self._deliver(node, kind[0], payload, frm, confirm)

    def _deliver(
        self, node: Any, kind: int, payload: bytes, frm: bytes, confirm: Callable[[bytes], None]
    ) -> None:
        async def deliver() -> None:
            try:
                await node.heard_by_link(kind, payload, frm, confirm)
            except Exception:
                log.exception("site link: a packet could not be delivered")

        task = asyncio.create_task(deliver())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # Item 34: each site's cell.

    def share(self, on: bool) -> None:
        """AC1: whether this site takes part: the other is told which nodes this one hears, and
        their repeaters pass each other what could be for them; off until asked for."""
        if self._saved is None:
            raise LinkError("there is no link")
        self._save({**self._saved, "share": on})
        if not on:
            self._heard_here.clear()
            self._by_radio.clear()

    def _shares(self) -> bool:
        return bool((self._saved or {}).get("share"))

    def heard(self, packet: bytes, _rssi: int | None = None, _snr: float | None = None) -> None:
        """Every packet our radio hears or sends: our own nodes are in our cell too."""
        if not self._shares() or not packet:
            return
        self._by_radio.note(packet)
        if packet[0] >> 2 & 0x0F != ADVERT:
            return
        with contextlib.suppress(Exception):  # Not a whole packet.
            payload = read(packet)[1]
            if not self._sent_for_them(payload):
                self._heard_here.note(payload)

    def _tell_heard(self, peer: _Peer) -> None:
        """Those new, or heard again, since the last tick; each drops off there as it does here."""
        if not self._shares():
            # Told on each new connection too: the owner may have stopped while the link was down.
            if not peer.told_unshared and peer.write(frame(HEARD, packed_heard([], afresh=True))):
                peer.told_unshared, peer.told_heard = True, {}
            return
        peer.told_unshared = False
        nodes = self._heard_here.nodes()
        due = [(k, n) for k, n in nodes.items() if peer.told_heard.get(k) != n.stamp]
        due = due[:TELL_AT_ONCE]
        if due and peer.write(frame(HEARD, packed_heard([self._aged(n) for _, n in due]))):
            peer.told_heard.update((key, node.stamp) for key, node in due)

    def _aged(self, node: Listed) -> tuple[int, bytes]:
        return self._heard_here.minutes_since(node), node.payload

    def _heard_there_told(self, body: bytes) -> None:
        afresh, nodes = _unpacked_heard(body)
        if afresh:
            self._heard_there.clear()
        for age, advert in nodes[:MAX_NODES]:
            self._heard_there.note(advert, age * 60.0)

    def _there_now(self) -> dict[bytes, Listed]:
        """AC8: the nodes in the other site's cell, less those whose newer advert was heard here."""
        return _less_moved(self._heard_there.nodes(), self._heard_here.nodes())

    # AC9. Each site has the other's signed adverts already (AC2), so nothing more has to cross.

    def _picked(self) -> dict[str, str]:
        """The nodes of the other area this owner has announced here: key and name."""
        return dict((self._saved or {}).get("picked", {}))

    def _announced(self) -> dict[str, list[Any]]:
        """When each node's advert was last sent here, and which one, by the time it bears."""
        return dict((self._saved or {}).get("announced", {}))

    def announce(self, key: str, on: bool) -> None:
        if self._saved is None:
            raise LinkError("there is no link")
        picked = self._picked()
        if not on:
            picked.pop(key, None)
        elif key not in picked:
            node = {k.hex(): n for k, n in self._there_now().items()}.get(key)
            if node is None:
                raise LinkError("that node is not listed in the other area now")
            if len(picked) >= MAX_PICKED:
                raise LinkError(f"at most {MAX_PICKED} nodes can be announced; stop one first")
            picked[key] = node.name
        self._save({**self._saved, "picked": picked})

    def _announce_next(self) -> None:
        """Give our repeater one picked node's advert, as the other site's would by radio, if it is
        one not heard here and none of that node's was sent in the last day."""
        peer, router, now = self._carrier(), self._our_router(), self._clock()
        if peer is None or router is None or now < self._announce_at:
            return
        there, here, announced = self._there_now(), self._heard_here.nodes(), self._announced()
        for name in self._picked():
            key = bytes.fromhex(name)
            node = there.get(key)
            if node is None or (key in here and here[key].stamp >= node.stamp):
                continue
            at, stamp = announced.get(name, (-DAY_S, -1))
            if stamp >= node.stamp or abs(self._wall() - at) < DAY_S:
                continue
            if key in self._offered and now - self._offered[key][0] < ANNOUNCE_AGAIN_S:
                continue
            self._announce_at = now + ANNOUNCE_GAP_S
            self._offered[key] = (now, node.payload)
            packet = _passed_on(node.payload, peer.router)
            self._came.note(packet)
            self._carried.note(packet)
            router.hear_by_link(packet)
            return

    def _sent_for_them(self, payload: bytes) -> bool:
        """Whether this advert, on the air here, is one we sent for the other site: its node is
        still there. The first time, it is noted as sent."""
        key = payload[:KEY_BYTES]
        stamp = int.from_bytes(payload[STAMPED], "little")
        if self._offered.get(key, (0.0, b""))[1] == payload:
            del self._offered[key]
            sent = {**self._announced(), key.hex(): [self._wall(), stamp]}
            for old in sorted(sent, key=lambda k: sent[k][0])[:-MAX_NODES]:
                del sent[old]
            self._save({**(self._saved or {}), "announced": sent})
            return True
        return bool(self._announced().get(key.hex(), (0.0, -1))[1] == stamp)

    def could_cross(self, packet: bytes) -> bool:
        """AC3: whether a packet heard here could be for a node in the other site's cell."""
        if self._peer is None:
            return False
        try:
            kind, payload = read(packet)
        except Exception:
            return False
        # A direct packet follows a route that worked, so only a flood is kept from one that moved.
        hop = _hop(packet)
        direct = hop is not None and not hop[0]
        listed = self._heard_there.nodes() if direct else self._there_now()
        there: dict[int, set[int]] = {}
        for key, node in listed.items():
            there.setdefault(key[0], set()).add(node.kind)
        for key in self._far:
            there.setdefault(key[0], set()).add(CHAT_NODE)
        return self._crossing.could_be_for(there, kind, payload)

    # AC4. The two sites' repeaters act as neighbours: each has added itself to a flood's route, or
    # taken itself off a direct packet's, before the packet is handed over here.

    def _our_router(self) -> Router | None:
        return self._router() if self._shares() and self._radio_there() else None

    def _tell_router(self, peer: _Peer) -> None:
        router = self._our_router()
        ours = b"" if router is None else router.router_key
        if ours != peer.told_router and peer.write(frame(ROUTER, ours)):
            peer.told_router = ours

    def _carrier(self) -> _Peer | None:
        """The other site, while its repeater takes packets and the line to it is not quiet."""
        peer = self._peer
        if peer is None or not peer.router or self._clock() - peer.heard_at > QUIET_S:
            return None
        return peer

    def carry(self, router_key: bytes, packet: bytes) -> bool:
        """A packet our repeater is about to send, given to the other site's too if it could be for
        a node there. True: only that one needs it, so it is not sent here."""
        peer, router = self._carrier(), self._our_router()
        if peer is None or router is None or router.router_key != router_key:
            return False
        hop = _hop(packet)
        if hop is None:
            return False
        flood, last_or_next = hop
        by = router_key if flood else peer.router
        if self._carried.is_ours(packet):
            return False
        crosses = self.could_cross(packet)
        # The message it confirms may have come here by radio, so none is awaited over the link.
        named = not flood and not crosses and self._confirms(packet)
        if not by.startswith(last_or_next) or not (crosses or named):
            self._tally.note("kept")
            return False
        if not peer.write(frame(CARRY, STAMP.pack(self._clock()) + packet)):
            self._tally.note("line")
            return False
        self._tally.note("over")
        self._carried.note(packet)
        return crosses and not flood and not self._repeater_here(last_or_next, peer.router)

    def _confirms(self, packet: bytes) -> bool:
        """Whether this is a confirmation, and any node is listed there that could await it."""
        kind, payload = read(packet)
        listed = self._heard_there.nodes() or self._far
        return bool(listed) and kind not in ADDRESSED and may_cross(kind, payload)

    def _repeater_here(self, prefix: bytes, other: bytes) -> bool:
        """A repeater our radio hears that the same bytes name."""
        return any(
            node.kind == REPEATER and key.startswith(prefix) and key != other
            for key, node in self._heard_here.nodes().items()
        )

    def _carry_told(self, body: bytes) -> None:
        """AC11: one held up while the line was down is dropped, not sent in a burst with others."""
        if self._peer is None:
            return
        self._tally.note("came")
        if len(body) < STAMP.size:
            self._tally.note("not_allowed")
        elif self._peer.lag.of(self._clock(), STAMP.unpack_from(body)[0]) > LATE_S:
            self._tally.note("late")
        elif (refused := self._carried_here(body[STAMP.size :])) is not None:
            self._tally.note(refused)

    def _carried_here(self, packet: bytes) -> str | None:
        """One from the other site's repeater, for ours to send; if it is not to, why (AC12)."""
        peer, router = self._peer, self._our_router()
        hop = _hop(packet)
        if peer is None or not peer.router or router is None or hop is None:
            return "not_allowed"
        flood, last_or_next = hop
        kind, payload = read(packet)
        by = peer.router if flood else router.router_key
        if not by.startswith(last_or_next) or not may_cross(kind, payload):
            return "not_allowed"
        if self._carried.is_ours(packet):
            return "heard"
        if self._by_radio.before(packet):
            self._carried.note(packet)  # It has crossed, so ours does not cross as well.
            return "heard"
        if not peer.carried.take():
            return "too_many"
        self._carried.note(packet)
        self._came.note(packet)
        self._crossing.came_over(kind, payload)
        router.hear_by_link(packet)
        return None

    def not_sent(self, why: str) -> None:
        """AC12: one that came from the other site, but our repeater did not get on the air."""
        self._tally.note(why)

    def visiting(self, packet: bytes) -> bool:
        """AC10: whether a packet our repeater is about to send came from the other site."""
        return self._came.is_ours(packet)

    def _carries(self) -> str:
        """For the console: off, or on and what it waits for."""
        if not self._shares():
            return "off"
        if not self._radio_there():
            return "no_radio"
        if self._our_router() is None:
            return "no_repeater"
        return "waiting" if self._carrier() is None else "on"

    def _areas(self) -> dict[str, Any]:
        """AC12: who is in each area, and the day's packets between them."""
        here, day = self._heard_here.nodes(), self._tally.day()
        there, picked, announced = self._there_now(), self._picked(), self._announced()
        shown = _shown(there, picked)
        for node in shown["nodes"]:
            node["picked"] = node["id"] in picked
        listed = {node["id"] for node in shown["nodes"]}
        shown["nodes"] += [  # Not heard there lately, but still to be stopped if so wished.
            {"name": name, "kind": 0, "key": key[:8], "id": key, "picked": True}
            for key, name in picked.items()
            if key not in listed
        ]
        for node in shown["nodes"]:
            at = announced[node["id"]][0] if node["id"] in announced else None
            node["announced"] = None if at is None else _said(at)
        return {
            "here": _shown(_less_moved(here, self._heard_there.nodes())),
            "there": shown,
            **{way: day.pop(way, 0) for way in ("over", "came", "kept")},
            "refused": day,
        }

    # For the companions and apps (link_sends.Link).

    def hosts(self, key: bytes) -> bool:
        return self._peer is not None and key in self._far

    def send(self, to: bytes, frm: bytes, kind: int, payload: bytes) -> bool:
        peer = self._peer
        return peer is not None and peer.write(frame(PACKET, packed_packet(to, frm, kind, payload)))

    def crossed(self, size: int) -> None:
        """AC10: a message of ours was confirmed over the link; its airtime was saved."""
        self._count("sent", self._airtime_s(size))

    def _count(self, way: str, airtime_s: float) -> None:
        self._events.append((self._clock(), way, airtime_s))
        self._recent()

    def _recent(self) -> list[tuple[float, str, float]]:
        while self._events and self._events[0][0] <= self._clock() - DAY_S:
            self._events.popleft()
        return list(self._events)

    # For the console (AC10).

    def snapshot(self) -> dict[str, Any]:
        saved, peer = self._saved, self._peer
        if saved is None:
            state = "off"
        elif peer is not None:
            state = "up"
        else:
            state = "waiting" if "code" in saved else "down"
        since, recent = self._since, self._recent()
        ways = [way for _, way, _ in recent]
        return {
            "state": state,
            "since": None if since is None else _said(since),
            "note": "" if peer is not None else self._note,
            "software": peer.software if peer is not None else None,
            "nodes": [
                {"name": node.name, "key": key.hex()[:8]}
                for key, node in sorted(self._far.items(), key=lambda item: item[1].name)
            ],
            "shares": self._shares(),
            "carries": self._carries(),
            "heard_there": len(self._there_now()),
            "areas": self._areas(),
            "sent": ways.count("sent"),
            "received": ways.count("received"),
            "airtime_s": round(sum(airtime for *_, airtime in recent), 2),
        }
