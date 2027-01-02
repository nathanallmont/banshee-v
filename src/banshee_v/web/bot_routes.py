"""Item 41: Bot Studio's page, and the few things it asks for. What is said in Try it is
never logged or kept beyond its chat."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from banshee_v.bot_role import StaleError
from banshee_v.bots import Bots
from banshee_v.settings_file import SettingsConflictError, SettingsDamagedError
from banshee_v.web import pages
from banshee_v.web.keys import CONSOLE, CSRF
from banshee_v.web.studio_page import studio_body

log = logging.getLogger(__name__)
Body = dict[str, Any]
Ask = Callable[[Bots, Body], Awaitable[Body]]


def _bots(request: web.Request) -> Bots:
    bots: Bots | None = request.app[CONSOLE].bots if CONSOLE in request.app else None
    if bots is None:
        raise web.HTTPNotFound()
    return bots


async def page(request: web.Request) -> web.StreamResponse:
    _bots(request)
    body = pages.top_bar(request[CSRF], home=True) + studio_body(request[CSRF])
    text = pages.layout("Bot Studio", body, wide=True, script="studio.js", style="studio.css")
    return web.Response(text=text, content_type="text/html")


async def data(request: web.Request) -> web.StreamResponse:
    try:
        return web.json_response(await _bots(request).page(request.query.get("bot", "")))
    except KeyError:
        raise web.HTTPNotFound() from None


def _said(body: Body, field: str) -> str:
    value = body.get(field, "")
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    return value


def _sentence(err: Exception) -> str:
    text = str(err).rstrip(".") or "that did not work"
    return f"{text[0].upper()}{text[1:]}."


def asking(ask: Ask) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    """Every refusal is a plain message, and changes nothing."""

    async def handler(request: web.Request) -> web.StreamResponse:
        bots, status = _bots(request), 400
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("that was not understood")
            return web.json_response({"ok": True, **await ask(bots, body)})
        except KeyError:
            raise web.HTTPNotFound() from None
        except (StaleError, SettingsConflictError, SettingsDamagedError) as err:
            message, status = _sentence(err), 409
        except (ValueError, RecursionError) as err:
            message = _sentence(err)
        except OSError as err:
            log.error("bot save failed: %s", err)
            message, status = f"Not saved: the disk refused the write ({err.strerror}).", 507
        return web.json_response({"ok": False, "message": message}, status=status)

    return handler


async def check(bots: Bots, body: Body) -> Body:
    found = bots.check(body.get("design"), _said(body, "node_name"), _said(body, "name"))
    return {"problems": found}


async def to_file(bots: Bots, body: Body) -> Body:
    file, text = bots.to_file(body.get("design"), _said(body, "node_name"))
    return {"file": file, "text": text}


async def open_file(bots: Bots, body: Body) -> Body:
    return bots.open_file(_said(body, "text"))


async def try_it(bots: Bots, body: Body) -> Body:
    event = body.get("event")
    if not isinstance(event, dict):
        raise ValueError("that was not understood")
    return await bots.try_it(
        _said(body, "chat"), body.get("design"), _said(body, "node_name"), event
    )


async def live(bots: Bots, body: Body) -> Body:
    share = body.get("share")
    if isinstance(share, bool) or not isinstance(share, int | float) or not 0.1 <= share <= 100:
        raise ValueError("the airtime share must be 0.1 to 100 percent")
    name = await bots.go_live(
        body.get("design"), _said(body, "node_name"), share / 100, _said(body, "take_from")
    )
    return {"name": name}


async def save(bots: Bots, body: Body) -> Body:
    message = await bots.save(
        _said(body, "name"),
        body.get("design"),
        _said(body, "version"),
        start=body.get("start") is True,
    )
    return {"message": message}


async def put_back(bots: Bots, body: Body) -> Body:
    return {"message": await bots.put_back(_said(body, "name"), _said(body, "version"))}


def routes(app: web.Application) -> None:
    app.router.add_get("/studio", page)
    app.router.add_get("/studio/data", data)
    for path, ask in (
        ("check", check),
        ("file", to_file),
        ("open", open_file),
        ("try", try_it),
        ("live", live),
        ("save", save),
        ("back", put_back),
    ):
        app.router.add_post(f"/studio/{path}", asking(ask))
