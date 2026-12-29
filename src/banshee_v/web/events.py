"""Server-sent events: the console snapshot, sent on change, at most once a second (AC8)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

from aiohttp import web

from banshee_v.web.console import Console

INTERVAL_S = 1.0
KEEPALIVE_S = 25.0  # A comment line now and then keeps idle proxies and phones from dropping it.


async def stream(
    request: web.Request, console: Console, closing: asyncio.Event, signed_in: Callable[[], bool]
) -> web.StreamResponse:
    """Until the browser goes, the screen closes, or the session it belongs to ends."""
    response = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        }
    )
    await response.prepare(request)
    last, quiet_s = "", 0.0
    try:
        while not closing.is_set() and signed_in():
            text = json.dumps(console.snapshot(), sort_keys=True)
            if text != last:
                await response.write(f"data: {text}\n\n".encode())
                last, quiet_s = text, 0.0
            elif quiet_s >= KEEPALIVE_S:
                await response.write(b": keepalive\n\n")
                quiet_s = 0.0
            try:
                await asyncio.wait_for(closing.wait(), INTERVAL_S)
            except TimeoutError:
                quiet_s += INTERVAL_S
    except (ConnectionResetError, ConnectionError):
        pass  # The browser went away.
    return response
