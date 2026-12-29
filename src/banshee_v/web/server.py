"""Starts the admin screen inside the service; if it cannot, the radio and roles carry on.

Console security AC8: the screen is served over HTTPS on admin.https_port with the host's own
certificate; admin.port answers plain HTTP only to send the browser there.
"""

from __future__ import annotations

import logging
import ssl

from aiohttp import web

from banshee_v import tls
from banshee_v.settings import AdminSettings
from banshee_v.web.app import build_app, home_only
from banshee_v.web.auth import AdminStore, Lockout, Sessions
from banshee_v.web.console import Console

log = logging.getLogger(__name__)


def redirect_app(https_port: int) -> web.Application:
    """Plain HTTP: every request is sent to the same address over HTTPS (308 keeps the method)."""

    async def to_https(request: web.Request) -> web.StreamResponse:
        raise web.HTTPPermanentRedirect(str(request.url.with_scheme("https").with_port(https_port)))

    app = web.Application(middlewares=[home_only])
    app.router.add_route("*", "/{tail:.*}", to_https)
    return app


async def _site(
    runner: web.AppRunner, listen: str, port: int, context: ssl.SSLContext | None
) -> bool:
    try:
        await runner.setup()
        await web.TCPSite(runner, listen, port, ssl_context=context).start()
    except OSError as error:
        log.error("admin screen did not start on %s:%d: %s", listen, port, error)
        await runner.cleanup()
        return False
    return True


async def start_admin(admin: AdminSettings, console: Console | None) -> list[web.AppRunner]:
    """The screen's runners (HTTPS, then the redirect); none if it could not start."""
    try:
        fingerprint = tls.ensure_certificate(admin.cert_file, admin.key_file)
        context = tls.server_context(admin.cert_file, admin.key_file)
    except tls.CertificateError as error:
        log.error("admin screen not started: %s", error)
        return []
    store = AdminStore(admin.admin_file)
    if store.setup_code is not None:
        # AC1, console security AC7: whoever sets the password needs this code from the log.
        log.warning(
            "admin screen first run: open it and set the admin password with setup code %s",
            store.setup_code,
        )
    secure = web.AppRunner(
        build_app(store, Sessions(), Lockout(), console, secure=True), access_log=None
    )
    if not await _site(secure, admin.listen, admin.https_port, context):
        return []
    log.info(
        "admin screen on https://%s:%d (certificate SHA-256 %s)",
        admin.listen,
        admin.https_port,
        fingerprint,
    )
    plain = web.AppRunner(redirect_app(admin.https_port), access_log=None)
    if not await _site(plain, admin.listen, admin.port, None):
        return [secure]  # HTTPS still works; only the old address does not lead there.
    return [secure, plain]
