"""Roles built from the settings: keys loaded or made on the host, one role object each."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from banshee_v import guest_config, isolation, room_passwords
from banshee_v.advert import send_built_advert
from banshee_v.app_role import AppHost, AppRole
from banshee_v.bot_role import BotRole
from banshee_v.guest import GuestRole
from banshee_v.keys import (
    RESERVED_FIRST_BYTES,
    load_or_create_seed,
    load_or_create_token,
    meshcore_private_key,
)
from banshee_v.link_sends import Link
from banshee_v.presets import PRESETS
from banshee_v.roles import CompanionRole, Role, check_unique_first_bytes
from banshee_v.send_rules import (
    HEARD_FLOODS,
    OWN_PACKETS,
    RelayLimits,
    repeater_rule,
    room_server_rule,
)
from banshee_v.settings import RoleSettings, Settings
from banshee_v.virtual_modem import LOCAL_MINUTE_S, ModemConfig

# MeshCore's private-network sync word.
SYNC_WORD = 0x12


def build_roles(settings: Settings, host: AppHost | None = None) -> dict[str, Role]:
    """host: what apps (item 27) and companions (items 22, 28 and 31) may use of the service."""
    roles: dict[str, Role] = {}
    keys: dict[str, bytes] = {}
    taken = _first_bytes_in_use(settings)
    for spec in settings.roles:
        if spec.kind == "companion":
            companion = CompanionRole(
                seed=_seed(spec.key_file, taken),
                node_name=spec.node_name,
                bind=spec.bind,
                port=spec.port,
                state_file=_state_file(spec),
                allow=spec.allow,
                radio_config=radio_config(settings),
                path_hash_mode=path_hash_mode(settings),
                paths=host.paths if host is not None else None,
                packed=host.packed if host is not None else None,
                link=host.link if host is not None else None,
            )
            roles[spec.name] = companion
            keys[spec.name] = companion.public_key()
        elif spec.kind == "app":
            app = _app(settings, spec, taken, host or AppHost())
            roles[spec.name] = app
            keys[spec.name] = app.public_key()
        elif spec.kind == "bot":
            bot = _bot(settings, spec, taken, host or AppHost())
            roles[spec.name] = bot
            keys[spec.name] = bot.public_key()
        else:
            made = _guest(settings, spec, taken, host.link if host is not None else None)
            roles[spec.name], keys[spec.name], keys[f"{spec.name} (host)"] = made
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


def path_hash_mode(settings: Settings) -> int | None:
    """AC17: the chosen preset's path hash mode (bytes per hop less one); None if it sets none."""
    preset = PRESETS.get(settings.preset or "")
    size = preset.path_hash_size if preset is not None else None
    return None if size is None else size - 1


def _state_file(spec: RoleSettings) -> Path:
    if spec.state_file is None:
        raise ValueError(f"role {spec.name} needs a state_file")
    return spec.state_file


def _key_files(spec: RoleSettings) -> list[Path]:
    return [p for p in (spec.key_file, spec.host_key_file) if p is not None]


def _first_bytes_in_use(settings: Settings) -> set[int]:
    """First public-key bytes of every key file already there, so a new key never repeats one."""
    return {
        _public_key(load_or_create_seed(path))[0]
        for spec in settings.roles
        for path in _key_files(spec)
        if path.exists()
    }


def _seed(path: Path, taken: set[int]) -> bytes:
    """A role's seed; a new one never gives a first byte MeshCore refuses or another role holds."""
    refused = RESERVED_FIRST_BYTES | taken
    if not path.exists():
        seed = load_or_create_seed(path, lambda s: _public_key(s)[0] not in refused)
        taken.add(_public_key(seed)[0])
        return seed
    seed = load_or_create_seed(path)
    if _public_key(seed)[0] in RESERVED_FIRST_BYTES:
        raise ValueError(f"key file {path} gives a public key MeshCore refuses; remove it to renew")
    return seed


def _public_key(seed: bytes) -> bytes:
    from openhop_core.protocol.identity import LocalIdentity

    key: bytes = LocalIdentity(seed).get_public_key()
    return key


def _app(settings: Settings, spec: RoleSettings, taken: set[int], host: AppHost) -> AppRole:
    if spec.token_file is None:
        raise ValueError(f"app {spec.name} needs a token_file")
    return AppRole(
        seed=_seed(spec.key_file, taken),
        node_name=spec.node_name,
        port=spec.port,
        state_file=_state_file(spec),
        radio_config=radio_config(settings),
        token=load_or_create_token(spec.token_file),
        advert_interval_hours=spec.advert_interval_hours or 0,
        data_channels=spec.data_channels,
        host=host,
        path_hash_mode=path_hash_mode(settings),
    )


def _bot(settings: Settings, spec: RoleSettings, taken: set[int], host: AppHost) -> BotRole:
    """Its file is read when it starts, so a damaged one stops only that bot (item 41 AC9)."""
    if spec.bot_file is None:
        raise ValueError(f"bot {spec.name} needs a bot_file")
    return BotRole(
        seed=_seed(spec.key_file, taken),
        node_name=spec.node_name,
        state_file=_state_file(spec),
        bot_file=spec.bot_file,
        radio_config=radio_config(settings),
        advert_interval_hours=spec.advert_interval_hours or 0,
        host=host,
        path_hash_mode=path_hash_mode(settings),
    )


def _guest(
    settings: Settings, spec: RoleSettings, taken: set[int], link: Link | None = None
) -> tuple[Role, bytes, bytes]:
    """A guest, its identity's public key and its host identity's public key."""
    if not (spec.host_key_file and spec.token_file and spec.config_template and spec.config_file):
        raise ValueError(f"guest {spec.name} is missing its files")
    seed = _seed(spec.key_file, taken)
    host_seed = _seed(spec.host_key_file, taken)
    token = load_or_create_token(spec.token_file)
    values = {
        "identity_key": meshcore_private_key(seed).hex(),
        "identity_key_base64": base64.b64encode(meshcore_private_key(seed)).decode(),
        "name": spec.name,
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
        advert = _advert(
            seed, spec.node_name, repeater=spec.send_rule == "repeater", location=spec.location
        )
    template, out = spec.config_template, spec.config_file
    secrets = room_passwords.path_for(spec.key_file, spec.name)
    command = [part.replace("{{config_file}}", str(out)) for part in spec.command]
    public = _public_key(seed)
    rule, location = spec.send_rule, spec.location
    # What the guest asks of its virtual modem, which refuses any but the real radio's.
    radio = {
        "frequency": settings.frequency_hz,
        "bandwidth": int(settings.lora.bandwidth_hz),
        "spreading_factor": settings.lora.spreading_factor,
        "coding_rate": settings.lora.coding_rate,
        "preamble_length": settings.lora.preamble_symbols,
        "sync_word": SYNC_WORD,
    }
    isolated = isolation.enabled()
    if isolated:
        # Guest isolation: banshee-v's working copy stays in its own folder (config_file); the
        # guest gets its own copy, and its database, in the guests' folder.
        name = spec.name
        values["config_file"] = str(isolation.guest_config(name))

        def prepare() -> None:
            isolation.take_back(isolation.guest_config(name), out)
            guest_config.prepare(
                template, out, values, secrets, rule, location, isolation.storage(name), radio
            )
            isolation.hand_over(out, isolation.handed_config(name))
    else:
        isolation.warn_shared()

        def prepare() -> None:
            guest_config.prepare(template, out, values, secrets, rule, location, radio=radio)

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
        tx_filter=repeater_rule(OWN_PACKETS)
        if spec.send_rule == "repeater"
        else room_server_rule(public),
        wanted=None if spec.max_hops is None else RelayLimits(spec.max_hops, HEARD_FLOODS),
        prepare=prepare,
        advert=advert,
        unit=spec.name if isolated else None,
        router_key=public if spec.send_rule == "repeater" else None,
        link=link,
        minute_s=LOCAL_MINUTE_S if spec.send_rule == "repeater" else None,
    )
    return role, public, _public_key(host_seed)


def _advert(
    seed: bytes, name: str, *, repeater: bool, location: tuple[float, float] | None = None
) -> Any:
    """A guest's advert as banshee-v sends it: a room server's, or a repeater's."""
    from openhop_core.protocol.constants import ADVERT_FLAG_IS_REPEATER, ADVERT_FLAG_IS_ROOM_SERVER

    flag = ADVERT_FLAG_IS_REPEATER if repeater else ADVERT_FLAG_IS_ROOM_SERVER

    async def advert(radio: Any, flood: bool) -> Any:
        return await send_built_advert(radio, seed, name, flag, flood, location)

    return advert
