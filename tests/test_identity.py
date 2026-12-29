"""AC6, AC7: a role's identity belongs to the user: show, download, back up, import."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from aiohttp import FormData

from banshee_v.identity import parse_key
from banshee_v.import_meshcore import companion_state, export_backup
from banshee_v.keys import load_or_create_seed, meshcore_private_key
from banshee_v.settings import load_settings
from test_web_console import PASSWORD
from test_web_manage import run

SEED = bytes(range(1, 33))
STATE = {
    "prefs": {"node_name": "Mine", "latitude": 51.5, "longitude": -0.12, "advert_loc_policy": 1},
    "contacts": [
        {
            "public_key": "ab" * 32,
            "name": "Friend",
            "adv_type": 1,
            "flags": 0,
            "out_path_len": 2,
            "out_path": "0102",
            "last_advert_timestamp": 1_700_000_000,
            "gps_lat": 0.0,
            "gps_lon": 0.0,
        }
    ],
    "channels": [{"index": 0, "name": "Public", "secret": "8b" * 16}],
}


def keys_for(tmp_path: Path) -> None:
    for name in ("companion", "second"):
        load_or_create_seed(tmp_path / "keys" / f"{name}.key")


def test_a_backup_round_trips_through_the_import_form() -> None:
    backup = export_backup(SEED, STATE)
    assert backup["version"] == 2
    assert backup["privateKey"] == meshcore_private_key(SEED).hex()
    again = companion_state(backup)
    assert again["prefs"]["node_name"] == "Mine"
    assert again["prefs"]["latitude"] == pytest.approx(51.5)
    assert again["contacts"][0]["out_path"] == "0102"
    assert again["contacts"][0]["name"] == "Friend"
    assert again["channels"] == STATE["channels"]


def test_a_companion_with_channels_set_and_deleted_in_the_app_can_be_backed_up() -> None:
    long = "5c" * 32
    channels = [
        {"index": 0, "name": "Public", "secret": "8b" * 16 + "00" * 16},  # As openHop keeps one.
        {"index": 1, "name": "", "secret": "00" * 32},
        {"index": 2, "name": "Long", "secret": long},
    ]
    again = companion_state(export_backup(SEED, {**STATE, "channels": channels}))
    assert again["channels"] == [
        {"index": 0, "name": "Public", "secret": "8b" * 16},
        {"index": 2, "name": "Long", "secret": long},
    ]


def test_keys_are_parsed_as_meshcore_shows_them() -> None:
    full = meshcore_private_key(SEED).hex()
    assert parse_key(full) == bytes.fromhex(full)
    assert parse_key(" " + full[:64] + "\n" + full[64:].upper()) == bytes.fromhex(full)
    assert parse_key(SEED.hex()) == SEED
    for bad in ("", "zz" * 64, full[:-2]):
        with pytest.raises(ValueError, match="128 hex characters"):
            parse_key(bad)


def test_show_and_download_never_log_or_cache_the_key(tmp_path: Path, caplog: Any) -> None:
    keys_for(tmp_path)
    expected = meshcore_private_key((tmp_path / "keys" / "companion.key").read_bytes()).hex()

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        again = {"csrf": form["csrf"], "password": PASSWORD}
        shown = await client.post("/roles/companion/key", data=again)
        assert (await shown.json())["key"] == expected
        assert shown.headers["Cache-Control"] == "no-store"
        down = await client.post("/roles/companion/key/download", data=again)
        assert (await down.text()).strip() == expected
        assert "attachment" in down.headers["Content-Disposition"]
        assert down.headers["Cache-Control"] == "no-store"
        backup = await client.post("/roles/companion/backup", data=again)
        data = json.loads(await backup.text())
        assert data["version"] == 2 and data["privateKey"] == expected
        assert (await client.post("/roles/companion/key", data={})).status == 403
        assert (await client.post("/roles/nobody/key", data={"csrf": form["csrf"]})).status == 404

    with caplog.at_level(logging.INFO):
        run(tmp_path, body)
    assert "exported the private key of companion" in caplog.text
    assert expected not in caplog.text


def test_import_a_key_keeps_the_old_one_aside(tmp_path: Path) -> None:
    keys_for(tmp_path)
    old = (tmp_path / "keys" / "second.key").read_bytes()
    new = meshcore_private_key(SEED).hex()

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        status = await client.post("/roles/second/key/import", data={**form, "key": "nope"})
        assert status.status == 400
        reply = await client.post("/roles/second/key/import", data={**form, "key": new})
        assert reply.status == 200 and "kept as" in (await reply.json())["message"]
        assert control.role("second") is not None

    run(tmp_path, body)
    assert (tmp_path / "keys" / "second.key").read_bytes() == bytes.fromhex(new)
    aside = list((tmp_path / "keys").glob("second.key.replaced-*"))
    assert len(aside) == 1 and aside[0].read_bytes() == old


def test_two_imports_in_one_second_keep_both_old_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys_for(tmp_path)
    old = (tmp_path / "keys" / "second.key").read_bytes()
    first, second = (meshcore_private_key(bytes([n]) * 32) for n in (5, 6))
    monkeypatch.setattr("banshee_v.identity.time.time", lambda: 1_800_000_000.5)

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        replies = await asyncio.gather(
            *(
                client.post("/roles/second/key/import", data={**form, "key": key.hex()})
                for key in (first, second)
            )
        )
        assert [reply.status for reply in replies] == [200, 200]

    run(tmp_path, body)
    aside = {p.read_bytes() for p in (tmp_path / "keys").glob("second.key.replaced-*")}
    now = (tmp_path / "keys" / "second.key").read_bytes()
    assert aside | {now} == {old, first, second}


def test_import_a_backup_as_a_new_companion(tmp_path: Path) -> None:
    keys_for(tmp_path)
    backup = json.dumps(export_backup(SEED, STATE)).encode()

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        upload = FormData()
        for key, value in {**form, "name": "moved", "port": "5010", "share": "1"}.items():
            upload.add_field(key, value)
        upload.add_field("backup", backup, filename="b.json", content_type="application/json")
        reply = await client.post("/roles/import", data=upload)
        body_json = await reply.json()
        assert reply.status == 200, body_json
        assert "1 contacts and 1 channels" in body_json["message"]
        roles = load_settings(control.file.path).roles
        assert roles[-1].name == "moved" and roles[-1].node_name == "Mine"
        assert roles[-1].key_file.read_bytes() == meshcore_private_key(SEED)
        bad = FormData()
        for key, value in {
            **form,
            "version": control.version(),
            "name": "x",
            "port": "5011",
            "share": "1",
        }.items():
            bad.add_field(key, value)
        bad.add_field("backup", b"not json", filename="b.json")
        reply = await client.post("/roles/import", data=bad)
        assert reply.status == 400 and "not a JSON file" in (await reply.json())["message"]

    run(tmp_path, body)
    names = sorted(p.name for p in tmp_path.rglob("*") if p.is_file())
    assert not any(n == "b.json" for n in names)  # The upload is not kept.


@pytest.mark.parametrize(
    ("node_name", "ascii_name", "utf8_name"),
    [
        ("Banshee⚡", "Banshee-backup.json", "Banshee%E2%9A%A1-backup.json"),
        ("Home / Base", "Home - Base-backup.json", "Home%20-%20Base-backup.json"),
        ("⚡", "companion-backup.json", "%E2%9A%A1-backup.json"),
        ("", "companion-backup.json", "companion-backup.json"),
    ],
)
def test_backup_file_is_named_after_the_node(
    node_name: str, ascii_name: str, utf8_name: str
) -> None:
    from banshee_v.web.manage import backup_file_name, disposition

    header = disposition(*backup_file_name(node_name, "companion"))
    assert f'filename="{ascii_name}"' in header
    assert f"filename*=UTF-8''{utf8_name}" in header


@pytest.mark.parametrize("path", ["key", "key/download", "backup"])
def test_nothing_holding_the_key_leaves_without_the_password(
    tmp_path: Path, monkeypatch: Any, path: str
) -> None:
    """Console security AC6: the admin password again; a wrong one counts towards the lock."""
    from banshee_v.web import auth

    keys_for(tmp_path)
    expected = meshcore_private_key((tmp_path / "keys" / "companion.key").read_bytes()).hex()
    monkeypatch.setattr(auth, "_who", lambda address: "192.168.1.9")  # Not the Pi itself.

    async def body(client: Any, form: dict[str, str], control: Any) -> None:
        url = f"/roles/companion/{path}"
        for password in ("", "not the password"):
            refused = await client.post(url, data={"csrf": form["csrf"], "password": password})
            assert refused.status == 400
            assert "password" in (await refused.json())["message"]
            assert expected not in await refused.text()
        for _ in range(auth.MAX_FAILURES - 2):
            await client.post(url, data={"csrf": form["csrf"], "password": "wrong"})
        locked = await client.post(url, data={"csrf": form["csrf"], "password": PASSWORD})
        assert locked.status == 429 and expected not in await locked.text()

    run(tmp_path, body)
