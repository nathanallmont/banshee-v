"""Admin screen over HTTP: first run, sign-in, CSRF, home network and assets (AC1 to AC3, AC12)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from banshee_v.web import auth
from banshee_v.web.app import build_app, home_only
from banshee_v.web.auth import MAX_FAILURES, AdminStore, Lockout, Sessions
from banshee_v.web.keys import COOKIE
from banshee_v.web.pages import layout, setup_page, sign_in_page

GOOD = "correct horse battery"
Body = Callable[[TestClient[web.Request, web.Application], AdminStore], Awaitable[None]]


def run(tmp_path: Path, body: Body) -> None:
    async def main() -> None:
        store = AdminStore(tmp_path / "admin.json")
        app = build_app(store, Sessions(), Lockout())
        async with TestClient(TestServer(app)) as client:
            await body(client, store)

    asyncio.run(main())


def csrf_of(html: str) -> str:
    found = re.search(r'name="csrf" value="([^"]+)"', html)
    assert found, "page has no CSRF field"
    return found.group(1)


async def set_up(client: Any, store: AdminStore) -> None:
    page = await client.get("/setup")
    form = {"csrf": csrf_of(await page.text()), "password": GOOD, "confirm": GOOD}
    form["code"] = str(store.setup_code)
    response = await client.post("/setup", data=form, allow_redirects=False)
    assert response.status == 303


async def sign_in(client: Any, password: str = GOOD) -> Any:
    page = await client.get("/sign-in")
    form = {"csrf": csrf_of(await page.text()), "password": password}
    return await client.post("/sign-in", data=form, allow_redirects=False)


def test_first_run_sends_everything_to_setup(tmp_path: Path) -> None:
    async def body(client: Any, store: AdminStore) -> None:
        for path in ("/", "/sign-in"):
            response = await client.get(path, allow_redirects=False)
            assert response.status == 303
            assert response.headers["Location"] == "/setup"

    run(tmp_path, body)


def test_setup_then_sign_in(tmp_path: Path) -> None:
    async def body(client: Any, store: AdminStore) -> None:
        await set_up(client, store)
        assert store.is_set_up()
        assert (await client.get("/setup", allow_redirects=False)).status == 303
        assert (await sign_in(client, "wrong password here")).status == 401
        response = await sign_in(client)
        assert response.status == 303
        cookie = response.cookies[COOKIE]
        assert cookie["httponly"] and cookie["samesite"] == "Strict"
        home = await client.get("/")
        assert home.status == 200
        assert "bv-mark" in await home.text()

    run(tmp_path, body)


def test_setup_refusals_leave_first_run_open(tmp_path: Path) -> None:
    async def body(client: Any, store: AdminStore) -> None:
        csrf = csrf_of(await (await client.get("/setup")).text())
        for password, confirm in [("short", "short"), (GOOD, GOOD + "x")]:
            form = {"csrf": csrf, "password": password, "confirm": confirm}
            form["code"] = str(store.setup_code)
            response = await client.post("/setup", data=form)
            assert response.status == 400
            text = await response.text()
            assert GOOD not in text  # A password is never sent back.
            csrf = csrf_of(text)  # Each form carries a fresh token.
        assert not store.is_set_up()

    run(tmp_path, body)


def test_every_page_needs_a_session(tmp_path: Path) -> None:
    async def body(client: Any, store: AdminStore) -> None:
        await set_up(client, store)
        client.session.cookie_jar.clear()
        assert (await client.get("/", allow_redirects=False)).headers["Location"] == "/sign-in"
        assert (await client.post("/sign-out", allow_redirects=False)).status == 401
        assert (await client.get("/static/favicon.svg")).status == 200  # Assets are public.

    run(tmp_path, body)


def test_posts_need_the_csrf_token(tmp_path: Path) -> None:
    async def body(client: Any, store: AdminStore) -> None:
        await set_up(client, store)
        await sign_in(client)
        assert (await client.post("/sign-out", data={"csrf": "forged"})).status == 403
        assert (await client.post("/sign-out", data={})).status == 403
        page = await client.get("/")
        response = await client.post(
            "/sign-out", data={"csrf": csrf_of(await page.text())}, allow_redirects=False
        )
        assert response.status == 303
        assert (await client.get("/", allow_redirects=False)).status == 303

    run(tmp_path, body)


def test_lockout_after_five_wrong_passwords(tmp_path: Path, monkeypatch: Any) -> None:
    # The test client is on 127.0.0.1, which is never locked (console security AC5): here it
    # stands in for a phone on the home network.
    monkeypatch.setattr(auth, "_who", lambda address: "192.168.1.9")

    async def body(client: Any, store: AdminStore) -> None:
        await set_up(client, store)
        for _ in range(MAX_FAILURES):
            assert (await sign_in(client, "wrong password here")).status == 401
        locked = await sign_in(client)  # Even the right password waits out the lock.
        assert locked.status == 429
        assert "minutes" in await locked.text()

    run(tmp_path, body)


def test_the_pi_itself_signs_in_whatever_others_tried(tmp_path: Path) -> None:
    async def body(client: Any, store: AdminStore) -> None:
        await set_up(client, store)
        for _ in range(MAX_FAILURES):
            assert (await sign_in(client, "wrong password here")).status == 401
        assert (await sign_in(client)).status == 303

    run(tmp_path, body)


def test_every_screen_ends_with_the_copyright_line() -> None:
    line = "<footer>© 2026 banshee-v</footer></body></html>"
    for page in (setup_page("c"), sign_in_page("c"), layout("Console", "", wide=True)):
        assert page.endswith(line)


def test_pages_carry_strict_headers_and_no_internet_assets(tmp_path: Path) -> None:
    async def body(client: Any, store: AdminStore) -> None:
        response = await client.get("/setup")
        headers = response.headers
        assert "default-src 'self'" in headers["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["Cache-Control"] == "no-store"
        text = await response.text()
        assert "http://" not in text and "https://" not in text
        for asset in ("/static/app.css", "/static/harbour-ink.css", "/static/fonts/manrope.woff2"):
            assert (await client.get(asset)).status == 200

    run(tmp_path, body)


def test_static_files_cannot_escape_their_folder(tmp_path: Path) -> None:
    async def body(client: Any, store: AdminStore) -> None:
        for path in ("/static/../auth.py", "/static/%2e%2e/auth.py", "/static/..%2fauth.py"):
            response = await client.get(path, allow_redirects=False)
            assert response.status in (303, 403, 404)  # Never the file.

    run(tmp_path, body)


def _request_from(address: str) -> web.Request:
    transport = Mock()
    transport.get_extra_info.return_value = (address, 50000)
    return make_mocked_request("GET", "/", transport=transport)


def test_only_the_home_network_is_answered() -> None:
    async def handler(request: web.Request) -> web.StreamResponse:
        return web.Response(text="ok")

    async def main() -> None:
        assert (await home_only(_request_from("192.168.1.20"), handler)).status == 200
        assert (await home_only(_request_from("8.8.8.8"), handler)).status == 403

    asyncio.run(main())


def test_first_run_needs_the_setup_code(tmp_path: Path, monkeypatch: Any) -> None:
    """Console security AC7: someone else on the home network cannot claim the console."""
    monkeypatch.setattr(auth, "_who", lambda address: "192.168.1.9")

    async def body(client: Any, store: AdminStore) -> None:
        code = store.setup_code
        assert code and (tmp_path / "setup-code.txt").read_text("utf-8").strip() == code
        page = await (await client.get("/setup")).text()
        assert 'name="code"' in page and code not in page  # Asked for, never shown.
        for wrong in ("", "AAAA-AAAA"):
            form = {"csrf": csrf_of(page), "password": GOOD, "confirm": GOOD, "code": wrong}
            response = await client.post("/setup", data=form)
            assert response.status == 400 and "setup code" in await response.text()
            page = await response.text()
        assert not store.is_set_up()
        # Typed loosely (lower case, spaces) it still counts; used once, then gone.
        loose = code.lower().replace("-", " - ")
        form = {"csrf": csrf_of(page), "password": GOOD, "confirm": GOOD, "code": loose}
        assert (await client.post("/setup", data=form, allow_redirects=False)).status == 303
        assert store.is_set_up() and store.setup_code is None
        assert not (tmp_path / "setup-code.txt").exists()

    run(tmp_path, body)


def test_wrong_setup_codes_count_towards_the_lock(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(auth, "_who", lambda address: "192.168.1.9")

    async def body(client: Any, store: AdminStore) -> None:
        page = await (await client.get("/setup")).text()
        for _ in range(MAX_FAILURES):
            form = {"csrf": csrf_of(page), "password": GOOD, "confirm": GOOD, "code": "nope"}
            page = await (await client.post("/setup", data=form)).text()
        form = {"csrf": csrf_of(page), "password": GOOD, "confirm": GOOD}
        form["code"] = str(store.setup_code)
        assert (await client.post("/setup", data=form)).status == 429

    run(tmp_path, body)
