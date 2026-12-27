"""The admin screen's own certificate (console security AC8).

Made once on the host with openssl, the first time the screen starts, and kept: browsers warn
about a certificate nobody vouches for, so it must stay the same for the warning to be accepted
once. Its SHA-256 fingerprint is logged at each start, to compare with the browser's.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import ssl
import subprocess
from pathlib import Path

DAYS = 3650  # Ten years: renewing would bring the browser's warning back.


class CertificateError(Exception):
    """The certificate could not be made or read; the message says why."""


def _names() -> str:
    host = socket.gethostname()
    names = {f"DNS:{host}", f"DNS:{host}.local", "DNS:localhost", "IP:127.0.0.1"}
    return ",".join(sorted(names))


def _make(cert: Path, key: Path, subject: str, names: str | None) -> None:
    openssl = shutil.which("openssl")
    if openssl is None:
        raise CertificateError("openssl is needed to make the admin screen's certificate")
    cert.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary_key = key.with_name(f".{key.name}.tmp")
    temporary_cert = cert.with_name(f".{cert.name}.tmp")
    command = [
        openssl,
        "req",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-days",
        str(DAYS),
        "-subj",
        f"/CN={subject}",
        *([] if names is None else ["-addext", f"subjectAltName={names}"]),
        "-keyout",
        str(temporary_key),
        "-out",
        str(temporary_cert),
    ]
    old = os.umask(0o077)
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    finally:
        os.umask(old)
    if done.returncode != 0:
        temporary_key.unlink(missing_ok=True)
        temporary_cert.unlink(missing_ok=True)
        raise CertificateError(f"openssl could not make a certificate: {done.stderr.strip()}")
    os.chmod(temporary_key, 0o600)
    os.replace(temporary_key, key)
    os.replace(temporary_cert, cert)


def fingerprint(cert: Path) -> str:
    """The certificate's SHA-256 fingerprint as browsers show it: AB:CD:..."""
    try:
        der = ssl.PEM_cert_to_DER_cert(cert.read_text("ascii"))
    except (OSError, ValueError) as err:
        raise CertificateError(f"{cert} is not a certificate: {err}") from None
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def ensure_certificate(
    cert: Path,
    key: Path,
    *,
    subject: str = "banshee-v admin screen",
    names: str | None = "",
) -> str:
    """Make the certificate if neither file exists; its fingerprint. A damaged one is refused,
    never replaced, so a browser that accepted it is not met by a new one unasked. names: this
    computer's unless given; None leaves them out, for a certificate strangers can see."""
    if not cert.exists() and not key.exists():
        _make(cert, key, subject, _names() if names == "" else names)
    elif not (cert.exists() and key.exists()):
        raise CertificateError(f"{cert.name} and {key.name} must both be there, or neither")
    server_context(cert, key)  # Refuses a damaged pair now, not on the first visit.
    return fingerprint(cert)


def server_context(cert: Path, key: Path) -> ssl.SSLContext:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(cert, key)
    except (OSError, ssl.SSLError) as err:
        raise CertificateError(f"the certificate {cert.name} cannot be used: {err}") from None
    return context
