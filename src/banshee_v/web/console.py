"""What the console shows and does: one snapshot of the service, and role control (AC8, AC9)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

from banshee_v.bots import Bots
from banshee_v.classes import NAMES, Class
from banshee_v.connections import Connections
from banshee_v.data_link import FILE_PART, DataLink
from banshee_v.file_codec import MAX_FILE_BYTES, PIECE_ROOM, FileError
from banshee_v.file_share import FileShare
from banshee_v.marker import MARKED_NODES
from banshee_v.repeater_checks import CheckRefusedError, RepeaterChecks, signal_levels
from banshee_v.reports import Reports
from banshee_v.roles_off import RolesOff
from banshee_v.savings import DAY_S, HOUR_S
from banshee_v.settings import Settings
from banshee_v.site_link import SiteLink
from banshee_v.switch import TxResult

if TYPE_CHECKING:
    from banshee_v.control import Control
    from banshee_v.echoes import EchoTracker
    from banshee_v.monitor import Monitor


Split = Callable[..., dict[Class, float]]


def _no_split(role: str | None = None) -> dict[Class, float]:
    return {}


def _none_avoided(_window_s: float) -> int:
    return 0


def _no_listen() -> dict[str, Any] | None:
    return None


def _named(split: dict[Class, float]) -> dict[str, float]:
    """Item 17 AC7: seconds per class, by name, in the order Urgent, Chat, Bulk."""
    return {NAMES[k]: round(split.get(k, 0.0), 2) for k in sorted(NAMES)}


class Manager(Protocol):
    async def start(self, name: str) -> None: ...
    async def stop(self, name: str) -> None: ...
    async def restart(self, name: str) -> None: ...
    def health(self) -> dict[str, dict[str, Any]]: ...
    def adverts(self, name: str) -> bool: ...
    async def advert(self, name: str, flood: bool) -> None: ...
    async def send_check(self, packet: bytes) -> TxResult | None: ...

    advert_sent: dict[str, float]


ACTIONS = ("start", "stop", "restart")
ROUTES = ("zero-hop", "flood")


class Console:
    """The service as the screen sees it: figures only, never a key, token or password (AC6)."""

    def __init__(
        self,
        manager: Manager | None,
        settings: Settings,
        *,
        airtime_used_s: Callable[[], float],
        airtime_by_class: Split = _no_split,
        listen_stats: Callable[[], dict[str, Any] | None] = _no_listen,
        floods_avoided: Callable[[float], int] = _none_avoided,
        control: Control | None = None,
        echoes: EchoTracker | None = None,
        checks: RepeaterChecks | None = None,
        data: DataLink | None = None,
        link: SiteLink | None = None,
    ) -> None:
        self._manager = manager
        self.echoes = echoes
        self.checks = checks or RepeaterChecks()
        self.checks.contact_name = self._contact_name
        self._settings = settings
        self._airtime_used_s = airtime_used_s
        self._airtime_by_class = airtime_by_class
        self._listen_stats = listen_stats
        self._floods_avoided = floods_avoided
        self.control = control
        self.bots = Bots(control, self.act) if control is not None else None
        # Item 26: kept, like the checks, across radio restarts.
        self.data = data or DataLink.for_settings(lambda: self.settings)
        self._reports = Reports()
        self.data.on_message(self._reports.heard)
        self.link = link  # Item 22: another banshee-v site.
        self.files = FileShare(self.data)  # Item 21.
        self.data.on_message(self.files.heard, self._sends_files)
        self.monitor: Monitor | None = None  # Item 24: alerts, history and this computer.
        self.roles_off = RolesOff()  # Kept across restarts; the service gives it its file.
        self.modem = "starting"  # Set by the service's health loop.
        self.no_amplifier = False  # The radio has said it has no receive amplifier.

    def attach(
        self,
        manager: Manager,
        settings: Settings,
        airtime_used_s: Callable[[], float],
        airtime_by_class: Split = _no_split,
        listen_stats: Callable[[], dict[str, Any] | None] = _no_listen,
        floods_avoided: Callable[[float], int] = _none_avoided,
    ) -> None:
        """Called by the service each time the radio (re)starts."""
        self._manager, self._settings, self._airtime_used_s = manager, settings, airtime_used_s
        self._airtime_by_class = airtime_by_class
        self._listen_stats = listen_stats
        self._floods_avoided = floods_avoided

    def detach(self) -> None:
        """The radio is stopping: nothing here may start a role on it again."""
        self._manager = None

    def _split(self, role: str | None = None) -> dict[str, float]:
        try:
            return _named(self._airtime_by_class(role))
        except KeyError:  # A role just added, before the budget has its share.
            return _named({})

    @property
    def settings(self) -> Settings:
        """The saved settings: the control's once a change is made, else those started with."""
        return self.control.settings if self.control is not None else self._settings

    def role_names(self) -> list[str]:
        return [role.name for role in self.settings.roles]

    def _manager_now(self) -> Manager:
        if self._manager is None:
            raise KeyError("the radio has not started")
        return self._manager

    def _client(self, name: str) -> str | None:
        role = getattr(self._manager, "role", lambda _: None)(name)
        client: str | None = getattr(role, "client", lambda: None)()
        return client

    def _connections(self, name: str) -> dict[str, Any] | None:
        """Item 14: a companion's refused addresses, and two apps pushing each other off."""
        role = getattr(self._manager, "role", lambda _: None)(name)
        held: Connections | None = getattr(role, "connections", None)
        if held is None:
            return None
        refused = [{**row, "last": _clock_time(row["last"])} for row in held.refused()]
        return {"refused": refused, "swapping": held.swapping()}

    def _contact_name(self, key: str) -> str | None:
        """Item 30 AC14: a node's name from the first of our roles that has it as a contact."""
        role_of = getattr(self._manager, "role", lambda _: None)
        roles = (role_of(name) for name in self.role_names())
        names = (getattr(role, "contact_name", lambda _: None)(key) for role in roles)
        return next((name for name in names if name), None)

    def reports(self) -> list[dict[str, Any]]:
        """Item 20 AC10: the last compact message from each sender."""
        held = self.data.channels
        return self._reports.snapshot({held.key(n): n for n in held.names()}, self._nodes_known)

    def _nodes_known(self) -> dict[str, str]:
        role_of = getattr(self._manager, "role", lambda _: None)
        known: dict[str, str] = {}
        for name in self.role_names():
            known |= getattr(role_of(name), "nodes_known", dict)()
        return known

    def node_name(self, name: str) -> str:
        """A role as people know it: its node's name, else its own."""
        spec = next((r for r in self.settings.roles if r.name == name), None)
        return (self._node_name(name, spec.node_name) if spec is not None else "") or name

    def _node_name(self, name: str, saved: str) -> str:
        role = getattr(self._manager, "role", lambda _: None)(name)
        shown: str = getattr(role, "shown_name", lambda: saved)()
        return shown

    def _app(self, name: str) -> dict[str, Any] | None:
        """Item 27 AC8: an app's connection and last activity; None for other roles."""
        role = getattr(self._manager, "role", lambda _: None)(name)
        activity: dict[str, Any] | None = getattr(role, "activity", lambda: None)()
        if activity is None:
            return None
        return {**activity, "last_active": _clock_time(activity["last_active"])}

    def _bot(self, name: str) -> dict[str, Any] | None:
        """Item 41: a bot's counts for today, and why it stopped; None for other roles."""
        role = getattr(self._manager, "role", lambda _: None)(name)
        status: dict[str, Any] | None = getattr(role, "bot_status", lambda: None)()
        return status and {**status, "last_ran": _clock_time(status["last_ran"])}

    def _path_hash(self, name: str) -> int | None:
        role = getattr(self._manager, "role", lambda _: None)(name)
        size: int | None = getattr(role, "path_hash_size", lambda: None)()
        return size

    def _relays(self, window_s: float = HOUR_S) -> dict[str, Any]:
        """Item 18 AC8: floods avoided and relays skipped (None with no repeater)."""
        find = getattr(self._manager, "role", lambda _: None)
        skips = [
            found
            for name in self.role_names()
            if (found := getattr(find(name), "relays_skipped", lambda _: None)(window_s))
            is not None
        ]
        total = {k: sum(s[k] for s in skips) for k in ("hop_limit", "already_relayed")}
        return {
            "floods_avoided": self._floods_avoided(window_s),
            "skipped": total if skips else None,
        }

    def _savings(self) -> dict[str, Any]:
        """What the layer's features saved, this hour and in 24 (or since the radio started)."""
        listen = self._listen_stats() or {}
        found = {}
        for name, window_s, busy in (("hour", HOUR_S, "busy"), ("day", DAY_S, "busy_day")):
            relays = self._relays(window_s)
            skipped = relays["skipped"]
            found[name] = {
                **self.data.savings.snapshot(window_s),
                "floods_avoided": relays["floods_avoided"],
                "relays_skipped": None if skipped is None else sum(skipped.values()),
                "busy": listen.get(busy, 0),
            }
        return found

    def _location(self, name: str) -> list[float] | None:
        spec = next((r for r in self.settings.roles if r.name == name), None)
        if spec is not None and spec.kind == "guest":
            where = spec.location if spec.location != (0.0, 0.0) else None
        else:
            role = getattr(self._manager, "role", lambda _: None)(name)
            where = getattr(role, "location", lambda: None)()
        return list(where) if where else None

    def snapshot(self) -> dict[str, Any]:
        manager = self._manager
        health = manager.health() if manager is not None else {}
        settings = self.settings
        roles = []
        for role in settings.roles:
            figures = health.get(role.name, {})
            roles.append(
                {
                    "name": role.name,
                    "kind": role.kind,
                    "send_rule": role.send_rule,
                    "node_name": self._node_name(role.name, role.node_name),
                    "port": role.port,
                    "share": role.share,
                    "state": figures.get("state", "stopped"),
                    "packets_in": figures.get("packets_in", 0),
                    "packets_out": figures.get("packets_out", 0),
                    "airtime_s": round(figures.get("airtime_s", 0.0), 2),
                    "airtime_share_s": round(role.share * settings.window_s, 2),
                    "airtime_by_class": self._split(role.name),
                    # Item 24 AC4.
                    "refused_hour": self.monitor.refused_hour(role.name) if self.monitor else None,
                    "stale": bool(figures.get("stale", False)),
                    "advert_interval_hours": role.advert_interval_hours,
                    "max_hops": role.max_hops,
                    "location": self._location(role.name),
                    "phone_access": role.bind != "127.0.0.1",
                    "bind": role.bind,
                    "allow": list(role.allow),
                    "client": self._client(role.name),
                    "connections": self._connections(role.name),
                    "app": self._app(role.name),
                    "bot": self._bot(role.name),
                    "data_channels": list(role.data_channels),
                    "path_hash_bytes": self._path_hash(role.name),
                    "echoes": self.echoes.snapshot(role.name) if self.echoes else None,
                    "adverts": bool(manager and role.name in health and manager.adverts(role.name)),
                    "advert_at": _clock_time(
                        manager.advert_sent.get(role.name) if manager is not None else None
                    ),
                }
            )
        sent = manager.advert_sent.values() if manager is not None else ()
        return {
            "modem": self.modem,
            "last_advert": _clock_time(max(sent, default=None)),
            "frequency_hz": settings.frequency_hz,
            "tx_power_dbm": settings.tx_power_dbm,
            "preset": settings.preset,
            "bandwidth_hz": settings.lora.bandwidth_hz,
            "spreading_factor": settings.lora.spreading_factor,
            "coding_rate": settings.lora.coding_rate,
            "receive_amplifier": settings.receive_amplifier,
            "no_amplifier": self.no_amplifier,
            "airtime_used_s": round(self._airtime_used_s(), 2),
            "airtime_limit_s": round(settings.total_fraction * settings.window_s, 2),
            "airtime_window_s": settings.window_s,
            "airtime_by_class": self._split(),
            "airtime_limits": {
                "bulk": settings.bulk_ceiling,
                "chat": settings.chat_ceiling,
                "node_part": settings.node_part,
            },
            # Item 25 AC5: this hour's listening before sends; None before the radio starts.
            "listen": self._listen_stats(),
            "relays": self._relays(),
            "savings": self._savings(),
            "checks": self.checks.snapshot(),
            "tagged": MARKED_NODES.snapshot(self.data.own_keys(), self._contact_name),
            "signal_levels": signal_levels(settings.lora.spreading_factor),
            "data": {**self.data.snapshot(), "reports": self.reports()},
            "files": self._files(),
            "link": self.link.snapshot() if self.link is not None else None,
            "roles": roles,
            "alerts": self.monitor.snapshot() if self.monitor is not None else None,
            "host": self.monitor.host_now() if self.monitor is not None else None,
        }

    def _sends_files(self, name: str) -> bool:
        return any(role.name == name and role.kind == "companion" for role in self.settings.roles)

    def file_nodes(self) -> list[str]:
        """Item 21: the companions on the air now; files go in one's share, never an app's."""
        health = self._manager.health() if self._manager is not None else {}
        running = {name for name, role in health.items() if role.get("state") == "running"}
        roles = self.settings.roles
        return [role.name for role in roles if role.kind == "companion" and role.name in running]

    def _files(self) -> dict[str, Any]:
        """The files, and what the screen needs to say how long one would take."""
        window_s, shares = self.settings.window_s, self.settings.shares
        return {
            "list": self.files.snapshot(),
            "max_bytes": MAX_FILE_BYTES,
            "piece_bytes": PIECE_ROOM,
            "piece_s": round(self.data.airtime_for(PIECE_ROOM + 10), 3),
            "window_s": window_s,
            "allowance_s": {
                name: round(shares[name] * window_s * FILE_PART, 2)
                for name in self.file_nodes()
                if name in shares
            },
        }

    def offer_file(self, node: str, channel: str, name: str, data: bytes) -> None:
        if node not in self.file_nodes():
            raise FileError("that companion is not running")
        self.files.offer(node, channel, name, data)

    def get_file(self, ref: str) -> None:
        nodes = self.file_nodes()
        if not nodes:
            raise FileError("it needs a companion that is running")
        self.files.get(ref, nodes[0])

    async def act(self, name: str, action: str) -> None:
        """Start, stop or restart one role; KeyError for an unknown role or action."""
        if action not in ACTIONS or name not in self.role_names():
            raise KeyError(name)
        manager = self._manager_now()
        # Noted first, so a start of all roles now under way leaves it as asked.
        await self.roles_off.note(name, off=action == "stop")
        await getattr(manager, action)(name)

    async def advert(self, name: str, route: str) -> None:
        """AC13: zero-hop or flood; KeyError if unknown, AdvertRefusedError with the reason."""
        if route not in ROUTES or name not in self.role_names():
            raise KeyError(name)
        await self._manager_now().advert(name, route == "flood")

    async def find_repeaters(self) -> None:
        """Item 30 AC1: CheckRefusedError with the reason if the request did not go."""
        await self.checks.find(self._send_check())

    async def check_signal(self, key: str) -> None:
        """Item 30 AC2: CheckRefusedError with the reason if the trace did not go."""
        await self.checks.check(key, self._send_check())

    def _send_check(self) -> Callable[[bytes], Awaitable[TxResult | None]]:
        if self._manager is None:
            raise CheckRefusedError("the radio has not started")
        return self._manager.send_check


def _clock_time(when: float | None) -> str | None:
    """A wall time as UTC hours, minutes and seconds, for the screen."""
    return None if when is None else time.strftime("%H:%M:%S UTC", time.gmtime(when))
