"""Item 27: the door an app uses: HTTP and a WebSocket, on this host only (APP-INTERFACE.md)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING, Any

from aiohttp import WSMsgType, web

from banshee_v import isolation
from banshee_v.advert import refusal
from banshee_v.app_role import AppRefusedError, Stream
from banshee_v.classes import BULK, CHAT, NAMES, Class
from banshee_v.compact import CompactError
from banshee_v.envelope import COMPACT, FILE, KINDS, NOTE, EnvelopeError
from banshee_v.file_codec import FileError
from banshee_v.notes import NoteError
from banshee_v.settings import LOOPBACK
from banshee_v.switch import TxResult

if TYPE_CHECKING:
    from banshee_v.app_role import AppRole

log = logging.getLogger(__name__)

VERSIONS = [1]
RATE, BURST = 20.0, 60  # Requests a second, and at once, before an app is told to wait (AC7).
MAX_SENDING = 4  # Sends in hand at once for one app.
MAX_BODY_BYTES = 128 * 1024
MAX_ASK_BYTES = 8 * 1024
BUSY_WAIT_S = 5.0  # When to try again after a refusal that has no wait of its own.
LOG_GAP_S = 10.0
CLASSES: dict[str, Class] = {"chat": CHAT, "bulk": BULK}
ROLE_FIELDS = (
    "name",
    "kind",
    "node_name",
    "state",
    "stale",
    "packets_in",
    "packets_out",
    "airtime_s",
    "airtime_share_s",
)

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]
APP: web.AppKey[AppRole] = web.AppKey("app")  # type: ignore[type-abstract,unused-ignore]


def from_this_host(address: str | None) -> bool:
    try:
        ip = ipaddress.ip_address((address or "").split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def hashtag_key(name: str) -> str:
    """A MeshCore hashtag channel's key, which is made from its name."""
    return hashlib.sha256(name.encode()).digest()[:16].hex()


def _error(status: int, message: str, **more: Any) -> web.Response:
    return web.json_response({"error": message, **more}, status=status)


class _Rate:
    """A steady rate with room for a burst."""

    def __init__(self) -> None:
        self._left, self._at = float(BURST), time.monotonic()

    def allow(self) -> bool:
        now = time.monotonic()
        self._left = min(float(BURST), self._left + (now - self._at) * RATE)
        self._at = now
        if self._left < 1:
            return False
        self._left -= 1
        return True


class _RefusalLog:
    """AC1: refusals are logged, but a flood of them cannot fill the log."""

    def __init__(self) -> None:
        self._at, self._more = -LOG_GAP_S, 0

    def note(self, app: str, why: str) -> None:
        now = time.monotonic()
        if now - self._at < LOG_GAP_S:
            self._more += 1
            return
        more = f" ({self._more} more since the last)" if self._more else ""
        log.warning("app %s: refused a connection: %s%s", app, why, more)
        self._at, self._more = now, 0


def _guard(role: AppRole, rate: _Rate) -> Any:
    refusals = _RefusalLog()

    @web.middleware
    async def guard(request: web.Request, handler: Handler) -> web.StreamResponse:
        peer = request.transport.get_extra_info("peername") if request.transport else None
        ours = request.transport.get_extra_info("sockname") if request.transport else None
        if not from_this_host(peer[0] if peer else None):
            refusals.note(role.name, "not from this computer")
            return _error(403, "this computer only")
        if isolation.from_guest(peer, ours):
            refusals.note(role.name, "a room server or repeater")
            return _error(403, "not for room servers or repeaters")
        sent = request.headers.get("Authorization", "")
        if not hmac.compare_digest(
            sent.encode("utf-8", "replace"), f"Bearer {role.token}".encode()
        ):
            refusals.note(role.name, "wrong or missing token")
            return _error(401, "wrong or missing token")
        role.active()
        if not rate.allow():
            return _refused("too_many_requests", "too many requests", 1.0)
        asked = re.match(r"/v(\d+)(/|$)", request.path)
        if asked and int(asked[1]) not in VERSIONS:
            return _error(410, f"version {asked[1][:9]} is not served", versions=VERSIONS)
        try:
            return await handler(request)
        except AppRefusedError as err:
            return _error(err.status, str(err))
        except web.HTTPException as err:
            return _error(err.status, err.reason, versions=VERSIONS)

    return guard


async def _body(request: web.Request) -> dict[str, Any]:
    try:
        body = json.loads(await request.read())
    except (ValueError, RecursionError):
        raise AppRefusedError(400, "the body must be JSON") from None
    if body is None:
        raise AppRefusedError(400, "the body must be a JSON object")
    if not isinstance(body, dict):
        raise AppRefusedError(400, "the body must be a JSON object")
    return body


def _text(body: dict[str, Any], key: str, *, needed: bool = False) -> str | None:
    value = body.get(key)
    if value is None and not needed:
        return None
    if not isinstance(value, str) or not value or "\0" in value:
        raise AppRefusedError(400, f"{key} must be text")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise AppRefusedError(400, f"{key} must be text") from None
    return value


def _base64(body: dict[str, Any]) -> bytes:
    try:
        return base64.b64decode(_text(body, "data", needed=True) or "", validate=True)
    except (binascii.Error, ValueError):
        raise AppRefusedError(400, "data must be base64") from None


def _class(body: dict[str, Any], default: Class) -> Class:
    name = body.get("class", NAMES[default])
    if not isinstance(name, str) or name not in CLASSES:
        raise AppRefusedError(400, "class must be chat or bulk")
    return CLASSES[name]


def _refused(reason: str, why: str, wait_s: float | None, **more: Any) -> web.Response:
    status = 413 if reason == "never_fits" else 429
    if reason in ("failed", "stopped", "not_attached", "invalid"):
        status = 503
    elif wait_s is None and status == 429:
        wait_s = BUSY_WAIT_S
    answer = {"result": "refused", "reason": reason, "error": why, "wait_s": wait_s, **more}
    return web.json_response(answer, status=status)


def _answer(result: TxResult, **more: Any) -> web.Response:
    """AC4: sent (or held for a quiet channel), or refused with the reason and the wait."""
    if result.accepted:
        return web.json_response({"result": result.reason, **more})
    return _refused(result.reason, refusal(result), result.wait_s, **more)


async def status(request: web.Request) -> web.Response:
    """AC6: airtime use and the roles' health; no addresses, locations or keys but the app's."""
    role = request.app[APP]
    figures = role.host.figures()
    roles = figures.get("roles", [])
    return web.json_response(
        {
            "api": VERSIONS[-1],
            "app": {"name": role.name, "key": role.public_key().hex()},
            "airtime": {
                "used_s": figures.get("airtime_used_s"),
                "limit_s": figures.get("airtime_limit_s"),
                "window_s": figures.get("airtime_window_s"),
                "by_class": figures.get("airtime_by_class"),
            },
            "roles": [{k: r[k] for k in ROLE_FIELDS if k in r} for r in roles],
        }
    )


async def mesh_map(request: web.Request) -> web.Response:
    report = request.app[APP].host.mesh_map
    if report is None:
        raise AppRefusedError(404, "banshee-v keeps no map here (service.route_map)")
    return web.json_response(report())


async def contacts(request: web.Request) -> web.Response:
    return web.json_response({"contacts": request.app[APP].contacts()})


async def channels(request: web.Request) -> web.Response:
    return web.json_response({"channels": request.app[APP].channels()})


async def join(request: web.Request) -> web.Response:
    body = await _body(request)
    name = str(_text(body, "name", needed=True))
    if len(name.encode()) > 32 or not name.isprintable():
        raise AppRefusedError(400, "name must be at most 32 bytes, printable")
    key = _text(body, "key", needed=not name.startswith("#")) or hashtag_key(name)
    if not re.fullmatch(r"[0-9a-fA-F]{32}", key):
        raise AppRefusedError(400, "key must be 32 hex characters")
    request.app[APP].join(name, bytes.fromhex(key))
    return web.json_response({"channels": request.app[APP].channels()})


async def leave(request: web.Request) -> web.Response:
    request.app[APP].leave(request.match_info["name"])
    return web.json_response({"channels": request.app[APP].channels()})


class _Sends:
    """At most MAX_SENDING of an app's sends in hand; more are refused at once (AC7)."""

    def __init__(self) -> None:
        self.busy = 0

    def limited(self, handler: Handler) -> Handler:
        async def limited(request: web.Request) -> web.StreamResponse:
            if self.busy >= MAX_SENDING:
                return _answer(TxResult("queue_full"))
            self.busy += 1
            try:
                return await handler(request)
            finally:
                self.busy -= 1

        return limited


async def send_message(request: web.Request) -> web.StreamResponse:
    body = await _body(request)
    to, channel = _text(body, "to"), _text(body, "channel")
    if (to is None) == (channel is None):
        raise AppRefusedError(400, "give to or channel, one of them")
    text = str(_text(body, "text", needed=True))
    klass = _class(body, CHAT)
    result, number = await request.app[APP].send_text(text, to=to, channel=channel, klass=klass)
    return _answer(result, **({"id": number} if number else {}))


async def send_data(request: web.Request) -> web.StreamResponse:
    body = await _body(request)
    to, channel = _text(body, "to"), _text(body, "channel")
    if to is not None and channel is not None:
        raise AppRefusedError(400, "give to or channel, or neither for the public channel")
    kind = next((k for k in KINDS.values() if k is not FILE and k.name == body.get("kind")), None)
    if kind is None:
        raise AppRefusedError(400, "no such kind of data")
    klass = _class(body, kind.klass)
    if klass < kind.klass and not (kind.chat and klass == CHAT):
        raise AppRefusedError(400, f"{kind.name} data goes as {NAMES[kind.klass]}")
    receiver = None
    if to is not None:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", to):
            raise AppRefusedError(400, "to must be a node's key, 64 hex characters")
        receiver = bytes.fromhex(to)
    if kind is COMPACT:
        return await _send_compact(request.app[APP], body, receiver, channel, klass)
    if kind is NOTE:
        return await _send_note(request.app[APP], body, receiver, channel, klass)
    data = _base64(body)
    try:
        sent = await request.app[APP].send_data(
            kind, data, to=receiver, channel=channel, klass=klass
        )
    except EnvelopeError as err:
        raise AppRefusedError(400, str(err)) from None
    return _answer(sent.last, pieces=sent.pieces, of=sent.of)


async def _send_compact(
    role: AppRole, body: dict[str, Any], to: bytes | None, channel: str | None, klass: Class
) -> web.StreamResponse:
    if "data" in body:
        raise AppRefusedError(400, "compact takes position, status and readings, not data")
    try:
        sent, unchanged = await role.send_compact(body, to=to, channel=channel, klass=klass)
    except (CompactError, EnvelopeError) as err:
        raise AppRefusedError(400, str(err)) from None
    left_out = {"unchanged": unchanged} if unchanged else {}
    if sent is None:
        return web.json_response({"result": "unchanged", **left_out})
    return _answer(sent.last, pieces=sent.pieces, of=sent.of, **left_out)


async def _send_note(
    role: AppRole, body: dict[str, Any], to: bytes | None, channel: str | None, klass: Class
) -> web.StreamResponse:
    if "data" in body:
        raise AppRefusedError(400, "note takes text, not data")
    text = str(_text(body, "text", needed=True))
    try:
        sent = await role.send_note(text, to=to, channel=channel, klass=klass)
    except (NoteError, EnvelopeError) as err:
        raise AppRefusedError(400, str(err)) from None
    return _answer(sent.last, pieces=sent.pieces, of=sent.of)


async def files(request: web.Request) -> web.StreamResponse:
    """Item 21 AC12: the files offered and held, without their contents."""
    return web.json_response({"files": request.app[APP].files().snapshot()})


async def offer_file(request: web.Request) -> web.StreamResponse:
    body, role = await _body(request), request.app[APP]
    channel, name = _text(body, "channel", needed=True), _text(body, "name", needed=True)
    data = _base64(body)
    try:
        ref = role.files().offer(role.name, str(channel), str(name), data)
    except FileError as err:
        raise AppRefusedError(400, str(err)) from None
    return web.json_response({"id": ref})


async def one_file(request: web.Request) -> web.StreamResponse:
    """A file held whole; or ask for one; or stop a fetch or drop a file."""
    role, ref = request.app[APP], request.match_info["id"]
    share = role.files()
    file = next((f for f in share.snapshot() if f["id"] == ref), None)
    if file is None:
        raise AppRefusedError(404, "no such file; it may have expired")
    if request.method == "GET":
        try:
            name, data = share.saved(ref)
        except FileError as err:
            raise AppRefusedError(409, str(err)) from None
        return web.json_response({"name": name, "data": base64.b64encode(data).decode()})
    if request.method == "POST":
        share.get(ref, role.name)
    else:
        share.remove(ref)
    return web.json_response({"result": "ok"})


async def events(request: web.Request) -> web.StreamResponse:
    """AC5: what the app subscribes to, as it comes."""
    role = request.app[APP]
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=MAX_ASK_BYTES)
    await ws.prepare(request)
    transport = request.transport

    def cut() -> None:
        if transport is not None:
            transport.abort()  # Not a polite close: an app that stopped reading would block it.

    stream = Stream(cut)
    role.connect(stream)
    writer = asyncio.create_task(_write(ws, stream))
    rate = _Rate()
    try:
        async for message in ws:
            role.active()
            if message.type != WSMsgType.TEXT or not rate.allow():
                break
            try:
                _subscriptions(role, stream, message.data)
            except AppRefusedError as err:
                stream.put({"type": "error", "error": str(err)})
    finally:
        role.disconnect(stream)
        writer.cancel()
        await asyncio.gather(writer, return_exceptions=True)
    return ws


async def _write(ws: web.WebSocketResponse, stream: Stream) -> None:
    while (event := await stream.next()) is not None:
        await ws.send_json(event)


def _subscriptions(role: AppRole, stream: Stream, text: str) -> None:
    try:
        asked = json.loads(text)
    except (ValueError, RecursionError):
        raise AppRefusedError(400, "that is not JSON") from None
    if not isinstance(asked, dict) or not {"subscribe", "unsubscribe"} & asked.keys():
        raise AppRefusedError(400, "send subscribe or unsubscribe with a list of topics")
    lists = [asked.get("subscribe", []), asked.get("unsubscribe", [])]
    if not all(isinstance(x, list) and all(isinstance(t, str) for t in x) for x in lists):
        raise AppRefusedError(400, "topics must be a list of text")
    role.subscribe(stream, lists[0])
    stream.topics.difference_update(lists[1])
    stream.put({"type": "subscribed", "topics": sorted(stream.topics)})
    role.give_held(stream)


@contextlib.asynccontextmanager
async def serve(role: AppRole, port: int) -> AsyncIterator[tuple[str, int]]:
    """Listen for this one app until the role stops; OSError if the port is taken."""
    app = web.Application(middlewares=[_guard(role, _Rate())], client_max_size=MAX_BODY_BYTES)
    app[APP] = role
    sends = _Sends()
    app.router.add_get("/v1/status", status)
    app.router.add_get("/v1/map", mesh_map)
    app.router.add_get("/v1/contacts", contacts)
    app.router.add_get("/v1/channels", channels)
    app.router.add_post("/v1/channels", join)
    app.router.add_delete("/v1/channels/{name}", leave)
    app.router.add_post("/v1/messages", sends.limited(send_message))
    app.router.add_post("/v1/data", sends.limited(send_data))
    app.router.add_get("/v1/files", files)
    app.router.add_post("/v1/files", offer_file)
    app.router.add_get("/v1/files/{id}", one_file)
    app.router.add_post("/v1/files/{id}/get", one_file)
    app.router.add_delete("/v1/files/{id}", one_file)
    app.router.add_get("/v1/events", events)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1.0)
    try:
        await runner.setup()
        await web.TCPSite(runner, LOOPBACK, port).start()
        host, bound = runner.addresses[0][:2]
        yield str(host), int(bound)
    finally:
        await runner.cleanup()
