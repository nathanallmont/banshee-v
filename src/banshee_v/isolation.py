"""Room servers and repeaters as their own user (guest isolation AC1 to AC5, review finding 11).

A guest runs openhop_repeater, which parses packets from anyone on the mesh. On a host set up by
deploy/install.sh it runs as `banshee-v-guest` in its own systemd unit, so a fault in it cannot
read banshee-v's keys, settings or admin password. banshee-v keeps its working copy of each
guest's config in its own state folder; before each start it takes back the guest's copy (changes
made from the MeshCore app), refreshes it, and hands the result over as `<role>.next.yaml`, which
the unit installs as the guest's own file. Nothing in the guests' folder is ever followed through
a link or written in place by banshee-v.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import logging
import os
import stat
import tempfile
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

log = logging.getLogger(__name__)

GUEST_USER = "banshee-v-guest"
GUESTS_DIR = Path("/var/lib/banshee-v-guests")
UNIT_TEMPLATE = Path("/etc/systemd/system/banshee-v-guest@.service")
MAX_CONFIG_BYTES = 256 * 1024  # A guest's config is a few kB; reading one holds up other saves.
HANDED_MODE = 0o640  # The guest reads it through its group; nobody else.
POLL_S = 2.0
OUR_UNIT = "banshee-v.service"
STOP_WAIT_S = 120.0  # Longer than systemd gives a unit to stop.
TCP_TABLES = (Path("/proc/net/tcp"), Path("/proc/net/tcp6"))

Systemctl = Callable[..., Awaitable[int]]
Stopping = Callable[[], Awaitable[bool]]


@functools.cache
def guest_uid() -> int | None:
    """The guest user's id, or None where there is none (development, CI, other systems)."""
    try:
        import pwd
    except ImportError:
        return None
    try:
        uid: int = getattr(pwd, "getpwnam")(GUEST_USER).pw_uid  # noqa: B009 (POSIX only)
    except KeyError:
        return None
    return uid


def enabled() -> bool:
    """AC1/AC5: guests run as their own user only where the installer set that up."""
    return UNIT_TEMPLATE.exists() and guest_uid() is not None


@functools.cache
def warn_shared() -> None:
    """AC5: said once, so the owner knows guests share banshee-v's user on this host."""
    log.warning(
        "room servers and repeaters run as banshee-v's own user here; install with "
        "deploy/install.sh to run them as %s",
        GUEST_USER,
    )


def unit(name: str) -> str:
    return f"banshee-v-guest@{name}.service"


def guest_config(name: str) -> Path:
    return GUESTS_DIR / f"{name}.yaml"


def handed_config(name: str) -> Path:
    return GUESTS_DIR / f"{name}.next.yaml"


def storage(name: str) -> Path:
    return GUESTS_DIR / name


def take_back(theirs: Path, mine: Path) -> None:
    """The guest's own config, as it last saved it, becomes banshee-v's working copy.

    Never through a link: a guest could point one at banshee-v's own files. Its storage folder is
    left out: that is banshee-v's to set. Missing is fine (a new role, or the first start since
    isolation): the working copy stays as it is.
    """
    try:
        # Without O_NONBLOCK, opening a pipe would wait for a writer for ever.
        flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(theirs, os.O_RDONLY | flags)
    except FileNotFoundError:
        return
    except OSError as err:
        raise ValueError(f"{theirs} is not a plain file; not read") from err
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError(f"{theirs} is not a plain file; not read")
        raw = handle.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError(f"{theirs} is too large; delete it to go back to {mine}")
    try:
        config = yaml.safe_load(raw.decode("utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError, RecursionError):
        config = None
    if not isinstance(config, dict):
        raise ValueError(f"{theirs} is damaged; delete it to go back to {mine}")
    if isinstance(config.get("storage"), dict):
        config["storage"].pop("storage_dir", None)
    else:
        config.pop("storage", None)
    from banshee_v.files import write_atomic

    write_atomic(mine, yaml.safe_dump(config, allow_unicode=True, sort_keys=False))


def hand_over(mine: Path, handed: Path) -> None:
    """Banshee-v's refreshed copy, for the guest unit to install as the guest's own file.

    Written to a new randomly named file and swapped in, so nothing a guest left in its folder
    (a link, say) is ever written through.
    """
    text = mine.read_text("utf-8")
    fd, temporary = tempfile.mkstemp(dir=handed.parent, prefix=f".{handed.name}.")
    try:
        getattr(os, "fchmod", lambda _fd, _mode: None)(fd, HANDED_MODE)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, handed)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


async def systemctl(*args: str) -> int:
    """systemctl's exit code; the polkit rule allows banshee-v only its guests' units."""
    process = await asyncio.create_subprocess_exec(
        "systemctl",
        "--no-ask-password",
        *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await process.communicate()
    if process.returncode and args[0] != "is-active":
        log.error("systemctl %s: %s", " ".join(args), err.decode(errors="replace").strip())
    return process.returncode or 0


async def own_stop() -> bool:
    """Item 29 AC3: whether systemd is stopping or restarting banshee-v itself."""
    process = await asyncio.create_subprocess_exec(
        "systemctl",
        "list-jobs",
        "--no-legend",
        "--plain",
        OUR_UNIT,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await process.communicate()
    fields = out.decode(errors="replace").split()  # Job, unit, type, state.
    return len(fields) > 2 and fields[2] in ("stop", "restart")


async def run_unit(
    name: str,
    run: Systemctl = systemctl,
    poll_s: float = POLL_S,
    stopping: Stopping = own_stop,
    stop_wait_s: float = STOP_WAIT_S,
) -> None:
    """Start the guest's unit fresh; return only by raising when it stops; stop it when done.

    systemd stops the guests' units just before banshee-v's own, so a guest gone then has not
    crashed: banshee-v's own stop, which ends this, is on its way.
    """
    service = unit(name)
    try:
        if await run("restart", service):
            raise RuntimeError(f"guest unit {service} did not start")
        while not await run("is-active", "--quiet", service):
            await asyncio.sleep(poll_s)
        raise RuntimeError(f"guest unit {service} stopped")
    except RuntimeError:
        if await stopping():
            await asyncio.sleep(stop_wait_s)
        raise
    finally:
        await run("stop", service)


def socket_owner(peer_port: int, our_port: int, tables: Iterable[Path] = TCP_TABLES) -> int | None:
    """The user id holding a local TCP connection to our port, from the kernel's table."""
    for table in tables:
        try:
            lines = table.read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) < 8:
                continue
            try:
                local = int(fields[1].rsplit(":", 1)[1], 16)
                remote = int(fields[2].rsplit(":", 1)[1], 16)
                uid = int(fields[7])
            except (IndexError, ValueError):
                continue
            if local == peer_port and remote == our_port:
                return uid
    return None


def from_guest(peer: Any, ours: Any, tables: Iterable[Path] = TCP_TABLES) -> bool:
    """AC3: True for a connection from 127.0.0.1 that a guest made (or one that cannot be told
    apart while guests run as their own user), so it is not trusted as the host."""
    uid = guest_uid()
    if uid is None or not peer:
        return False
    try:
        ip = ipaddress.ip_address(str(peer[0]).split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if not ip.is_loopback:
        return False
    if not ours:
        return True
    owner = socket_owner(int(peer[1]), int(ours[1]), tables)
    return owner is None or owner == uid
