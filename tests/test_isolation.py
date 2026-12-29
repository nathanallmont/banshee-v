"""Guest isolation (review finding 11): guests as their own user, in their own unit."""

from __future__ import annotations

import asyncio
import configparser
import os
import re
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import yaml  # type: ignore[import-untyped]
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from banshee_v import guest_config, guest_move, isolation, room_passwords
from banshee_v.web.app import home_only
from test_guest_config import DEPLOY, VALUES

GUEST_UID = 990
ME = (getattr(os, "getuid", int)(), getattr(os, "getgid", int)())
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes and links")


@pytest.fixture
def guests(monkeypatch: pytest.MonkeyPatch) -> None:
    """A host where the installer made the guest user."""
    monkeypatch.setattr(isolation, "guest_uid", lambda: GUEST_UID)


# AC1, AC5: on only where the installer set it up.
def test_isolation_is_on_only_with_the_guest_unit_and_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(isolation, "UNIT_TEMPLATE", tmp_path / "banshee-v-guest@.service")
    monkeypatch.setattr(isolation, "guest_uid", lambda: GUEST_UID)
    assert not isolation.enabled()
    (tmp_path / "banshee-v-guest@.service").write_text("")
    assert isolation.enabled()
    monkeypatch.setattr(isolation, "guest_uid", lambda: None)
    assert not isolation.enabled()


def test_each_guest_has_its_own_unit_and_files() -> None:
    assert isolation.unit("room") == "banshee-v-guest@room.service"
    assert isolation.guest_config("room") == isolation.GUESTS_DIR / "room.yaml"
    assert isolation.handed_config("room") == isolation.GUESTS_DIR / "room.next.yaml"
    assert isolation.storage("room") == isolation.GUESTS_DIR / "room"


# AC4: app changes saved by the guest come back to banshee-v's working copy.
def test_the_guests_own_copy_comes_back(tmp_path: Path) -> None:
    theirs, mine = tmp_path / "theirs.yaml", tmp_path / "mine.yaml"
    mine.write_text("old: 1\n")
    isolation.take_back(theirs, mine)  # Nothing of theirs yet: mine stays.
    assert mine.read_text() == "old: 1\n"
    theirs.write_text("app: changed\n")
    isolation.take_back(theirs, mine)
    assert mine.read_text() == "app: changed\n"


# The guest's copy never says where banshee-v's working copy keeps its files, even for a moment.
def test_the_guests_storage_folder_is_not_taken_back(tmp_path: Path) -> None:
    theirs, mine = tmp_path / "theirs.yaml", tmp_path / "mine.yaml"
    theirs.write_text(yaml.safe_dump({"storage": {"storage_dir": "/etc", "days": 3}, "http": 5}))
    isolation.take_back(theirs, mine)
    assert yaml.safe_load(mine.read_text()) == {"storage": {"days": 3}, "http": 5}
    theirs.write_text(yaml.safe_dump({"storage": "/etc"}))
    isolation.take_back(theirs, mine)
    assert yaml.safe_load(mine.read_text()) == {}


@pytest.mark.parametrize("text", ["a: [", "just words", "- a\n", ""])
def test_a_damaged_guest_config_leaves_the_working_copy_alone(tmp_path: Path, text: str) -> None:
    theirs, mine = tmp_path / "theirs.yaml", tmp_path / "mine.yaml"
    mine.write_text("old: 1\n")
    theirs.write_text(text)
    with pytest.raises(ValueError, match="is damaged"):
        isolation.take_back(theirs, mine)
    assert mine.read_text() == "old: 1\n"


def test_a_huge_guest_config_is_not_read(tmp_path: Path) -> None:
    theirs, mine = tmp_path / "theirs.yaml", tmp_path / "mine.yaml"
    theirs.write_text("a: " + "x" * isolation.MAX_CONFIG_BYTES)
    with pytest.raises(ValueError, match="too large"):
        isolation.take_back(theirs, mine)
    theirs.write_text("[" * 50_000)
    with pytest.raises(ValueError, match="is damaged"):
        isolation.take_back(theirs, mine)
    assert not mine.exists()


# A pipe with nobody writing would hold up every save banshee-v makes.
@POSIX
def test_a_pipe_left_by_a_guest_is_refused_at_once(tmp_path: Path) -> None:
    theirs = tmp_path / "theirs.yaml"
    os.mkfifo(theirs)  # type: ignore[attr-defined,unused-ignore]
    reading = threading.Thread(target=_refused, args=(theirs, tmp_path / "mine.yaml"), daemon=True)
    reading.start()
    reading.join(5)
    assert not reading.is_alive()


def _refused(theirs: Path, mine: Path) -> None:
    with pytest.raises(ValueError, match="not a plain file"):
        isolation.take_back(theirs, mine)


# AC2: a guest cannot make banshee-v read its own files through a link.
@POSIX
def test_a_link_left_by_a_guest_is_never_followed(tmp_path: Path) -> None:
    secret = tmp_path / "admin.json"
    secret.write_text('{"hash": "secret"}')
    theirs, mine = tmp_path / "theirs.yaml", tmp_path / "mine.yaml"
    theirs.symlink_to(secret)
    with pytest.raises(ValueError, match="not a plain file"):
        isolation.take_back(theirs, mine)
    assert not mine.exists()


@POSIX
def test_the_handed_over_config_is_readable_by_the_guests_group_only(tmp_path: Path) -> None:
    mine, handed = tmp_path / "mine.yaml", tmp_path / "room.next.yaml"
    mine.write_text("name: room\n")
    target = tmp_path / "admin.json"
    target.write_text("keep")
    handed.symlink_to(target)  # Left by a guest: replaced, never written through.
    isolation.hand_over(mine, handed)
    assert handed.read_text() == "name: room\n"
    assert not handed.is_symlink()
    assert target.read_text() == "keep"
    assert stat.S_IMODE(handed.stat().st_mode) == isolation.HANDED_MODE
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_banshee_v_gives_the_guest_its_own_storage_folder(tmp_path: Path) -> None:
    template = DEPLOY / "repeater.example.yaml.template"
    out, secrets = tmp_path / "relay.yaml", tmp_path / "relay.passwords.json"
    room_passwords.save(secrets, "adm", "gst")
    folder = tmp_path / "guests" / "relay"
    guest_config.prepare(template, out, VALUES, secrets, "repeater", storage=folder)
    assert yaml.safe_load(out.read_text("utf-8"))["storage"]["storage_dir"] == str(folder)
    guest_config.prepare(template, out, VALUES, secrets, "repeater", storage=folder / "x")
    assert yaml.safe_load(out.read_text("utf-8"))["storage"]["storage_dir"] == str(folder / "x")


# AC1: banshee-v starts the unit fresh, watches it, and stops it.
class Units:
    def __init__(self, restart: int = 0, active: tuple[int, ...] = (0, 0, 3)) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._restart = restart
        self._active = list(active)

    async def __call__(self, *args: str) -> int:
        self.calls.append(args)
        if args[0] == "restart":
            return self._restart
        if args[0] == "is-active":
            return self._active.pop(0) if self._active else 0
        return 0


async def staying() -> bool:
    return False


async def leaving() -> bool:
    return True


def test_a_guest_unit_that_stops_ends_its_role_and_is_stopped() -> None:
    units = Units()
    with pytest.raises(RuntimeError, match="stopped"):
        asyncio.run(isolation.run_unit("room", units, 0, staying))
    assert units.calls[0] == ("restart", "banshee-v-guest@room.service")
    assert units.calls[-1] == ("stop", "banshee-v-guest@room.service")


def test_a_guest_unit_that_will_not_start_ends_its_role() -> None:
    units = Units(restart=1)
    with pytest.raises(RuntimeError, match="did not start"):
        asyncio.run(isolation.run_unit("room", units, 0, staying))
    assert units.calls[-1] == ("stop", "banshee-v-guest@room.service")


@pytest.mark.parametrize("units", [Units(), Units(restart=1)])
def test_item29_a_guest_stopped_with_banshee_v_has_not_crashed(units: Units) -> None:
    async def body() -> None:
        task = asyncio.create_task(isolation.run_unit("room", units, 0, leaving))
        await asyncio.sleep(0.05)
        assert not task.done()  # It waits for banshee-v's own stop.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(body())
    assert units.calls[-1] == ("stop", "banshee-v-guest@room.service")


def test_item29_a_stop_that_never_comes_is_a_crash_after_all() -> None:
    with pytest.raises(RuntimeError, match="stopped"):
        asyncio.run(isolation.run_unit("room", Units(), 0, leaving, stop_wait_s=0.01))


@pytest.mark.parametrize(
    ("jobs", "ours"),
    [
        (b"7 banshee-v.service restart waiting\n", True),
        (b"7 banshee-v.service stop running\n", True),
        (b"7 banshee-v.service start running\n", False),
        (b"", False),
    ],
)
def test_item29_what_systemd_is_doing_with_banshee_v(
    jobs: bytes, ours: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Process:
        async def communicate(self) -> tuple[bytes, bytes]:
            return jobs, b""

    async def started(*_: object, **__: object) -> Process:
        return Process()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", started)
    assert asyncio.run(isolation.own_stop()) == ours


def test_stopping_the_role_stops_its_unit() -> None:
    units = Units(active=())

    async def body() -> None:
        task = asyncio.create_task(isolation.run_unit("room", units, poll_s=0.01))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(body())
    assert units.calls[-1] == ("stop", "banshee-v-guest@room.service")


# AC3: a guest on 127.0.0.1 is not the host.
TABLE = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"
    "   0: 0100007F:EA60 0100007F:1F90 01 00000000:00000000 00:00000000 00000000   990 0 1\n"
    "   1: 0100007F:EA61 0100007F:1F90 01 00000000:00000000 00:00000000 00000000  1000 0 2\n"
    "   2: 0100007F:1F90 0100007F:EA60 01 00000000:00000000 00:00000000 00000000   999 0 3\n"
)


def test_the_kernels_table_tells_who_holds_a_local_connection(tmp_path: Path) -> None:
    (tmp_path / "tcp").write_text(TABLE)
    tables = [tmp_path / "tcp", tmp_path / "missing"]
    assert isolation.socket_owner(0xEA60, 0x1F90, tables) == 990
    assert isolation.socket_owner(0xEA61, 0x1F90, tables) == 1000
    assert isolation.socket_owner(0xEA62, 0x1F90, tables) is None


@pytest.mark.usefixtures("guests")
def test_only_a_guests_own_connections_are_refused(tmp_path: Path) -> None:
    (tmp_path / "tcp").write_text(TABLE)
    tables = [tmp_path / "tcp"]
    ours = ("127.0.0.1", 0x1F90)
    assert isolation.from_guest(("127.0.0.1", 0xEA60), ours, tables)
    assert not isolation.from_guest(("127.0.0.1", 0xEA61), ours, tables)
    assert isolation.from_guest(("127.0.0.1", 0xEA62), ours, tables)  # Unknown: not trusted.
    assert isolation.from_guest(("::ffff:127.0.0.1", 0xEA60, 0, 0), ours, tables)
    assert not isolation.from_guest(("192.168.1.20", 0xEA60), ours, tables)


def test_without_a_guest_user_loopback_is_the_host_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(isolation, "guest_uid", lambda: None)
    assert not isolation.from_guest(("127.0.0.1", 1), ("127.0.0.1", 2))


def test_the_admin_screen_refuses_a_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    async def handler(request: web.Request) -> web.StreamResponse:
        return web.Response(text="ok")

    transport = Mock()
    transport.get_extra_info.return_value = ("127.0.0.1", 50000)
    request = make_mocked_request("GET", "/", transport=transport)
    monkeypatch.setattr(isolation, "from_guest", lambda peer, ours: True)
    assert asyncio.run(home_only(request, handler)).status == 403
    monkeypatch.setattr(isolation, "from_guest", lambda peer, ours: False)
    assert asyncio.run(home_only(request, handler)).status == 200


def test_the_companion_refuses_a_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    from banshee_v.companion_state import PersistentFrameServer

    server: Any = PersistentFrameServer.__new__(PersistentFrameServer)
    server._allow, server.port, server.current = frozenset(), 5000, None
    writer = Mock()
    writer.get_extra_info.return_value = ("127.0.0.1", 50000)
    monkeypatch.setattr(isolation, "from_guest", lambda peer, ours: True)
    asyncio.run(server._handle_client(Mock(), writer))
    writer.close.assert_called_once()
    assert server.current is None


# AC4: the installer moves each guest's database, once, to the guests' folder.
def _settings(tmp_path: Path, storage: Path) -> Path:
    config = tmp_path / "room.yaml"
    config.write_text(yaml.safe_dump({"storage": {"storage_dir": str(storage)}}))
    settings = tmp_path / "banshee-v.toml"
    settings.write_text(
        '[[roles]]\nname = "companion"\nkind = "companion"\n'
        f'[[roles]]\nname = "room"\nconfig_file = "{config.as_posix()}"\n'
    )
    return settings


def test_the_installer_moves_each_guests_database_once(tmp_path: Path) -> None:
    old, guests = tmp_path / "room", tmp_path / "guests"
    old.mkdir()
    (old / "room.db").write_text("messages")
    guests.mkdir()
    settings = _settings(tmp_path, old)
    assert guest_move.moves(settings, guests, tmp_path) == [(old, guests / "room")]
    for source, target in guest_move.moves(settings, guests, tmp_path):
        guest_move.move(source, target, *ME)
    assert (guests / "room" / "room.db").read_text() == "messages"
    assert not old.exists()
    assert guest_move.moves(settings, guests, tmp_path) == []  # Done: never again.


def test_the_installer_moves_only_folders_directly_inside_banshee_vs_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state, guests = tmp_path / "state", tmp_path / "guests"
    outside, deep = tmp_path / "keys", state / "a" / "b"
    for folder in (guests, outside, deep):
        folder.mkdir(parents=True)
    for folder in (outside, deep, state, state / "..", state / ".." / "keys"):
        assert guest_move.moves(_settings(tmp_path, folder), guests, state) == [], folder
        assert "left where it is" in capsys.readouterr().err


@POSIX
def test_the_installer_never_moves_through_a_link(tmp_path: Path) -> None:
    state, guests, outside = tmp_path / "state", tmp_path / "guests", tmp_path / "keys"
    for folder in (state, guests, outside):
        folder.mkdir()
    (state / "room").symlink_to(outside)
    assert guest_move.moves(_settings(tmp_path, state / "room"), guests, state) == []
    with pytest.raises(OSError):
        guest_move.move(state / "room", guests / "room", *ME)
    assert outside.is_dir() and not (guests / "room").exists()


@pytest.mark.parametrize("name", ["../../etc/x", "/etc/x", "..", ""])
def test_the_installer_refuses_a_role_name_that_is_a_path(tmp_path: Path, name: str) -> None:
    old, guests = tmp_path / "room", tmp_path / "guests"
    old.mkdir()
    settings = _settings(tmp_path, old)
    settings.write_text(settings.read_text().replace('name = "room"', f'name = "{name}"'))
    assert guest_move.moves(settings, guests, tmp_path) == []


@pytest.mark.parametrize("config", ["just words", "storage: 5", "storage: {storage_dir: [1]}"])
def test_an_odd_guest_config_does_not_stop_the_installer(tmp_path: Path, config: str) -> None:
    settings = _settings(tmp_path, tmp_path)
    (tmp_path / "room.yaml").write_text(config)
    assert guest_move.moves(settings, tmp_path / "guests", tmp_path) == []


@POSIX
def test_only_the_folders_own_files_change_hands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, target = tmp_path / "room", tmp_path / "secret"
    (old / "sub").mkdir(parents=True)
    target.write_text("keep")
    (old / "room.db").write_text("messages")
    (old / "sub" / "link").symlink_to(target)
    changed: dict[str, bool] = {}

    def chown(name: str, uid: int, gid: int, *, dir_fd: int, follow_symlinks: bool) -> None:
        changed[name] = follow_symlinks

    monkeypatch.setattr(os, "chown", chown)
    guest_move.move(old, tmp_path / "new", *ME)
    assert changed == {"room.db": False, "sub": False, "link": False}
    changed.clear()
    monkeypatch.setattr(guest_move, "_owner", lambda info: info.st_ino)  # All strangers' files.
    guest_move.move(tmp_path / "new", tmp_path / "newer", *ME)
    assert changed == {}


def test_the_installer_asks_whether_anything_needs_moving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guest_move, "GUESTS_DIR", tmp_path / "guests")
    monkeypatch.setattr(guest_move, "STATE_DIR", tmp_path)
    settings = _settings(tmp_path, tmp_path / "room")
    assert guest_move.main(["--needed", str(settings)]) == 1
    (tmp_path / "room").mkdir()
    assert guest_move.main(["--needed", str(settings)]) == 0
    assert guest_move.main(["--needed", str(tmp_path / "missing.toml")]) == 1


# AC6, AC7: the units and the polkit rule as installed.
def _unit(name: str) -> configparser.RawConfigParser:
    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment]
    parser.read_string((DEPLOY / name).read_text("utf-8"))
    return parser


HARDENED = {
    "NoNewPrivileges": "yes",
    "ProtectSystem": "strict",
    "ProtectHome": "yes",
    "PrivateTmp": "yes",
    "CapabilityBoundingSet": "",
    "ProtectKernelTunables": "yes",
    "ProtectKernelModules": "yes",
    "ProtectKernelLogs": "yes",
    "ProtectControlGroups": "yes",
    "ProtectClock": "yes",
    "ProtectHostname": "yes",
    "RestrictNamespaces": "yes",
    "RestrictSUIDSGID": "yes",
    "LockPersonality": "yes",
    "SystemCallArchitectures": "native",
    "SystemCallFilter": "@system-service",
}


@pytest.mark.parametrize("name", ["banshee-v.service", "banshee-v-guest@.service"])
def test_both_units_are_hardened(name: str) -> None:
    service = _unit(name)["Service"]
    for key, value in HARDENED.items():
        assert service.get(key) == value, key


def test_the_guest_unit_runs_as_the_guest_from_its_own_folder_only() -> None:
    service = _unit("banshee-v-guest@.service")["Service"]
    assert service["User"] == isolation.GUEST_USER
    assert service["ReadWritePaths"] == str(isolation.GUESTS_DIR.as_posix())
    assert "/etc/banshee-v" in service["InaccessiblePaths"]
    assert "/var/lib/banshee-v-guests/%i.next.yaml" in service["ExecStartPre"]
    assert "--config /var/lib/banshee-v-guests/%i.yaml" in service["ExecStart"]
    assert _unit("banshee-v-guest@.service")["Unit"]["PartOf"] == "banshee-v.service"


def test_polkit_allows_banshee_v_its_guest_units_and_nothing_else() -> None:
    rule = (DEPLOY / "banshee-v.polkit.rules").read_text("utf-8")
    pattern = re.search(r"/(\^banshee-v-guest@.*?\$)/", rule)
    assert pattern is not None
    unit = re.compile(pattern.group(1).replace("\\.", r"\."))
    assert unit.match("banshee-v-guest@room.service")
    assert unit.match("banshee-v-guest@banshee-repeater.service")
    for other in ["banshee-v.service", "ssh.service", "banshee-v-guest@a.service.d", "x@y.service"]:
        assert not unit.match(other)
    assert 'subject.user == "banshee-v"' in rule
    assert '["start", "stop", "restart"]' in rule


def test_the_installer_sets_up_isolation() -> None:
    script = (DEPLOY / "install.sh").read_text("utf-8")
    for step in [
        "command -v pkcheck",
        "useradd --system --user-group",
        "install -d -m 2770 -o banshee-v-guest -g banshee-v-guest /var/lib/banshee-v-guests",
        "/etc/polkit-1/rules.d/50-banshee-v.rules",
        "banshee_v.guest_move --needed",
    ]:
        assert step in script, step


def test_the_installer_finds_a_config_named_beside_the_settings(tmp_path: Path) -> None:
    old = tmp_path / "room"
    old.mkdir()
    settings = _settings(tmp_path, old)
    text = settings.read_text()
    settings.write_text(text.replace((tmp_path / "room.yaml").as_posix(), "room.yaml"))
    guests = tmp_path / "guests"
    assert guest_move.moves(settings, guests, tmp_path) == [(old, guests / "room")]


# Without -I, Python runs what it finds in the folder the installer was started from.
@pytest.mark.parametrize("name", ["install.sh", "install-guest.sh"])
def test_the_installer_never_runs_python_from_the_current_folder(name: str) -> None:
    for line in (DEPLOY / name).read_text("utf-8").splitlines():
        for call in re.findall(r"python3?\"? +(-\S+)", line.split("#")[0]):
            assert call == "-I", line


def test_every_package_the_installer_fetches_is_checked() -> None:
    for name in ("deploy/guest.lock", "deploy/build.lock"):
        text = (DEPLOY.parent / name).read_text("utf-8").replace("\\\n", "")
        for line in text.splitlines():
            if line and not line.startswith(("#", "openhop_repeater @")):
                assert "--hash=sha256:" in line, line
    for name in ("install.sh", "install-guest.sh"):
        for line in (DEPLOY / name).read_text("utf-8").splitlines():
            if "/pip" in line and " install " in line:
                assert "--require-hashes" in line or "--no-build-isolation" in line, line


# Root follows links that banshee-v could leave in its own folders, so it never writes there.
@pytest.mark.parametrize("name", ["install.sh", "install-guest.sh"])
def test_the_installer_writes_in_banshee_vs_folders_only_as_banshee_v(name: str) -> None:
    for line in (DEPLOY / name).read_text("utf-8").splitlines():
        if re.search(r"(/etc/banshee-v/|\$dest|guest_install)", line) and re.search(
            r"\b(install -|cat |python)", line
        ):
            assert re.search(r"runuser|as_owner|guest_move", line), line


@pytest.mark.skipif(sys.platform == "win32", reason="the installer is for Linux")
@pytest.mark.parametrize(
    ("known", "rule"),
    [
        ("ID_SERIAL_SHORT=S1\nID_PATH=P1", 'ENV{ID_SERIAL_SHORT}=="S1"'),
        ("ID_PATH=P1", 'ENV{ID_PATH}=="P1"'),
    ],
)
def test_the_installer_knows_a_modem_with_or_without_a_serial_number(
    tmp_path: Path, known: str, rule: str
) -> None:
    script = (DEPLOY / "install.sh").read_text("utf-8")
    part = script[script.index('if [ -n "$device" ]') :]
    part = part.replace("/etc/udev/rules.d/99-banshee-v.rules", str(tmp_path / "rules"))
    pretend = (
        "set -euo pipefail\ndevice=/dev/null\n"
        "udevadm() { [ $1 != info ] || printf 'ID_VENDOR_ID=1a86\\nID_MODEL_ID=7523\\n"
        + known.replace("\n", "\\n")
        + "\\n'; }\n"
    )
    subprocess.run(["bash", "-c", pretend + part], check=True)  # noqa: S603, S607
    assert rule in (tmp_path / "rules").read_text("utf-8")
