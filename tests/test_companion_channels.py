"""Item 33: a companion's channels, managed from its tile. Only the fake radio is ever used."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from openhop_core.companion.models import Channel

from banshee_v import channels
from banshee_v.channels import (
    MAX_NAME_BYTES,
    PUBLIC_SECRET,
    ChannelRefusedError,
    add,
    hashtag_key,
    key_of,
    options,
    remove,
)
from test_connections import frame, until
from test_say import KEYS, Node, OneSayer, on_air, shown
from test_web_console import PASSWORD, run

KEY = "00112233445566778899aabbccddeeff"
FOOTBALL = hashtag_key("#football")


def held(node: Node) -> dict[int, str]:
    slots = ((n, node.companion.channels.get(n)) for n in range(40))
    return {n: channel.name for n, channel in slots if channel is not None}


def ref(node: Node, name: str) -> str:
    found: list[str] = [c["ref"] for c in options(node.companion) if c["name"] == name]
    return found[0]


def saved(tmp_path: Path) -> dict[int, tuple[str, str]]:
    state = json.loads((tmp_path / "s.json").read_text("utf-8"))
    return {c["index"]: (c["name"], c["secret"]) for c in state["channels"]}


def refused(node: Node, why: str, kind: str, name: str = "", key: str = "") -> None:
    before = held(node)
    with pytest.raises(ChannelRefusedError, match=why):
        add(node.companion, kind, name, key)
    assert held(node) == before


# AC1, AC6, AC7: the four ways to add one.


def test_the_four_ways(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        store = node.companion.channels
        store.clear()
        assert add(node.companion, "hashtag", " #football ") == "#football"
        assert add(node.companion, "hashtag", "rugby") == "#rugby"  # The # may be left out.
        assert add(node.companion, "join", "Allotments", f" {KEY.upper()} ") == "Allotments"
        assert add(node.companion, "create", "Family 🌍") == "Family 🌍"
        assert add(node.companion, "public") == "Public"
        assert held(node) == {0: "Public", 1: "#football", 2: "#rugby", 3: "Allotments"} | {
            4: "Family 🌍"
        }
        assert store.get(0).secret[:16] == PUBLIC_SECRET
        assert store.get(1).secret[:16].hex() == FOOTBALL
        assert store.get(3).secret.hex() == KEY + "00" * 16
        assert len(set(store.get(4).secret[:16])) > 4
        assert [c["kind"] for c in options(node.companion)] == [
            "public",
            "hashtag",
            "hashtag",
            "private",
            "private",
        ]
        await asyncio.sleep(0.05)
        assert node.radio.sent == []

    on_air(tmp_path, body)


def test_public_has_meshcores_own_key() -> None:
    assert PUBLIC_SECRET.hex() == "8b3387e9c5cdea6ac9e5edbaa115cd72"


def test_capitals_make_another_hashtag_channel(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        node.companion.channels.clear()
        add(node.companion, "hashtag", "#football")
        assert add(node.companion, "hashtag", "#Football") == "#Football"

    on_air(tmp_path, body)


def test_two_created_channels_have_different_keys(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        for name in ("one", "two"):
            add(node.companion, "create", name)
        keys = {key_of(node.companion, ref(node, name))[1] for name in ("one", "two")}
        assert len(keys) == 2

    on_air(tmp_path, body)


def test_other_channels_never_move(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        add(node.companion, "join", "Allotments", KEY)
        remove(node.companion, ref(node, "#football"))
        assert held(node) == {0: "Public", 2: "Allotments"}
        add(node.companion, "hashtag", "#rugby")
        assert held(node) == {0: "Public", 1: "#rugby", 2: "Allotments"}
        remove(node.companion, ref(node, "Public"))
        add(node.companion, "create", "Family")  # Slot 0 stays free for Public.
        assert held(node) == {1: "#rugby", 2: "Allotments", 3: "Family"}
        add(node.companion, "public")
        assert held(node)[0] == "Public"
        assert node.radio.sent == []

    on_air(tmp_path, body)


def test_public_goes_elsewhere_when_slot_0_is_taken(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        node.companion.channels.clear()
        node.companion.channels.set(0, Channel("Club", b"\x33" * 32))
        add(node.companion, "public")
        assert held(node) == {0: "Club", 1: "Public"}

    on_air(tmp_path, body)


def test_a_slot_an_app_blanked_is_empty(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        node.companion.set_channel(1, "", bytes(16))
        assert [c["name"] for c in options(node.companion)] == ["Public"]
        add(node.companion, "hashtag", "#rugby")
        assert held(node) == {0: "Public", 1: "#rugby"}

    on_air(tmp_path, body)


# AC5: refusals.


@pytest.mark.parametrize(
    ("kind", "name", "key", "why"),
    [
        ("join", "Club", "", "32 hex characters"),
        ("join", "Club", KEY[:-1], "32 hex characters"),
        ("join", "Club", KEY[:-1] + "g", "32 hex characters"),
        ("join", "Club", KEY + "00", "32 hex characters"),
        ("join", "Club", "0" * 32, "all zeros"),
        ("join", "", KEY, "type a name"),
        ("create", "  ", "", "type a name"),
        ("hashtag", "", "", "type a name"),
        ("hashtag", " # ", "", "type a name"),
        ("hashtag", "#foot ball", "", "no spaces"),
        ("hashtag", "##football", "", "one #"),
        ("create", "x" * 33, "", "1 byte too long"),
        ("create", "x" * 30 + "🌍", "", "2 bytes too long"),
        ("hashtag", "x" * 32, "", "1 byte too long"),
        ("create", "a\nb", "", "can't be shown"),
        ("create", "a\0b", "", "can't be shown"),
        ("create", "a\ud800b", "", "can't be shown"),
        ("create", "#club", "", "starts with #"),
        ("join", "#club", KEY, "starts with #"),
        ("create", "public", "", "Public"),
        ("join", "Mine", "8b3387e9c5cdea6ac9e5edbaa115cd72", "Public"),
        ("other", "x", "", "choose"),
        ("", "x", "", "choose"),
    ],
)
def test_a_bad_name_or_key_is_refused(
    tmp_path: Path, kind: str, name: str, key: str, why: str
) -> None:
    async def body(node: Node) -> None:
        node.companion.channels.remove(0)
        refused(node, why, kind, name, key)

    on_air(tmp_path, body)


def test_the_longest_name_fits(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        assert add(node.companion, "create", "x" * 28 + "🌍") == "x" * 28 + "🌍"
        assert MAX_NAME_BYTES == 32

    on_air(tmp_path, body)


def test_one_already_joined_is_refused_by_key_and_by_name(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        node.companion.channels.clear()
        for kind, name, key in (
            ("public", "", ""),
            ("hashtag", "#football", ""),
            ("join", "Allotments", KEY),
        ):
            add(node.companion, kind, name, key)
            refused(node, "already joined", kind, name, key)
        refused(node, "already joined, as Allotments", "join", "Other", KEY)
        refused(node, "already joined, as #football", "join", "Other", FOOTBALL)
        refused(node, "already has that name", "create", "Allotments")
        refused(node, "already has that name", "join", "Allotments", "ab" * 16)

    on_air(tmp_path, body)


def test_a_key_kept_short_or_padded_is_the_same_key(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        for n, padded in enumerate((bytes(0), bytes(16)), 5):
            node.companion.channels.set(n, Channel("Club", bytes.fromhex(KEY) + padded))
            refused(node, "already joined, as Club", "join", "Other", KEY)
            assert key_of(node.companion, ref(node, "Club")) == ("Club", KEY)
            node.companion.channels.remove(n)

    on_air(tmp_path, body)


def test_every_slot_full(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        for n in range(2, 40):
            add(node.companion, "create", f"c{n}")
        refused(node, "all 40 places are taken", "create", "one more")
        remove(node.companion, ref(node, "Public"))
        refused(node, "last free place is kept for Public", "create", "one more")
        add(node.companion, "public")

    on_air(tmp_path, body)


# AC2, AC10: removing, and what the page is told.


def test_a_channel_changed_since_the_page_loaded_is_not_removed(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        old = ref(node, "#football")
        node.companion.channels.set(1, Channel("Allotments", b"\x55" * 32))
        for bad in (old, "", "0" * 32, "é"):
            with pytest.raises(ChannelRefusedError, match="has changed"):
                remove(node.companion, bad)
            with pytest.raises(ChannelRefusedError, match="has changed"):
                key_of(node.companion, bad)
        assert held(node) == {0: "Public", 1: "Allotments"}

    on_air(tmp_path, body)


def test_the_right_one_of_two_with_one_name_goes(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        node.companion.channels.set(3, Channel("#football", b"\x55" * 32))
        assert remove(node.companion, ref(node, "#football (slot 3)")) == "#football"
        assert held(node) == {0: "Public", 1: "#football"}

    on_air(tmp_path, body)


def test_only_a_private_key_is_shown(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        node.companion.channels.clear()
        add(node.companion, "public")
        add(node.companion, "hashtag", "#football")
        for name in ("Public", "#football"):
            with pytest.raises(ChannelRefusedError, match="not private"):
                key_of(node.companion, ref(node, name))

    on_air(tmp_path, body)


def test_the_page_is_never_given_a_key(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        add(node.companion, "join", "Allotments", KEY)
        told = json.dumps(options(node.companion))
        assert KEY not in told and all(key.hex() not in told for key in KEYS.values())

    on_air(tmp_path, body)


# AC8: kept across a restart.


def test_a_change_is_on_the_disk_at_once_and_after_a_restart(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        add(node.companion, "join", "Allotments", KEY)
        assert saved(tmp_path)[2] == ("Allotments", KEY + "00" * 16)
        remove(node.companion, ref(node, "#football"))
        assert set(saved(tmp_path)) == {0, 2}
        await node.manager.restart("node")
        await until(lambda: node.companion is not None)
        assert held(node) == {0: "Public", 2: "Allotments"}

    on_air(tmp_path, body)


def test_a_disk_that_refuses_leaves_everything_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(node: Node) -> None:
        def full(*_: Any, **__: Any) -> None:
            raise OSError(28, "No space left on device")

        node.companion.save_now()
        before = saved(tmp_path)
        with monkeypatch.context() as patch:
            patch.setattr("banshee_v.companion_state.write_state", full)
            refused(node, "disk refused", "create", "Family")
            with pytest.raises(ChannelRefusedError, match="disk refused"):
                remove(node.companion, ref(node, "#football"))
        assert held(node) == {0: "Public", 1: "#football"}
        assert node.companion.channels.get(1).secret[:16] == KEYS["#football"]
        assert saved(tmp_path) == before

    on_air(tmp_path, body)


# AC4: the connected app stays, and the new channel can be sent on.


def test_the_connected_app_stays_and_the_new_channel_sends(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        assert node.role._server is not None
        port = node.role._server._server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(frame(b"\x01\x01" + bytes(6) + b"hc-radio"))
        await until(lambda: "hc-radio" in str(node.role.client()))
        name = add(node.companion, "create", "Family")
        await node.say("hello", node.ref(name))
        assert "hc-radio" in str(node.role.client()) and not reader.at_eof()
        assert len(node.radio.sent) == 1
        writer.close()

    on_air(tmp_path, body)


# AC3, AC10: over HTTP.


class Keeper(OneSayer):
    """A manager whose one companion keeps its channels between requests."""

    def __init__(self, says: bool = True, running: bool = True) -> None:
        super().__init__(says, running)
        self.kept = self._Companion(self)
        self.kept.save_now = self.kept.mark_changed = lambda: None  # type: ignore[attr-defined]
        self.kept.remove_channel = self.kept.channels.remove  # type: ignore[attr-defined]
        self.kept.set_channel = lambda n, name, key: self.kept.channels.set(  # type: ignore[attr-defined]
            n, Channel(name, key + bytes(32 - len(key)))
        )

    def companion(self) -> Any:
        return self.kept if self.on else None


def test_adding_showing_and_removing_over_http(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        assert home.count("data-channels") == 2  # Both companions.
        at = "/roles/companion/channels"
        new = {"csrf": csrf, "kind": "join", "name": "Allot<b>", "key": KEY}
        reply = await client.post(f"{at}/add", data=new)
        assert (reply.status, (await reply.json())["message"]) == (200, "Allot<b> added.")
        reply = await client.post(f"{at}/add", data=new)
        assert reply.status == 409 and "already joined" in (await reply.json())["message"]
        role = await shown(client)
        listed = {c["name"]: c for c in role["say"]["channels"]}
        assert KEY not in json.dumps(role) and listed["Allot<b>"]["kind"] == "private"
        one = {"csrf": csrf, "channel": listed["Allot<b>"]["ref"]}
        for password in ("", "wrong"):
            reply = await client.post(f"{at}/key", data={**one, "password": password})
            assert reply.status == 400 and KEY not in await reply.text()
        reply = await client.post(f"{at}/key", data={**one, "password": PASSWORD})
        assert (reply.status, (await reply.json())["key"]) == (200, KEY)
        assert "no-store" in reply.headers["Cache-Control"]
        reply = await client.post(f"{at}/remove", data=one)
        assert (reply.status, (await reply.json())["message"]) == (200, "Allot<b> removed.")
        for path in ("remove", "key"):
            reply = await client.post(f"{at}/{path}", data={**one, "password": PASSWORD})
            assert reply.status == 409
        for path in ("add", "key", "remove"):
            assert (await client.post(f"{at}/{path}", data={**one, "csrf": "no"})).status == 403
            for other in ("second", "nobody"):
                url = f"/roles/{other}/channels/{path}"
                assert (await client.post(url, data=one)).status == 404
        client.session.cookie_jar.clear()
        for path in ("add", "key", "remove"):
            assert (await client.post(f"{at}/{path}", data=one)).status == 401
        assert manager.sent == []

    manager = Keeper()
    with caplog.at_level(logging.DEBUG):
        run(tmp_path, body, manager)
    assert KEY not in caplog.text and PASSWORD not in caplog.text
    logged = [r.getMessage() for r in caplog.records if "channel" in r.getMessage()]
    assert any("added channel Allot<b>" in line for line in logged)
    assert any("showed the key of channel Allot<b>" in line for line in logged)
    assert any("removed channel Allot<b>" in line for line in logged)


def test_wrong_passwords_lock_the_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # This computer itself is never locked, so the test stands at another address.
    monkeypatch.setattr("banshee_v.web.auth._who", lambda _: "192.168.1.9")

    async def body(client: Any, csrf: str, home: str) -> None:
        (channel,) = (await shown(client))["say"]["channels"]
        form = {"csrf": csrf, "channel": channel["ref"], "password": "wrong"}
        seen = [
            (await client.post("/roles/companion/channels/key", data=form)).status
            for _ in range(12)
        ]
        assert seen[0] == 400 and seen[-1] == 429
        form["password"] = PASSWORD
        assert (await client.post("/roles/companion/channels/key", data=form)).status == 429

    run(tmp_path, body, Keeper())


@pytest.mark.parametrize(("says", "running", "status"), [(False, True, 404), (True, False, 409)])
def test_an_app_or_a_stopped_companion_has_none_of_it(
    tmp_path: Path, says: bool, running: bool, status: int
) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        form = {"csrf": csrf, "kind": "public", "channel": "0" * 32, "password": PASSWORD}
        for path in ("add", "key", "remove"):
            reply = await client.post(f"/roles/companion/channels/{path}", data=form)
            assert reply.status == status

    run(tmp_path, body, Keeper(says, running))


def test_only_companions_have_the_forms() -> None:
    from banshee_v.web.console_page import _channel_forms

    for kind, there in (("companion", True), ("app", False), ("guest", False)):
        assert ("data-channels" in _channel_forms({"kind": kind, "name": "n"}, "t")) is there


# AC9: apps join and leave through the same code.


def test_apps_share_it() -> None:
    from banshee_v import app_role, app_server

    assert vars(app_role)["join"] is channels.join and vars(app_role)["leave"] is channels.leave
    assert app_server.hashtag_key is channels.hashtag_key
