"""A guest's openHop config: written from its template on the first start, then kept as openHop
saves it, changes made from the MeshCore app included. At each start banshee-v refreshes only the
parts it owns (identity, modem link, radio, storage, name, advert interval, repeat mode, the
banshee-v advert marker and software name, the quiet metrics) and any
passwords set on the admin screen since the last start."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from banshee_v import room_passwords
from banshee_v.companion_state import DEVICE_MODEL, device_version
from banshee_v.files import write_atomic
from banshee_v.guest import fill, render_config
from banshee_v.marker import MARK

Path_ = tuple[str | int, ...]
_ROOM = ("identities", "room_servers", 0)
STORAGE: Path_ = ("storage", "storage_dir")
COMMON: list[Path_] = [
    ("radio_type",),
    ("radio",),
    ("modem_tcp",),
    STORAGE,
    ("http", "enabled"),
]
# Periodic writes the guest makes to its database that mean nothing on a virtual radio: the
# host's network byte counts every 10 s and noise floor samples every 30 s (about 350 MB a day
# to the SD card per guest). Set at every start; needs openhop_repeater's quiet-metrics change.
QUIET: dict[Path_, Any] = {
    ("metrics", "network_usage"): False,
    ("metrics", "noise_floor_interval_s"): 0,
}
# Item 34 AC10: openhop_repeater counts packets handed to the linked site as sent, so banshee-v's
# virtual modem keeps its limit on airtime each minute instead, by what really is.
MINUTE: dict[Path_, Any] = {("duty_cycle", "enforcement_enabled"): False}
OWNED: dict[str, list[Path_]] = {
    "repeater": [
        *COMMON,
        ("repeater", "identity_key"),
        ("repeater", "node_name"),
        ("repeater", "mode"),
    ],
    "room_server": [
        *COMMON,
        ("repeater", "identity_key"),
        ("repeater", "node_name"),
        ("repeater", "mode"),
        ("repeater", "send_advert_interval_hours"),
        ("repeater", "direct_advert_interval_hours"),
        (*_ROOM, "name"),
        (*_ROOM, "type"),
        (*_ROOM, "identity_key"),
        (*_ROOM, "settings", "node_name"),
    ],
}
# Where each kind of guest keeps its advertised location (openhop_repeater reads these).
LOCATION: dict[str, tuple[Path_, Path_]] = {
    "repeater": (("repeater", "latitude"), ("repeater", "longitude")),
    "room_server": ((*_ROOM, "settings", "latitude"), (*_ROOM, "settings", "longitude")),
}
# Set on the admin screen and from the app alike: the app's value stays until the screen's changes.
SHARED: dict[str, list[Path_]] = {
    "repeater": [("repeater", "send_advert_interval_hours"), *LOCATION["repeater"]],
    "room_server": [
        (*_ROOM, "settings", "flood_advert_interval_hours"),
        *LOCATION["room_server"],
    ],
}
# The name the owner typed on the admin screen.
NAME: dict[str, Path_] = {
    "repeater": ("repeater", "node_name"),
    "room_server": (*_ROOM, "settings", "node_name"),
}
PASSWORDS: dict[str, dict[str, Path_]] = {
    "repeater": {
        "admin_password": ("repeater", "security", "admin_password"),
        "guest_password": ("repeater", "security", "guest_password"),
    },
    "room_server": {
        "admin_password": (*_ROOM, "settings", "admin_password"),
        "guest_password": (*_ROOM, "settings", "guest_password"),
    },
}
# Item 12: openhop_repeater (our fork until upstream releases it) puts this in its own adverts.
MARKER: Path_ = ("mesh", "advert_feature2")
# What the guest answers to "ver" ahead of openHop's versions (our fork's mesh.software_name).
SOFTWARE: Path_ = ("mesh", "software_name")
_MESH_LINE = re.compile(r"^mesh:[ \t]*\n", re.MULTILINE)
_MISSING = object()


def _get(tree: Any, path: Path_) -> Any:
    for step in path:
        try:
            tree = tree[step]
        except (KeyError, IndexError, TypeError):
            return _MISSING
    return tree


def _set(tree: Any, path: Path_, value: Any) -> None:
    for step in path[:-1]:
        if isinstance(step, str) and isinstance(tree, dict):
            tree = tree.setdefault(step, {})
        else:
            tree = tree[step]
    tree[path[-1]] = value


def _load(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text("utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as err:
        raise ValueError(
            f"{path} is damaged ({err}); delete it to start again from the template"
        ) from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} is damaged; delete it to start again from the template")
    return data


def _filling(values: dict[str, str], secrets: Path) -> dict[str, str]:
    """What fills a template, safe inside its double quotes; a password not set yet is empty."""
    safe = {name: room_passwords.quoted(value) for name, value in values.items()}
    return {**safe, **dict.fromkeys(room_passwords.KINDS, ""), **room_passwords.for_config(secrets)}


def software_name() -> str:
    """banshee-v and its version, as a guest names itself."""
    return f"{DEVICE_MODEL} {device_version()}"


def _mesh_owned() -> dict[Path_, Any]:
    return {MARKER: MARK, SOFTWARE: software_name()}


def _mark_written(out: Path) -> None:
    """Item 12's marker and the software name in a config just written, keeping its layout."""
    written = _load(out)
    owned = _mesh_owned()
    wrong = {p: v for p, v in owned.items() if _get(written, p) != v}
    if not wrong:
        return
    text = out.read_text("utf-8")
    lines = "".join(f"  {path[-1]}: {json.dumps(value)}\n" for path, value in wrong.items())
    found = _MESH_LINE.search(text)
    if "mesh" not in written and found is None:
        tail = "" if text.endswith("\n") else "\n"
        write_atomic(out, f"{text}{tail}mesh:\n{lines}")
        return
    if found is not None and all(_get(written, p) is _MISSING for p in wrong):
        # Only keys the template lacks: add them under its mesh line.
        write_atomic(out, text[: found.end()] + lines + text[found.end() :])
        return
    for path, value in owned.items():
        _set(written, path, value)
    write_atomic(out, yaml.safe_dump(written, allow_unicode=True, sort_keys=False))


def _section_written(out: Path, owned: dict[Path_, Any]) -> None:
    """One section's values in a config just written from its template, keeping its layout."""
    written = _load(out)
    if all(_get(written, path) == value for path, value in owned.items()):
        return
    section = next(iter(owned))[0]
    if section not in written:
        text = out.read_text("utf-8")
        tail = "" if text.endswith("\n") else "\n"
        lines = "".join(
            f"  {path[-1]}: {yaml.safe_dump(value).split()[0]}\n" for path, value in owned.items()
        )
        write_atomic(out, f"{text}{tail}{section}:\n{lines}")
        return
    for path, value in owned.items():
        _set(written, path, value)
    write_atomic(out, yaml.safe_dump(written, allow_unicode=True, sort_keys=False))


def _screen_file(out: Path) -> Path:
    return out.with_name(out.name + ".screen.json")


def _apply_shared(kept: dict[str, Any], fresh: dict[str, Any], rule: str, record: Path) -> None:
    """A shared value from the screen goes in only when the screen changed it since last time.

    With no record yet (a config from before this rule) the config's value is kept.
    """
    first = not record.exists()
    last = {} if first else json.loads(record.read_text("utf-8"))
    now: dict[str, Any] = {}
    for path in SHARED[rule]:
        key, value = "/".join(map(str, path)), _get(fresh, path)
        if value is _MISSING:
            continue
        now[key] = value
        if not first and last.get(key, _MISSING) != value:
            _set(kept, path, value)
    write_atomic(record, json.dumps(now) + "\n")


def prepare(
    template: Path,
    out: Path,
    values: dict[str, str],
    secrets: Path,
    rule: str,
    location: tuple[float, float] | None = None,
    storage: Path | None = None,
    radio: dict[str, int] | None = None,
) -> None:
    """Write or refresh the guest's config before it starts; keep a copy of its passwords.

    A location from the screen is shared like the advert interval: it goes in when it changes.
    A storage folder (guest isolation), radio settings and node name given here win over the
    template's, like the rest banshee-v owns.
    """
    rule = rule if rule in OWNED else "room_server"
    filling = _filling(values, secrets)
    text = template.read_text("utf-8")
    fresh = yaml.safe_load(fill(text, filling))
    given: dict[Path_, Any] = {("radio", key): value for key, value in (radio or {}).items()}
    if storage is not None:
        given[STORAGE] = str(storage)
    if values.get("node_name") and _get(fresh, NAME[rule]) is not _MISSING:
        given[NAME[rule]] = values["node_name"]
    for path, value in given.items():
        _set(fresh, path, value)
    if location is not None:
        for path, coordinate in zip(LOCATION[rule], location, strict=True):
            _set(fresh, path, coordinate)
    if not out.exists() or any(_get(fresh, p) is _MISSING for p in PASSWORDS[rule].values()):
        # First start, or a hand-made template laid out differently: write it whole.
        saved = room_passwords.read(secrets)
        lacking = [k for k in room_passwords.KINDS if "{{" + k + "}}" in text and k not in saved]
        if lacking:  # Never start with an empty password nobody chose.
            kinds = " and ".join(kind.split("_")[0] for kind in lacking)
            raise ValueError(f"no {kinds} password yet: set it on the admin screen, then start it")
        render_config(template, out, filling)
        written = _load(out)
        _apply_shared(written, fresh, rule, _screen_file(out))  # Records the screen's values.
        given |= dict(zip(LOCATION[rule], location or (), strict=False))
        if any(_get(written, path) != value for path, value in given.items()):
            for path, value in given.items():
                _set(written, path, value)
            write_atomic(out, yaml.safe_dump(written, allow_unicode=True, sort_keys=False))
        _section_written(out, QUIET)
        if rule == "repeater":
            _section_written(out, MINUTE)
        _mark_written(out)
        room_passwords.mirror(secrets, room_passwords.read(secrets))
        return
    kept = _load(out)
    for path in OWNED[rule]:
        value = _get(fresh, path)
        if value is not _MISSING:
            _set(kept, path, value)
    _apply_shared(kept, fresh, rule, _screen_file(out))
    for kind, value in room_passwords.pending(secrets).items():
        _set(kept, PASSWORDS[rule][kind], value)
    for path, value in _mesh_owned().items():
        _set(kept, path, value)
    for path, value in (QUIET | MINUTE if rule == "repeater" else QUIET).items():
        _set(kept, path, value)
    write_atomic(out, yaml.safe_dump(kept, allow_unicode=True, sort_keys=False))
    found = {kind: _get(kept, path) for kind, path in PASSWORDS[rule].items()}
    room_passwords.mirror(secrets, {k: str(v) for k, v in found.items() if v is not _MISSING})
