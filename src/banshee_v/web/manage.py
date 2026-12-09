"""Routes that change the setup (AC15): thin handlers over control and edits, JSON replies."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from banshee_v import edits
from banshee_v.control import Control
from banshee_v.settings_file import SettingsConflictError, SettingsDamagedError
from banshee_v.web.auth import AuthError, WrongCodeError
from banshee_v.web.keys import CONSOLE, LOCKOUT, STORE

log = logging.getLogger(__name__)
Form = dict[str, str]
Action = Callable[[web.Request, Control, Form], Awaitable[str]]


def reply(message: str, status: int = 200, *, reload: bool = False) -> web.Response:
    return web.json_response(
        {"ok": status == 200, "message": message, "reload": reload}, status=status
    )


async def _form(request: web.Request) -> Form:
    posted = await request.post()
    return {key: value for key, value in posted.items() if isinstance(value, str)}


def changing(action: Action, *, reload: bool = True) -> Callable[[web.Request], Awaitable[Any]]:
    """Run one change; every refusal is a plain message and leaves the setup as it was (AC4)."""

    async def handler(request: web.Request) -> web.StreamResponse:
        control = request.app[CONSOLE].control if CONSOLE in request.app else None
        if control is None:
            raise web.HTTPNotFound()
        try:
            message = await action(request, control, await _form(request))
        except KeyError:
            raise web.HTTPNotFound() from None
        except SettingsConflictError as err:
            return reply(f"Not saved: {err}.", 409)
        except SettingsDamagedError as err:
            return reply(f"Not saved: {err}. Fix the file by hand.", 409)
        except (ValueError, AuthError) as err:
            return reply(f"Not saved: {err}.", 400)
        except OSError as err:
            log.error("settings save failed: %s", err)
            return reply(f"Not saved: the disk refused the write ({err.strerror}).", 507)
        log.info("admin %s from %s", request.path, request.remote)
        return reply(message, reload=reload)

    return handler


def _version(form: Form) -> str:
    return form.get("version", "")


async def edit_role(request: web.Request, control: Control, form: Form) -> str:
    name = request.match_info["name"]
    interval = form.get("advert_interval_hours", "")
    edit = edits.edit_role(
        name,
        node_name=form.get("node_name"),
        share=edits.number(form.get("share", ""), "share") / 100 if form.get("share") else None,
        advert_interval_hours=edits.whole(interval, "advert interval") if interval else None,
    )
    return await control.change(_version(form), edit)


async def set_location(request: web.Request, control: Control, form: Form) -> str:
    name = request.match_info["name"]
    if form.get("clear"):
        return await control.set_location(name, None)
    at = (
        edits.number(form.get("latitude", ""), "latitude"),
        edits.number(form.get("longitude", ""), "longitude"),
    )
    return await control.set_location(name, at)


async def remove_role(request: web.Request, control: Control, form: Form) -> str:
    name = request.match_info["name"]
    await control.change(_version(form), edits.remove_role(name))
    return f"{name} removed; its key and state files are kept."


async def add_role(request: web.Request, control: Control, form: Form) -> str:
    edit = edits.add_role(
        control.settings,
        form.get("kind", ""),
        form.get("name", "").strip(),
        form.get("node_name", ""),
        edits.whole(form.get("port", ""), "port"),
        edits.number(form.get("share", ""), "share") / 100,
    )
    return await control.change(_version(form), edit)


async def edit_radio(request: web.Request, control: Control, form: Form) -> str:
    amplifier = {"on": True, "off": False}.get(form.get("receive_amplifier", ""))
    edit = edits.edit_radio(
        region=form.get("region", ""),
        preset=form.get("preset", ""),
        tx_power_dbm=edits.whole(form.get("tx_power_dbm", ""), "power"),
        receive_amplifier=amplifier,
    )
    return await control.change(_version(form), edit)


async def restart_radio(request: web.Request, control: Control, form: Form) -> str:
    await control.restart_radio()
    return "The radio is restarting; every role is back on the air in a few seconds."


async def change_password(request: web.Request) -> web.StreamResponse:
    """AC15: needs the current password; wrong ones count toward the sign-in lock."""
    try:
        return reply(await _new_password(request, await _form(request)))
    except AuthError as err:
        return reply(f"Not changed: {err}", 400)


async def _new_password(request: web.Request, form: Form) -> str:
    lockout = request.app[LOCKOUT]
    if lockout.locked_for():
        raise AuthError("too many wrong passwords; wait and try again.")
    if form.get("new", "") != form.get("confirm", ""):
        raise AuthError("the two new passwords differ.")
    try:
        store = request.app[STORE]
        await asyncio.to_thread(store.change_password, form.get("current", ""), form["new"])
    except WrongCodeError:
        lockout.failed()
        raise
    lockout.succeeded()
    log.info("admin password changed from %s", request.remote)
    return "Password changed."


def routes(app: web.Application) -> None:
    """Registered before the catch-all role action route."""
    app.router.add_post("/roles/add", changing(add_role))
    app.router.add_post("/roles/{name}/edit", changing(edit_role))
    app.router.add_post("/roles/{name}/location", changing(set_location, reload=False))
    app.router.add_post("/roles/{name}/remove", changing(remove_role))
    app.router.add_post("/radio", changing(edit_radio))
    app.router.add_post("/radio/restart", changing(restart_radio))
    app.router.add_post("/admin/password", change_password)
