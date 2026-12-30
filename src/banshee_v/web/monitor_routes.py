"""Item 24: the figures behind the charts, the list of alerts, and the alert rules."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

from aiohttp import web

from banshee_v import edits
from banshee_v.alerts import AlertRules
from banshee_v.control import Control
from banshee_v.monitor import Monitor
from banshee_v.settings import ALERT_NUMBERS, ALERT_SWITCHES
from banshee_v.web.keys import CONSOLE
from banshee_v.web.manage import Form, changing, reply

log = logging.getLogger(__name__)


def _monitor(request: web.Request) -> Monitor:
    monitor = request.app[CONSOLE].monitor if CONSOLE in request.app else None
    if monitor is None:
        raise web.HTTPNotFound()
    return monitor


async def history(request: web.Request) -> web.StreamResponse:
    """AC3, AC12: one role's figures, or this computer's, over a day, a week or 30 days."""
    monitor, role = _monitor(request), request.match_info.get("name")
    if role is not None and role not in request.app[CONSOLE].role_names():
        raise web.HTTPNotFound()
    try:
        found = await monitor.series(role, request.query.get("span", "day"))
    except KeyError:
        raise web.HTTPNotFound() from None
    except (sqlite3.Error, OSError) as err:
        log.error("history could not be read: %s", err)
        return reply("The history can't be read. The log says why.", 503)
    return web.json_response(found)


async def alerts(request: web.Request) -> web.StreamResponse:
    """AC7: those on now and those past, newest first."""
    return web.json_response({"alerts": _monitor(request).listed()})


async def edit_rules(request: web.Request, control: Control, form: Form) -> str:
    """AC9: saved, then used from the next round; nothing restarts."""
    chosen: dict[str, Any] = {
        key: edits.whole(form.get(key, ""), key.replace("_", " ")) for key in ALERT_NUMBERS
    }
    chosen |= {key: form.get(key) == "on" for key in ALERT_SWITCHES}
    return await control.change(form.get("version", ""), edits.alert_rules(AlertRules(**chosen)))


def routes(app: web.Application) -> None:
    app.router.add_get("/history/host", history)
    app.router.add_get("/history/roles/{name}", history)
    app.router.add_get("/alerts", alerts)
    app.router.add_post("/alerts/rules", changing(edit_rules))
