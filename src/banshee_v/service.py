"""The banshee-v service: one radio, every role, a health file and the systemd watchdog."""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import logging
import os
import signal
import socket
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from banshee_v.advert import send_built_advert
from banshee_v.budget import AirtimeBudget
from banshee_v.files import write_atomic
from banshee_v.guest import GuestRole, render_config
from banshee_v.keys import (
    RESERVED_FIRST_BYTES,
    load_or_create_seed,
    load_or_create_token,
    meshcore_private_key,
)
from banshee_v.roles import CompanionRole, Role, RoleManager, check_unique_first_bytes
from banshee_v.send_rules import room_server_rule
from banshee_v.settings import RoleSettings, Settings, load_settings
from banshee_v.switch import PhysicalRadio, RadioSwitch
from banshee_v.virtual_modem import ModemConfig
from banshee_v.web.console import Console
from banshee_v.web.server import start_admin

log = logging.getLogger("banshee_v")

# MeshCore's private-network sync word.
SYNC_WORD = 0x12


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
    write_atomic(path, json.dumps(report, indent=1, sort_keys=True), mode=0o644, fsync=False)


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
    }
    modem = settings.modem
    if modem.kind == "usb":
        from openhop_core.hardware.usb_radio import USBLoRaRadio

        radio: PhysicalRadio = USBLoRaRadio(port=modem.device, **common)
        return radio
    from openhop_core.hardware.tcp_radio import TCPLoRaRadio

    if modem.token_file is None:
        raise ValueError("a network modem needs a token file")
    token = modem.token_file.read_text(encoding="utf-8").strip()
    radio = TCPLoRaRadio(host=modem.host, port=modem.port, token=token, **common)
    return radio


def build_roles(settings: Settings) -> dict[str, Role]:
    roles: dict[str, Role] = {}
    keys: dict[str, bytes] = {}
    for spec in settings.roles:
        if spec.kind == "companion":
            companion = CompanionRole(
                seed=_seed(spec.key_file),
                node_name=spec.node_name,
                bind=spec.bind,
                port=spec.port,
                state_file=_state_file(spec),
                radio_config=radio_config(settings),
            )
            roles[spec.name] = companion
            keys[spec.name] = companion.public_key()
        else:
            roles[spec.name], keys[spec.name], keys[f"{spec.name} (host)"] = _guest(settings, spec)
    check_unique_first_bytes(keys)
    return roles


def radio_config(settings: Settings) -> dict[str, int]:
    """The radio settings a companion reports, in openHop's names; the settings file owns them."""
    lora = settings.lora
    return {
        "frequency": settings.frequency_hz,
        "bandwidth": int(lora.bandwidth_hz),
        "spreading_factor": lora.spreading_factor,
        "coding_rate": lora.coding_rate,
        "tx_power": settings.tx_power_dbm,
    }


def _state_file(spec: RoleSettings) -> Path:
    if spec.state_file is None:
        raise ValueError(f"role {spec.name} needs a state_file")
    return spec.state_file


def _seed(path: Path) -> bytes:
    """A role's seed; new ones never give a public key MeshCore refuses."""
    seed = load_or_create_seed(path, lambda s: _public_key(s)[0] not in RESERVED_FIRST_BYTES)
    if _public_key(seed)[0] in RESERVED_FIRST_BYTES:
        raise ValueError(f"key file {path} gives a public key MeshCore refuses; remove it to renew")
    return seed


def _public_key(seed: bytes) -> bytes:
    from openhop_core.protocol.identity import LocalIdentity

    key: bytes = LocalIdentity(seed).get_public_key()
    return key


def _guest(settings: Settings, spec: RoleSettings) -> tuple[Role, bytes, bytes]:
    """A guest, its identity's public key and its host identity's public key."""
    if not (spec.host_key_file and spec.token_file and spec.config_template and spec.config_file):
        raise ValueError(f"guest {spec.name} is missing its files")
    seed = _seed(spec.key_file)
    host_seed = _seed(spec.host_key_file)
    token = load_or_create_token(spec.token_file)
    values = {
        "identity_key": meshcore_private_key(seed).hex(),
        "host_identity_key": base64.b64encode(meshcore_private_key(host_seed)).decode(),
        "token": token,
        "port": str(spec.port),
        "config_file": str(spec.config_file),
    }
    advert = None
    if spec.node_name:
        values["node_name"] = spec.node_name
        advert = _room_advert(seed, spec.node_name)
    template, out = spec.config_template, spec.config_file
    command = [part.replace("{{config_file}}", str(out)) for part in spec.command]
    public = _public_key(seed)
    role = GuestRole(
        command=command,
        config=ModemConfig(
            lora=settings.lora,
            frequency_hz=settings.frequency_hz,
            tx_power_dbm=settings.tx_power_dbm,
            sync_word=SYNC_WORD,
        ),
        token=token,
        port=spec.port,
        tx_filter=room_server_rule(public),
        prepare=lambda: render_config(template, out, values),
        advert=advert,
    )
    return role, public, _public_key(host_seed)


def _room_advert(seed: bytes, name: str) -> Any:
    from openhop_core.protocol.constants import ADVERT_FLAG_IS_ROOM_SERVER

    async def advert(radio: Any, flood: bool) -> Any:
        return await send_built_advert(radio, seed, name, ADVERT_FLAG_IS_ROOM_SERVER, flood)

    return advert


async def run_service(
    settings: Settings,
    *,
    stop: asyncio.Event,
    radio_factory: Callable[[Settings], Any] = build_radio,
    notify: Callable[[str], None] = sd_notify,
) -> None:
    """Run until stop is set; raise if the modem or the roles cannot start."""
    roles = build_roles(settings)
    radio = radio_factory(settings)
    if not await asyncio.to_thread(radio.begin):
        raise RuntimeError("the modem did not start")
    budget = AirtimeBudget(
        total_fraction=settings.total_fraction, window_s=settings.window_s, shares=settings.shares
    )
    switch = RadioSwitch(radio, budget, settings.lora)
    manager = RoleManager(switch, roles, stale_after_s=settings.stale_after_s)
    console = Console(manager, settings, airtime_used_s=budget.used_s)
    admin = None
    try:
        await switch.start()
        if settings.receive_amplifier is not None:
            await set_receive_amplifier(radio, settings.receive_amplifier)
        await manager.start_all()
        if settings.admin is not None:
            admin = await start_admin(settings.admin, console)
        notify("READY=1")
        log.info("started with roles %s", ", ".join(roles))
        while not stop.is_set():
            modem_ok = await _modem_ok(radio)
            console.modem = "ok" if modem_ok else "not answering"
            write_health(
                settings.health_file,
                {
                    "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "modem": "ok" if modem_ok else "not answering",
                    "airtime_used_s": budget.used_s(),
                    "airtime_limit_s": settings.total_fraction * settings.window_s,
                    "roles": manager.health(),
                },
            )
            if modem_ok and switch.sender_alive:
                notify("WATCHDOG=1")
            else:
                log.error("unhealthy (modem ok: %s); watchdog not fed", modem_ok)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), settings.health_interval_s)
    finally:
        notify("STOPPING=1")
        if admin is not None:
            await admin.cleanup()
        await manager.stop_all()
        await switch.stop()
        cleanup = getattr(radio, "cleanup", None)
        if cleanup is not None:
            await asyncio.to_thread(cleanup)
        log.info("stopped")


async def set_receive_amplifier(radio: Any, enabled: bool) -> None:
    """Set the front-end receive amplifier and read it back; fail the start if it does not take."""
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
    logging.basicConfig(
        level=logging.INFO, format="level=%(levelname)s logger=%(name)s msg=%(message)s"
    )
    settings = load_settings(args.settings)

    async def serve() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        await run_service(settings, stop=stop)

    asyncio.run(serve())
