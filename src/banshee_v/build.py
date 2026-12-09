"""Roles built from the settings: keys loaded or made on the host, one role object each."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from banshee_v.advert import send_built_advert
from banshee_v.guest import GuestRole, render_config
from banshee_v.keys import (
    RESERVED_FIRST_BYTES,
    load_or_create_seed,
    load_or_create_token,
    meshcore_private_key,
)
from banshee_v.roles import CompanionRole, Role, check_unique_first_bytes
from banshee_v.send_rules import room_server_rule
from banshee_v.settings import RoleSettings, Settings
from banshee_v.virtual_modem import ModemConfig

# MeshCore's private-network sync word.
SYNC_WORD = 0x12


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
                allow=spec.allow,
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
    if spec.advert_interval_hours is not None:
        values["advert_interval_hours"] = str(spec.advert_interval_hours)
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
