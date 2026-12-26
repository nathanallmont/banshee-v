"""Item 21: the Files panel's routes: offer a file, fetch one, save it, cancel or remove."""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import web

from banshee_v.file_codec import FileError
from banshee_v.web.console import Console
from banshee_v.web.keys import CONSOLE
from banshee_v.web.manage import disposition, reply

log = logging.getLogger(__name__)


def _console(request: web.Request) -> Console:
    if CONSOLE not in request.app:
        raise web.HTTPNotFound()
    return request.app[CONSOLE]


async def offer(request: web.Request) -> web.StreamResponse:
    """AC1, AC2: the file is held here and one packet offers it."""
    form = await request.post()
    given: Any = form.get("file")
    if not isinstance(given, web.FileField):
        return reply("Choose a file first.", 400)
    try:
        _console(request).offer_file(
            str(form.get("node", "")),
            str(form.get("channel", "")),
            given.filename,
            given.file.read(),
        )
    except FileError as err:
        return reply(f"Not sent: {err}.", 400)
    log.info("admin offered a file from %s", request.remote)
    return reply("Offered. It goes when someone presses Get.")


async def act(request: web.Request) -> web.StreamResponse:
    console, what = _console(request), request.match_info["what"]
    ref = str((await request.post()).get("id", ""))
    try:
        if what == "save":
            return _saved(*console.files.saved(ref))
        if what == "get":
            console.get_file(ref)
            message = "Asked for it."
        elif what == "cancel":
            console.files.cancel(ref)
            message = "Cancelled."
        else:
            console.files.remove(ref)
            message = "Removed."
    except FileError as err:
        return reply(f"{str(err)[:1].upper()}{str(err)[1:]}.", 409)
    log.info("admin %s a file from %s", what, request.remote)
    return reply(message)


def _saved(name: str, data: bytes) -> web.Response:
    """AC11: always a download, whatever the file says it is."""
    plain = "".join(c for c in name if c.isascii() and (c.isalnum() or c in " ._-")).strip(" .")
    return web.Response(
        body=data,
        content_type="application/octet-stream",
        headers={"Content-Disposition": disposition(name, plain or "file")},
    )


def routes(app: web.Application) -> None:
    app.router.add_post("/files/offer", offer)
    app.router.add_post("/files/{what:get|save|cancel|remove}", act)
