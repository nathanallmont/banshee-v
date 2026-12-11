"""The admin app's shared state keys, in one place for every route module."""

from __future__ import annotations

import asyncio

from aiohttp import web

from banshee_v.web.auth import AdminStore, Lockout, Sessions
from banshee_v.web.console import Console

STORE = web.AppKey("store", AdminStore)
SESSIONS = web.AppKey("sessions", Sessions)
LOCKOUT = web.AppKey("lockout", Lockout)
CSRF = web.RequestKey("csrf", str)
CONSOLE = web.AppKey("console", Console)
CLOSING = web.AppKey("closing", asyncio.Event)
COOKIE = "bv_session"  # The session cookie.
