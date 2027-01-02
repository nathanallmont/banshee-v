"""The banshee-v service: one radio, every role, a health file and the systemd watchdog."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import faulthandler
import functools
import json
import logging
import os
import signal
import socket
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from banshee_v import logs
from banshee_v.airtime import MAX_PAYLOAD_BYTES, time_on_air_s
from banshee_v.app_role import AppHost
from banshee_v.budget import AirtimeBudget
from banshee_v.build import SYNC_WORD, build_roles, path_hash_mode
from banshee_v.channel_keys import file_for
from banshee_v.companion_state import device_version
from banshee_v.control import Control
from banshee_v.damage_watch import DamageWatch
from banshee_v.data_link import DataLink
from banshee_v.echoes import EchoTracker
from banshee_v.files import write_atomic
from banshee_v.history import History
from banshee_v.host import Host
from banshee_v.known_paths import KnownPaths
from banshee_v.marker import MARKED_NODES
from banshee_v.monitor import Monitor
from banshee_v.packed_chat import PackedPeers
from banshee_v.radio_ok import RadioOk
from banshee_v.relay_watch import RelayWatch
from banshee_v.repeater_checks import RepeaterChecks, signal_levels
from banshee_v.roles import Role, RoleManager
from banshee_v.roles_off import RolesOff
from banshee_v.route_map import RouteMap
from banshee_v.send_rules import HEARD_FLOODS, OWN_PACKETS, SKIP_WINDOW_S, DirectSends
from banshee_v.settings import Settings, load_settings
from banshee_v.settings_file import SettingsFile
from banshee_v.site_link import SiteLink
from banshee_v.switch import PhysicalRadio, RadioSwitch, radio_lost
from banshee_v.web.console import Console
from banshee_v.web.server import start_admin

log = logging.getLogger("banshee_v")


def on_heard(
    echoes: EchoTracker | None,
    routes: RouteMap | None = None,
    checks: RepeaterChecks | None = None,
    data: DataLink | None = None,
    watch: RelayWatch | None = None,
    link: SiteLink | None = None,
    damage: DamageWatch | None = None,
) -> Callable[[bytes, int | None, float | None], None]:
    """Every packet heard goes to the records of floods heard (item 18) and marked nodes (item 12),
    the echo tracker (item 6), the route map (item 18), the repeater checks (item 30), banshee-v
    data (item 26), the relay watch, the site link (item 34) and the damage watch (item 39), in
    that order so a failure in a later one costs the others nothing."""

    def heard(packet: bytes, rssi: int | None, snr: float | None) -> None:
        HEARD_FLOODS.heard(packet)
        MARKED_NODES.heard(packet, rssi, snr)
        if echoes is not None:
            echoes.heard(packet, rssi, snr)
        if routes is not None:
            routes.heard(packet, rssi, snr)
        if checks is not None:
            checks.heard(packet, rssi, snr)
        if data is not None:
            data.heard(packet, rssi, snr)
        if watch is not None:
            watch.heard(packet, rssi, snr)
        if link is not None:
            link.heard(packet, rssi, snr)
        if damage is not None:
            damage.heard(packet, rssi, snr)

    return heard


def on_sent_by(
    echoes: Callable[[str, bytes], None] | None,
    direct: DirectSends,
    is_repeater: Callable[[str], bool],
    data: Callable[[str, bytes], None] | None = None,
) -> Callable[[str, bytes], None]:
    """Every packet a role sent goes to the echo tracker (item 6) and, unless a repeater sent it
    (mostly other nodes' packets), to the count of floods avoided (item 18 AC8). banshee-v data
    then goes to our other nodes (item 20 AC13)."""

    def sent(role: str, packet: bytes) -> None:
        if echoes is not None:
            echoes(role, packet)
        if not is_repeater(role):
            direct.note(packet)
        if data is not None:
            data(role, packet)

    return sent


def sd_notify(message: str) -> None:
    """Tell systemd about readiness or feed its watchdog; silent when not run by systemd."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address or not hasattr(socket, "AF_UNIX"):
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:  # type: ignore[attr-defined,unused-ignore]
        sock.sendto(message.encode(), address)


def write_health(path: Path, report: dict[str, Any]) -> None:
    """Replace the health file in one step, so a reader never sees half of it."""
    # Rewritten often: no fsync, to spare the SD card; a lost update is replaced moments later.
    # Readable by the readers' group (docs/requirements/shared-readers.md); stable fields in README.
    write_atomic(path, json.dumps(report, indent=1, sort_keys=True), fsync=False, shared=True)


def build_radio(settings: Settings) -> PhysicalRadio:
    """openHop's modem radio, set exactly from the settings (no defaults for power or frequency)."""
    lora = settings.lora
    common: dict[str, Any] = {
        "frequency": settings.frequency_hz,
        "bandwidth": int(lora.bandwidth_hz),
        "spreading_factor": lora.spreading_factor,
        "coding_rate": lora.coding_rate,
        "tx_power": settings.tx_power_dbm,
        "sync_word": SYNC_WORD,
        "preamble_length": lora.preamble_symbols,
        # Item 25: the switch listens before each send, so the class decides when to give up.
        "lbt_enabled": False,
    }
    modem = settings.modem
    if modem.kind == "usb":
        from openhop_core.hardware.usb_radio import USBLoRaRadio

        radio: PhysicalRadio = USBLoRaRadio(port=modem.device, **common)
        return radio
    if modem.kind == "meshcore":
        from banshee_v.meshcore_modem import MeshCoreModem

        meshcore: PhysicalRadio = MeshCoreModem(
            modem.device or "",
            lora=lora,
            frequency_hz=settings.frequency_hz,
            tx_power_dbm=settings.tx_power_dbm,
        )
        return meshcore
    from banshee_v.network_radio import NetworkRadio

    if modem.token_file is None:
        raise ValueError("a network modem needs a token file")
    token = modem.token_file.read_text(encoding="utf-8").strip()
    network: PhysicalRadio = NetworkRadio(
        host=modem.host,
        port=modem.port,
        token=token,
        longest_packet_s=time_on_air_s(lora, MAX_PAYLOAD_BYTES),
        **common,
    )
    return network


async def run_service(
    settings: Settings,
    *,
    stop: asyncio.Event,
    radio_factory: Callable[[Settings], Any] = build_radio,
    notify: Callable[[str], None] = sd_notify,
    settings_path: Path | None = None,
) -> None:
    """Run until stop is set; raise if the modem or the roles cannot start.

    With a settings path the admin screen can save changes; a radio-level change restarts the
    radio and every role here, with the screen and its sessions kept.
    """
    apps = AppHost()  # Item 27.
    build = functools.partial(build_roles, host=apps)
    control = Control(SettingsFile(settings_path), settings, build) if settings_path else None
    echoes = EchoTracker(settings.echo_log)  # Item 6: kept across radio restarts.
    if settings.marked_nodes_file is not None:
        MARKED_NODES.keep_in(settings.marked_nodes_file)  # Item 12: kept across restarts.
    routes = None  # Item 18: kept across radio restarts.
    if settings.route_map is not None:
        routes = RouteMap(settings.route_map, own_keys=lambda: console.data.own_keys())
    checks = RepeaterChecks(  # Item 30: kept across radio restarts, so its limits hold.
        held_s=settings.listen_rules.bulk_max_queued_s,
        on_neighbour=routes.neighbour if routes is not None else None,
    )
    if settings.marked_nodes_file is not None:
        checks.keep_names_in(settings.marked_nodes_file.with_name("repeater-names.json"))
    console = Console(
        None,
        settings,
        airtime_used_s=lambda: 0.0,
        control=control,
        echoes=echoes,
        checks=checks,
        link=SiteLink(file_for(settings).parent, software=device_version()),
    )
    console.roles_off = RolesOff(settings.roles_off_file)
    apps.link = console.link
    if console.bots is not None:  # Item 41.
        apps.channel_key, apps.contact = console.bots.own.channel_key, console.bots.own.contact
    apps.data, apps.figures = console.data, console.snapshot
    apps.mesh_map = routes.report if routes is not None else None
    if routes is not None:  # Item 31.
        apps.paths = KnownPaths(routes, held_s=settings.listen_rules.bulk_max_queued_s)
    data = console.data
    apps.packed = PackedPeers(  # Item 28.
        lambda key: key in MARKED_NODES or data.is_ours(key),
        saved=data.chat_saved,
        read=data.chat_read,
    )
    watch = None  # The safety net's listening test, off unless the settings name its file.
    if settings.relay_watch is not None:
        watch = RelayWatch(
            settings.relay_watch,
            least_snr=signal_levels(settings.lora.spreading_factor)["ok"],
            own_keys=data.own_keys,
            we_sent=OWN_PACKETS.is_ours,
        )
    damage = DamageWatch(settings.damage_watch) if settings.damage_watch is not None else None
    if settings.history_file is not None:  # Item 24: kept across radio restarts.
        console.monitor = Monitor(
            History(settings.history_file),
            rules=lambda: console.settings.alerts,
            modem=lambda: console.modem,
            name_of=console.node_name,
            clean=stop.is_set,
            read_host=Host(settings.history_file.parent).read,
        )
    admin: list[Any] = []  # The admin screen's runner, once started; it outlives radio restarts.
    background = [
        asyncio.create_task(echoes.keep_flushed()),
        asyncio.create_task(checks.keep_names_saved()),
        asyncio.create_task(console.files.run()),
        *([asyncio.create_task(console.link.run())] if console.link is not None else []),
    ]
    if console.monitor is not None:
        background.append(asyncio.create_task(console.monitor.run()))
    if settings.radio_ok_file is not None:
        radio_ok = RadioOk(settings.radio_ok_file, modem=lambda: console.modem)
        background.append(asyncio.create_task(radio_ok.run()))
    if routes is not None:
        background.append(asyncio.create_task(routes.keep_written()))
    if watch is not None:
        background.append(asyncio.create_task(watch.keep_written()))
    if damage is not None:
        background.append(asyncio.create_task(damage.run()))
    budget: AirtimeBudget | None = None
    try:
        while True:
            budget = await _run_radio(
                settings,
                stop,
                radio_factory,
                console,
                control,
                admin,
                notify,
                routes,
                build,
                apps.paths,
                watch,
                budget,
                damage,
            )
            if stop.is_set() or control is None or not control.restart.is_set():
                return
            settings = control.settings
            log.info("radio restarting with the saved settings")
    finally:
        for task in background:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        notify("STOPPING=1")
        for runner in admin:
            await runner.cleanup()
        log.info("stopped")


async def _run_radio(
    settings: Settings,
    stop: asyncio.Event,
    radio_factory: Callable[[Settings], Any],
    console: Console,
    control: Control | None,
    admin: list[Any],
    notify: Callable[[str], None],
    routes: RouteMap | None,
    build: Callable[[Settings], Mapping[str, Role]],
    paths: KnownPaths | None = None,
    watch: RelayWatch | None = None,
    before: AirtimeBudget | None = None,
    damage: DamageWatch | None = None,
) -> AirtimeBudget:
    """One run of the radio and its roles, until stop or a restart; before is the last run's
    budget, whose airtime still counts."""
    roles = build(settings)
    radio = radio_factory(settings)
    if not await asyncio.to_thread(radio.begin):
        raise RuntimeError("the modem did not start")
    budget = AirtimeBudget(
        total_fraction=settings.total_fraction,
        window_s=settings.window_s,
        shares=settings.shares,
        source_parts=settings.source_parts,
        ceilings=settings.ceilings,
    )
    if before is not None:
        budget.carry_on(before)
    echoes = console.echoes
    direct = DirectSends()

    def floods_avoided(window_s: float = SKIP_WINDOW_S) -> int:
        """A known path that failed was sent direct and then flooded: nothing avoided."""
        failed = paths.failures(window_s) if paths is not None else 0
        return max(0, direct.count(window_s) - failed)

    def is_repeater(name: str) -> bool:  # Asked at each send: roles change while running.
        skipped = getattr(manager.role(name), "relays_skipped", lambda: None)
        return skipped() is not None

    def sent(packet: bytes) -> None:
        OWN_PACKETS.note(packet)
        if console.link is not None:
            console.link.heard(packet)

    switch = RadioSwitch(
        radio,
        budget,
        settings.lora,
        on_sent=sent,
        on_sent_by=on_sent_by(
            echoes.sent if echoes else None, direct, is_repeater, console.data.sent
        ),
        on_heard=on_heard(
            echoes, routes, console.checks, console.data, watch, console.link, damage
        ),
        listen=settings.listen_rules,
        on_refused=console.monitor.refused if console.monitor is not None else None,
    )
    manager = RoleManager(
        switch, roles, stale_after_s=settings.stale_after_s, off=console.roles_off
    )
    console.attach(
        manager,
        settings,
        budget.used_s,
        budget.used_by_class,
        switch.listen_stats,
        floods_avoided,
    )
    if console.monitor is not None:
        console.monitor.attach(manager.health, budget)
    hash_mode = path_hash_mode(settings)
    console.data.attach(
        manager.send_as,
        1 if hash_mode is None else hash_mode + 1,
        lambda size: time_on_air_s(settings.lora, size),
        budget.wait_for_part,
    )
    if console.link is not None:
        console.link.attach(
            manager.chat_nodes,
            lambda size: time_on_air_s(settings.lora, size),
            manager.site_router,
            lambda: not radio_lost(radio),
        )
    if control is not None:
        control.attach(manager, budget, settings)
    restart = control.restart if control is not None else asyncio.Event()
    try:
        await switch.start()
        amplifier = settings.receive_amplifier
        if not radio_lost(radio):
            await _apply_amplifier(radio, amplifier)
            amplifier = None
        if damage is not None:
            damage.attach(radio)
        await manager.start_all()
        if settings.admin is not None and not admin:
            admin.extend(await start_admin(settings.admin, console))
        notify("READY=1")
        on = [name for name in roles if name not in console.roles_off]
        log.info("started with roles %s", ", ".join(on) or "none, all are off")
        while not stop.is_set() and not restart.is_set():
            modem_ok = await _modem_ok(radio)
            lost = radio_lost(radio)
            if modem_ok and not lost and amplifier is not None:  # It was away at the start.
                try:
                    await _apply_amplifier(radio, amplifier)
                    amplifier = None
                except RuntimeError:
                    if not radio_lost(radio):
                        raise
            modem = "not connected" if lost else "ok" if modem_ok else "not answering"
            console.modem = modem
            console.no_amplifier = getattr(radio, "lacks_amplifier", False)
            write_health(
                settings.health_file,
                {
                    "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "modem": modem,
                    "airtime_used_s": budget.used_s(),
                    "airtime_limit_s": settings.total_fraction * settings.window_s,
                    "roles": manager.health(),
                },
            )
            # A restart would not bring a lost radio back, and would stop all else (L6).
            if (modem_ok or lost) and switch.sender_alive:
                notify("WATCHDOG=1")
            else:
                log.error("unhealthy (modem ok: %s); watchdog not fed", modem_ok)
            await _wait_change(radio, lost, stop, restart, settings.health_interval_s)
    finally:
        console.modem = "restarting"
        if damage is not None:
            damage.attach(None)
        console.detach()
        if console.monitor is not None:
            console.monitor.detach()
        if control is not None:
            await control.detach()
        await manager.stop_all()
        await switch.stop()
        cleanup = getattr(radio, "cleanup", None)
        if cleanup is not None:
            await asyncio.to_thread(cleanup)
        log.info("radio and roles stopped")
    return budget


async def _wait_any(first: asyncio.Event, second: asyncio.Event, timeout_s: float) -> None:
    waits = [asyncio.create_task(first.wait()), asyncio.create_task(second.wait())]
    try:
        await asyncio.wait(waits, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()


async def _wait_change(
    radio: Any, lost: bool, stop: asyncio.Event, restart: asyncio.Event, timeout_s: float
) -> None:
    """Until stop, a restart, the next report, or a network radio is lost or back."""
    until = time.monotonic() + timeout_s
    while (left := until - time.monotonic()) > 0 and radio_lost(radio) is lost:
        await _wait_any(stop, restart, min(left, 1.0))
        if stop.is_set() or restart.is_set():
            return


async def _apply_amplifier(radio: Any, enabled: bool | None) -> None:
    """Set it, unless a MeshCore board says it has none: that is shown, and all else runs."""
    if enabled is not None and getattr(radio, "lacks_amplifier", False):
        log.warning("this radio has no receive amplifier to set; the setting is not used")
        return
    await set_receive_amplifier(radio, enabled)


async def set_receive_amplifier(radio: Any, enabled: bool | None) -> None:
    """Set the front-end receive amplifier and read it back; fail the start if it does not take."""
    if enabled is None:
        return
    # openHop only accepts RF control once the modem is listening (it needs the event loop).
    await asyncio.to_thread(getattr(radio, "get_rf_caps", lambda: 0))
    supported = getattr(radio, "supports_fem_rx_gain", None)
    if supported is None or not supported():
        raise RuntimeError("this modem has no receive amplifier control")
    await asyncio.to_thread(radio.set_fem_rx_gain, enabled)
    state = await asyncio.to_thread(radio.get_fem_state)
    if not state or state.get("rx_gain") is not enabled:
        raise RuntimeError(f"the receive amplifier did not turn {'on' if enabled else 'off'}")
    log.info("receive amplifier %s", "on" if enabled else "off")


async def _modem_ok(radio: Any) -> bool:
    check = getattr(radio, "check_radio_health", None)
    if check is None:
        return True
    try:
        return bool(await asyncio.to_thread(check))
    except Exception:
        log.exception("modem health check failed")
        return False


def main() -> None:
    parser = argparse.ArgumentParser(prog="banshee-v", description="A hypervisor for MeshCore.")
    parser.add_argument("--settings", type=Path, required=True, help="path to the TOML settings")
    args = parser.parse_args()
    logs.set_up()
    faulthandler.enable()  # systemd aborts a frozen banshee-v: the log then says where it was.
    settings = load_settings(args.settings)

    async def serve() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        await run_service(settings, stop=stop, settings_path=args.settings)

    asyncio.run(serve())
