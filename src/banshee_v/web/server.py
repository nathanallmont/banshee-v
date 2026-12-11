"""Starts the admin screen inside the service; if it cannot, the radio and roles carry on."""

from __future__ import annotations

import logging

from aiohttp import web

from banshee_v.settings import AdminSettings
from banshee_v.web.app import build_app
from banshee_v.web.auth import AdminStore, Lockout, Sessions
from banshee_v.web.console import Console

log = logging.getLogger(__name__)


async def start_admin(admin: AdminSettings, console: Console) -> web.AppRunner | None:
    store = AdminStore(admin.admin_file)
    if store.setup_code is not None:
        # AC1, console security AC7: whoever sets the password needs this code from the log.
        log.warning(
            "admin screen first run: open it and set the admin password with setup code %s",
            store.setup_code,
        )
    runner = web.AppRunner(build_app(store, Sessions(), Lockout(), console), access_log=None)
    try:
        await runner.setup()
        await web.TCPSite(runner, admin.listen, admin.port).start()
    except OSError as error:
        log.error("admin screen did not start on %s:%d: %s", admin.listen, admin.port, error)
        await runner.cleanup()
        return None
    log.info("admin screen on %s:%d", admin.listen, admin.port)
    return runner
