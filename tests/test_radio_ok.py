"""The once-a-minute "radio is OK" call that a radio-off email rests on."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from banshee_v import radio_ok
from banshee_v.radio_ok import RadioOk
from banshee_v.settings import load_settings
from test_settings_keys import GOOD
from test_web_console import ADMIN

LINK = "https://watch.example/secret-key"


class Service:
    def __init__(self, tmp_path: Path, link: str | None = LINK) -> None:
        self.modem, self.answer, self.calls = "ok", 200, list[str]()
        self.error: Exception | None = None
        self.file = tmp_path / "radio-ok-link.txt"
        if link is not None:
            self.file.write_text(link + "\n", encoding="utf-8")
        self.told = RadioOk(self.file, modem=lambda: self.modem, call=self.call)

    async def call(self, link: str) -> int:
        self.calls.append(link)
        if self.error is not None:
            raise self.error
        return self.answer

    def tell(self) -> None:
        asyncio.run(self.told.tell())


def test_it_is_told_only_while_the_radio_works(tmp_path: Path) -> None:
    it = Service(tmp_path)
    it.tell()
    assert it.calls == [LINK]
    for modem in ("not connected", "not answering", "restarting", "starting"):
        it.modem = modem
        it.tell()
    assert it.calls == [LINK]


def test_with_no_link_nothing_is_sent_and_one_added_later_is_used(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    it = Service(tmp_path, None)
    it.tell()
    assert not it.calls and not caplog.records
    it.file.write_text(LINK, encoding="utf-8")
    it.tell()
    assert it.calls == [LINK]


def test_only_https_is_used(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    it = Service(tmp_path, "http://watch.example/secret-key")
    it.tell()
    assert not it.calls
    assert "must start with https" in caplog.text and "secret-key" not in caplog.text


def test_a_failure_is_logged_once_without_the_link(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    it = Service(tmp_path)
    it.error = aiohttp.InvalidURL(LINK)
    it.tell()
    it.tell()
    assert len(caplog.records) == 1 and "InvalidURL" in caplog.text
    it.error, it.answer = None, 401
    it.tell()
    assert "it answered 401" in caplog.text
    it.answer = 204
    it.tell()
    assert "told again" in caplog.records[-1].message
    assert "secret-key" not in caplog.text


def test_the_call_is_an_empty_post_that_follows_no_redirect() -> None:
    seen: list[tuple[str, str, bytes]] = []

    async def answer(request: web.Request) -> web.Response:
        seen.append((request.method, request.path, await request.read()))
        raise web.HTTPFound("/elsewhere")

    async def main() -> int:
        app = web.Application()
        app.router.add_route("*", "/{path}", answer)
        async with TestServer(app) as server:
            return await radio_ok._call(str(server.make_url("/key")))

    assert asyncio.run(main()) == 302
    assert seen == [("POST", "/key", b"")]


def test_the_link_sits_beside_the_admin_file(tmp_path: Path) -> None:
    path = tmp_path / "s.toml"
    path.write_text(GOOD, encoding="utf-8")
    assert load_settings(path).radio_ok_file is None
    path.write_text(GOOD + ADMIN, encoding="utf-8")
    settings = load_settings(path)
    assert settings.admin is not None
    assert settings.radio_ok_file == settings.admin.admin_file.with_name("radio-ok-link.txt")
