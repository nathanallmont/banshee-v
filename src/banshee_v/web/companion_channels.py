"""Item 33: the routes behind a companion's channel list. Keys are never logged."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from banshee_v import channels
from banshee_v.channels import ChannelRefusedError
from banshee_v.web.keys import CONSOLE
from banshee_v.web.manage import Form, password_again, posted_form, reply

log = logging.getLogger(__name__)
Action = Callable[[web.Request, Any, Form], Awaitable[web.StreamResponse]]


def _shown(name: str) -> str:
    return "".join(ch for ch in name if ch.isprintable())


def _companion(request: web.Request) -> Any:
    if CONSOLE not in request.app:
        raise web.HTTPNotFound()
    try:
        companion = request.app[CONSOLE].tile_companion(request.match_info["name"])
    except KeyError:
        raise web.HTTPNotFound() from None
    if companion is None:
        raise ChannelRefusedError("this node is not running")
    return companion


def _asked(action: Action, refused: str) -> Callable[[web.Request], Awaitable[Any]]:
    async def handler(request: web.Request) -> web.StreamResponse:
        form = await posted_form(request)
        try:
            return await action(request, _companion(request), form)
        except ChannelRefusedError as err:
            return reply(f"{refused}: {err}.", 409)

    return handler


async def _add(request: web.Request, companion: Any, form: Form) -> web.StreamResponse:
    kind = form.get("kind", "")
    name = channels.add(companion, kind, form.get("name", ""), form.get("key", ""))
    role = request.match_info["name"]
    log.info("admin added channel %s (%s) to %s from %s", _shown(name), kind, role, request.remote)
    return reply(f"{name} added.")


async def _remove(request: web.Request, companion: Any, form: Form) -> web.StreamResponse:
    name = channels.remove(companion, form.get("channel", ""))
    role = request.match_info["name"]
    log.info("admin removed channel %s of %s from %s", _shown(name), role, request.remote)
    return reply(f"{name} removed.")


async def _key(request: web.Request, companion: Any, form: Form) -> web.StreamResponse:
    ref = form.get("channel", "")
    name, key = channels.key_of(companion, ref)  # A channel that is gone asks for no password.
    if (refused := await password_again(request)) is not None:
        return refused
    role = request.match_info["name"]
    log.info("admin showed the key of channel %s of %s to %s", _shown(name), role, request.remote)
    return web.json_response({"ok": True, "key": key, "message": ""})


def add_channel_routes(app: web.Application) -> None:
    at = "/roles/{name}/channels"
    app.router.add_post(f"{at}/add", _asked(_add, "Not added"))
    app.router.add_post(f"{at}/remove", _asked(_remove, "Not removed"))
    app.router.add_post(f"{at}/key", _asked(_key, "Not shown"))
