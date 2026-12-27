"""The admin screen's routes: thin handlers over auth and the console; checks live in middleware."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path

from aiohttp import web

from banshee_v import isolation, ports
from banshee_v.network import home_network
from banshee_v.repeater_checks import CheckRefusedError
from banshee_v.roles import AdvertRefusedError
from banshee_v.say import SayRefusedError, SayUnknownError
from banshee_v.settings_file import SettingsDamagedError
from banshee_v.web import companion_channels, events, file_routes, manage, pages
from banshee_v.web.auth import (
    AdminStore,
    AuthError,
    Lockout,
    Sessions,
    WrongCodeError,
)
from banshee_v.web.console import Console
from banshee_v.web.console_page import console_body
from banshee_v.web.keys import CLOSING, CONSOLE, COOKIE, CSRF, LOCKOUT, SESSIONS, STORE

log = logging.getLogger(__name__)

FORM_COOKIE = "bv_form"  # Double-submit token for the two forms used before signing in.
STATIC = Path(__file__).with_name("static")
PUBLIC = frozenset({"/setup", "/sign-in"})
MAX_FORM_BYTES = 1024 * 1024  # A MeshCore backup with a full contact list fits.
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


@web.middleware
async def home_only(request: web.Request, handler: Handler) -> web.StreamResponse:
    """AC3: loopback and private addresses only; anything else is refused and logged."""
    if not home_network(request.remote):
        log.warning(
            "admin screen refused %s %s from %s", request.method, request.path, request.remote
        )
        return web.Response(status=403, text="Home network only.")
    transport = request.transport
    if transport is not None and isolation.from_guest(
        transport.get_extra_info("peername"), transport.get_extra_info("sockname")
    ):
        # Guest isolation AC3: a room server or repeater is on 127.0.0.1 but is not the owner.
        log.warning(
            "admin screen refused %s %s from a room server or repeater",
            request.method,
            request.path,
        )
        return web.Response(status=403, text="Not for room servers or repeaters.")
    return await handler(request)


@web.middleware
async def headers(request: web.Request, handler: Handler) -> web.StreamResponse:
    response = await handler(request)
    response.headers.update(HEADERS)
    if not request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@web.middleware
async def https_only(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Over HTTPS: browsers keep to it, and cookies are only ever sent over it."""
    response = await handler(request)
    response.headers["Strict-Transport-Security"] = "max-age=31536000"
    for cookie in response.cookies.values():
        cookie["secure"] = True
    return response


@web.middleware
async def signed_in(request: web.Request, handler: Handler) -> web.StreamResponse:
    """AC2: all but setup, sign-in and assets need a live session; posts need its CSRF."""
    if request.path in PUBLIC or request.path.startswith("/static/"):
        return await handler(request)
    store = request.app[STORE]
    csrf = request.app[SESSIONS].get(request.cookies.get(COOKIE, ""))
    if csrf is None:
        if request.method != "GET":
            return web.Response(status=401, text="Signed out.")
        raise web.HTTPSeeOther("/sign-in" if store.is_set_up() else "/setup")
    if request.method != "GET":
        sent = request.headers.get("X-CSRF") or str((await request.post()).get("csrf", ""))
        if not hmac.compare_digest(sent.encode(), csrf.encode()):
            return web.Response(status=403, text="Stale page: reload and try again.")
    request[CSRF] = csrf
    return await handler(request)


def _html(text: str, status: int = 200) -> web.Response:
    return web.Response(text=text, status=status, content_type="text/html")


def _form_page(
    render: Callable[..., str], error: str | None = None, status: int = 200
) -> web.Response:
    token = secrets.token_urlsafe(32)
    response = _html(render(token, error), status)
    response.set_cookie(FORM_COOKIE, token, httponly=True, samesite="Strict", path="/")
    return response


async def _checked_form(request: web.Request) -> dict[str, str] | None:
    form = await request.post()
    cookie, sent = request.cookies.get(FORM_COOKIE, ""), str(form.get("csrf", ""))
    if not cookie or not hmac.compare_digest(cookie.encode(), sent.encode()):
        return None
    return {key: str(value) for key, value in form.items()}


async def setup_get(request: web.Request) -> web.StreamResponse:
    if request.app[STORE].is_set_up():
        raise web.HTTPSeeOther("/sign-in")
    return _form_page(pages.setup_page)


async def setup_post(request: web.Request) -> web.StreamResponse:
    store, lockout = request.app[STORE], request.app[LOCKOUT]
    if store.is_set_up():
        raise web.HTTPSeeOther("/sign-in")
    form = await _checked_form(request)
    if form is None:
        return _form_page(pages.setup_page, "That page had gone stale; try again.", 403)
    if lockout.locked_for(request.remote):
        return _form_page(pages.setup_page, _locked(lockout, request.remote), 429)
    if form.get("password") != form.get("confirm"):
        return _form_page(pages.setup_page, "The two passwords differ.", 400)
    try:
        await asyncio.to_thread(
            store.complete_setup, form.get("password", ""), form.get("code", "")
        )
    except AuthError as error:
        if isinstance(error, WrongCodeError):
            lockout.failed(request.remote)
        return _form_page(pages.setup_page, str(error), 400)
    log.info("admin password set from %s", request.remote)
    raise web.HTTPSeeOther("/sign-in")


def _locked(lockout: Lockout, address: str | None) -> str:
    minutes = (lockout.locked_for(address) + 59) // 60
    return f"Too many wrong tries. Sign-in is locked for {minutes} more minutes."


async def sign_in_get(request: web.Request) -> web.StreamResponse:
    if not request.app[STORE].is_set_up():
        raise web.HTTPSeeOther("/setup")
    return _form_page(pages.sign_in_page)


async def sign_in_post(request: web.Request) -> web.StreamResponse:
    store, lockout = request.app[STORE], request.app[LOCKOUT]
    if not store.is_set_up():
        raise web.HTTPSeeOther("/setup")
    form = await _checked_form(request)
    if form is None:
        return _form_page(pages.sign_in_page, "That page had gone stale; try again.", 403)
    if lockout.locked_for(request.remote):
        return _form_page(pages.sign_in_page, _locked(lockout, request.remote), 429)
    if not await asyncio.to_thread(store.check_password, form.get("password", "")):
        lockout.failed(request.remote)
        log.warning("admin sign-in failed from %s", request.remote)
        return _form_page(pages.sign_in_page, "That password is not right.", 401)
    lockout.succeeded(request.remote)
    token, _ = request.app[SESSIONS].create()
    log.info("admin signed in from %s", request.remote)
    response = web.HTTPSeeOther("/")
    response.set_cookie(COOKIE, token, httponly=True, samesite="Strict", path="/")
    response.del_cookie(FORM_COOKIE, path="/")
    raise response


async def sign_out(request: web.Request) -> web.StreamResponse:
    request.app[SESSIONS].end(request.cookies.get(COOKIE, ""))
    response = web.HTTPSeeOther("/sign-in")
    response.del_cookie(COOKIE, path="/")
    raise response


async def sign_out_all(request: web.Request) -> web.StreamResponse:
    """AC15: every session ends, this one too."""
    count = request.app[SESSIONS].end_all()
    log.info("admin signed out %d sessions from %s", count, request.remote)
    response = manage.reply("Signed out everywhere.", reload=True)
    response.del_cookie(COOKIE, path="/")
    return response


async def console_page(request: web.Request) -> web.StreamResponse:
    console = request.app.get(CONSOLE)
    snapshot = console.snapshot() if console is not None else None
    control = console.control if console is not None else None
    version = None
    free: list[int] = []
    if control is not None:
        free = await asyncio.to_thread(ports.suggest, control.settings)
        try:
            version = await asyncio.to_thread(control.version)
        except SettingsDamagedError as err:
            log.error("admin screen: %s", err)
    body = pages.top_bar(request[CSRF]) + console_body(
        snapshot,
        request[CSRF],
        version,
        editable=control is not None,
        has_guest=control is not None and any(r.kind == "guest" for r in control.settings.roles),
        free_ports=free,
        host=_reached_at(request),
    )
    return _html(pages.layout("Console", body, wide=True, script="console.js"))


def _reached_at(request: web.Request) -> str | None:
    """This computer's address as the browser reached it: the one a phone on that network uses."""
    sock = request.transport.get_extra_info("sockname") if request.transport else None
    if not sock:
        return None
    ip = str(sock[0]).removeprefix("::ffff:")
    try:
        return None if ipaddress.ip_address(ip).is_loopback else ip
    except ValueError:
        return None


async def role_action(request: web.Request) -> web.StreamResponse:
    """AC9: start, stop or restart one role; the others and the modem carry on."""
    if CONSOLE not in request.app:
        raise web.HTTPNotFound()
    name, action = request.match_info["name"], request.match_info["action"]
    try:
        await request.app[CONSOLE].act(name, action)
    except KeyError:
        raise web.HTTPNotFound() from None
    log.info("admin %s role %s from %s", action, name, request.remote)
    return web.json_response({"ok": True})


async def send_advert(request: web.Request) -> web.StreamResponse:
    """AC13: one advert, zero-hop or flood, through the budget; the reason if refused."""
    if CONSOLE not in request.app:
        raise web.HTTPNotFound()
    name = request.match_info["name"]
    route = (await request.post()).get("route", "")
    try:
        await request.app[CONSOLE].advert(name, str(route))
    except KeyError:
        raise web.HTTPNotFound() from None
    except AdvertRefusedError as err:
        return web.json_response({"ok": False, "message": str(err)}, status=409)
    log.info("admin sent a %s advert for role %s from %s", route, name, request.remote)
    return web.json_response({"ok": True, "message": "Advert sent."})


async def say(request: web.Request) -> web.StreamResponse:
    """Item 32: one channel message as a companion; its log line never holds the text."""
    if CONSOLE not in request.app:
        raise web.HTTPNotFound()
    post = await request.post()
    channel, text, once = (str(post.get(part, "")) for part in ("channel", "text", "once"))
    try:
        message = await request.app[CONSOLE].say(
            request.match_info["name"], channel, text, once, request.remote
        )
    except KeyError:
        raise web.HTTPNotFound() from None
    except (SayRefusedError, SayUnknownError) as err:
        return web.json_response({"ok": False, "message": str(err)}, status=409)
    return web.json_response({"ok": True, "message": message})


async def find_repeaters(request: web.Request) -> web.StreamResponse:
    """Item 30 AC1: ask which repeaters are in range; answers arrive with the live figures."""
    if CONSOLE not in request.app:
        raise web.HTTPNotFound()
    try:
        await request.app[CONSOLE].find_repeaters()
    except CheckRefusedError as err:
        return web.json_response({"ok": False, "message": str(err)}, status=409)
    log.info("admin asked which repeaters are in range from %s", request.remote)
    return web.json_response({"ok": True, "message": "Asked."})


async def check_signal(request: web.Request) -> web.StreamResponse:
    """Item 30 AC2: trace to one listed repeater and back."""
    if CONSOLE not in request.app:
        raise web.HTTPNotFound()
    key = str((await request.post()).get("repeater", ""))
    try:
        await request.app[CONSOLE].check_signal(key)
    except CheckRefusedError as err:
        return web.json_response({"ok": False, "message": str(err)}, status=409)
    log.info("admin checked the signal to a repeater from %s", request.remote)
    return web.json_response({"ok": True, "message": "Sent."})


async def live(request: web.Request) -> web.StreamResponse:
    if CONSOLE not in request.app:
        raise web.HTTPNotFound()
    return await events.stream(request, request.app[CONSOLE], request.app[CLOSING])


async def _closing(app: web.Application) -> None:
    app[CLOSING].set()  # Ends every open event stream so shutdown does not wait on them.


def build_app(
    store: AdminStore,
    sessions: Sessions,
    lockout: Lockout,
    console: Console | None = None,
    *,
    secure: bool = False,
) -> web.Application:
    """The screen; secure when served over HTTPS (console security AC8): Secure cookies, HSTS."""
    middlewares = [home_only, headers, signed_in]
    if secure:
        middlewares.insert(1, https_only)
    app = web.Application(middlewares=middlewares, client_max_size=MAX_FORM_BYTES)
    app[STORE], app[SESSIONS], app[LOCKOUT] = store, sessions, lockout
    app[CLOSING] = asyncio.Event()
    if console is not None:
        app[CONSOLE] = console
    app.on_shutdown.append(_closing)
    app.router.add_get("/setup", setup_get)
    app.router.add_post("/setup", setup_post)
    app.router.add_get("/sign-in", sign_in_get)
    app.router.add_post("/sign-in", sign_in_post)
    app.router.add_post("/sign-out", sign_out)
    app.router.add_get("/", console_page)
    app.router.add_get("/events", live)
    app.router.add_post("/admin/sign-out-all", sign_out_all)
    manage.routes(app)
    companion_channels.add_channel_routes(app)
    file_routes.routes(app)
    app.router.add_post("/checks/find", find_repeaters)
    app.router.add_post("/checks/signal", check_signal)
    app.router.add_post("/roles/{name}/advert", send_advert)
    app.router.add_post("/roles/{name}/say", say)
    app.router.add_post("/roles/{name}/{action}", role_action)
    app.router.add_static("/static/", STATIC, follow_symlinks=False, append_version=False)
    return app
