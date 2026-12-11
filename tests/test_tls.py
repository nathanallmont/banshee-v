"""Console security AC8: the admin screen over HTTPS, with plain HTTP sent there."""

from __future__ import annotations

import asyncio
import shutil
import ssl
import stat
import sys
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from banshee_v import tls
from banshee_v.settings import AdminSettings
from banshee_v.web.server import start_admin
from test_virtual_modem import free_port
from test_web_console import ADMIN, settings_file

needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")


@needs_openssl
def test_the_certificate_is_made_once_and_kept(tmp_path: Path) -> None:
    cert, key = tmp_path / "console-cert.pem", tmp_path / "console-key.pem"
    first = tls.ensure_certificate(cert, key)
    assert cert.exists() and key.exists()
    if sys.platform != "win32":
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert tls.ensure_certificate(cert, key) == first  # Kept, not renewed each start.
    assert len(first) == 95 and first.count(":") == 31  # SHA-256, as browsers show it.
    context = tls.server_context(cert, key)
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


@needs_openssl
def test_a_damaged_certificate_is_refused_not_replaced(tmp_path: Path) -> None:
    cert, key = tmp_path / "console-cert.pem", tmp_path / "console-key.pem"
    cert.write_text("not a certificate", "utf-8")
    key.write_text("not a key", "utf-8")
    with pytest.raises(tls.CertificateError):
        tls.ensure_certificate(cert, key)
    assert cert.read_text("utf-8") == "not a certificate"


def test_the_https_port_defaults_to_8443_and_must_differ(tmp_path: Path) -> None:
    from banshee_v.settings import load_settings

    admin = load_settings(settings_file(tmp_path)).admin
    assert admin is not None and admin.https_port == 8443
    with pytest.raises(ValueError, match=r"admin\.https_port"):
        load_settings(settings_file(tmp_path, ADMIN + "https_port = 8080\n"))


@needs_openssl
def test_the_console_is_served_over_https_and_http_is_sent_there(tmp_path: Path) -> None:
    http_port, https_port = free_port(), free_port()
    admin = AdminSettings("127.0.0.1", http_port, tmp_path / "admin.json", https_port)

    async def body() -> None:
        console: Any = None
        runners = await start_admin(admin, console)
        assert runners
        insecure = ssl.create_default_context()
        insecure.check_hostname, insecure.verify_mode = False, ssl.CERT_NONE
        try:
            async with aiohttp.ClientSession() as client:
                plain = await client.get(
                    f"http://127.0.0.1:{http_port}/sign-in?x=1", allow_redirects=False
                )
                assert plain.status == 308
                assert plain.headers["Location"] == f"https://127.0.0.1:{https_port}/sign-in?x=1"
                page = await client.get(
                    f"https://127.0.0.1:{https_port}/setup", ssl=insecure, allow_redirects=False
                )
                assert page.status == 200
                assert "Strict-Transport-Security" in page.headers
                cookie = page.headers.getall("Set-Cookie")
                assert cookie and all("Secure" in c for c in cookie)
        finally:
            for runner in runners:
                await runner.cleanup()

    asyncio.run(body())
