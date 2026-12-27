"""Item 32: a channel message typed on a companion's tile. Only the fake radio is ever used."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from openhop_core.companion.models import Channel
from openhop_core.protocol.packet import Packet

from banshee_v import say
from banshee_v.budget import AirtimeBudget
from banshee_v.classes import CHAT
from banshee_v.roles import CompanionRole, RoleManager
from banshee_v.say import HOUR_S, MAX_AN_HOUR, SayRefusedError, Says, SayUnknownError, options
from banshee_v.sending import channel_room
from banshee_v.switch import RadioSwitch
from fake_radio import FakeRadio
from test_connections import frame, until
from test_repeater_rule import Clock
from test_roles import LORA
from test_web_console import FakeManager, run

NAME = "High Charity 🌍"
KEYS = {"Public": b"\x11" * 16, "#football": b"\x22" * 16}
FROM = "192.168.1.9"


class Node:
    """One real companion on a fake radio, with two channels joined."""

    def __init__(self, tmp_path: Path, share: float = 0.05) -> None:
        self.clock = Clock()
        self.radio = FakeRadio(send_s=0.01)
        self.budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"node": share})
        self.switch = RadioSwitch(self.radio, self.budget, LORA)
        self.role = CompanionRole(
            seed=bytes(range(32)),
            node_name=NAME,
            bind="127.0.0.1",
            port=0,
            state_file=tmp_path / "s.json",
            radio_config={},
        )
        self.manager = RoleManager(self.switch, {"node": self.role}, stale_after_s=600)
        self.says = Says(self.clock)

    @property
    def companion(self) -> Any:
        return self.role.companion()

    def ref(self, channel: str) -> str:
        found: list[str] = [
            c["ref"] for c in options(self.companion)["channels"] if c["name"] == channel
        ]
        return found[0]

    async def say(self, text: str, ref: str | None = None, once: str | None = None) -> str:
        ref = self.ref("#football") if ref is None else ref
        once = once or secrets.token_hex(16)
        return await self.says.say("node", self.role, ref, text, once, FROM)

    def texts(self) -> list[tuple[str, str]]:
        """The channel and words of every channel message that reached the radio."""
        from openhop_core.protocol.crypto import CryptoUtils

        found = []
        for raw in self.radio.sent:
            packet = Packet()
            packet.read_from(raw)
            if packet.get_payload_type() != 0x05:
                continue
            body = bytes(packet.get_payload())[1:]
            for name, key in KEYS.items():
                clear = b""
                with contextlib.suppress(Exception):  # Another channel's key.
                    clear = CryptoUtils.mac_then_decrypt(key, key + bytes(16), body)
                if clear:
                    found.append((name, bytes(clear)[5:].rstrip(b"\0").decode()))
        return found


def on_air(tmp_path: Path, body: Callable[[Node], Awaitable[None]], *, share: float = 0.05) -> Node:
    async def main() -> Node:
        node = Node(tmp_path, share)
        await node.switch.start()
        await node.manager.start_all()
        await until(lambda: node.companion is not None)
        for index, (name, key) in enumerate(KEYS.items()):
            node.companion.channels.set(index, Channel(name, key))
        try:
            await body(node)
        finally:
            await node.manager.stop_all()
            await node.switch.stop()
        return node

    return asyncio.run(main())


def refused(tmp_path: Path, text: str, why: str) -> None:
    async def body(node: Node) -> None:
        with pytest.raises(SayRefusedError, match=why):
            await node.say(text)
        assert node.radio.sent == []
        assert not node.says._sent.get("node")  # A refusal takes nothing from the hour's ten.

    on_air(tmp_path, body)


# AC1 to AC3: what goes out, and how much fits.


def test_it_goes_out_on_that_channel_as_that_node(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        assert await node.say("  Match at 3?  ") == "Sent."
        assert node.budget.used_by_class("node")[CHAT] > 0

    assert on_air(tmp_path, body).texts() == [("#football", f"{NAME}: Match at 3?")]


def test_the_longest_text_fits_and_one_byte_more_does_not(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        assert channel_room(node.companion) == 141
        with pytest.raises(SayRefusedError, match="1 byte too long"):
            await node.say("x" * 142)
        with pytest.raises(SayRefusedError, match="3 bytes too long"):
            await node.say("x" * 140 + "⚽" + "x")
        assert node.radio.sent == []
        assert await node.say("x" * 137 + "🌍") == "Sent."

    assert on_air(tmp_path, body).texts() == [("#football", f"{NAME}: {'x' * 137}🌍")]


def test_emoji_made_of_several_characters_are_kept(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        await node.say("👨‍👩‍👧 ok")

    assert on_air(tmp_path, body).texts() == [("#football", f"{NAME}: 👨‍👩‍👧 ok")]


@pytest.mark.parametrize("text", ["", "   ", "\n"])
def test_empty_text_is_refused(tmp_path: Path, text: str) -> None:
    refused(tmp_path, text, "type a message first")


@pytest.mark.parametrize("text", ["a\x1b[2Jb", "a\nb", "a\x00b", "a\u2028b", "a\ud800b"])
def test_control_characters_are_refused(tmp_path: Path, text: str) -> None:
    refused(tmp_path, text, "one line of plain text")


@pytest.mark.parametrize("text", ["!today", "  !today"])
def test_a_bot_command_is_refused(tmp_path: Path, text: str) -> None:
    refused(tmp_path, text, "can't start with !")


def test_a_stopped_companion_sends_nothing(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        ref = node.ref("#football")
        await node.manager.stop("node")
        with pytest.raises(SayRefusedError, match="not running"):
            await node.say("hello", ref)
        assert node.radio.sent == []

    on_air(tmp_path, body)


# AC4: only a channel the page was shown, still in the same slot with the same key.


@pytest.mark.parametrize("ref", ["", "nonsense", "é", "0" * 32])
def test_an_unknown_channel_is_refused(tmp_path: Path, ref: str) -> None:
    async def body(node: Node) -> None:
        with pytest.raises(SayRefusedError, match="has changed"):
            await node.say("hello", ref)
        assert node.radio.sent == []

    on_air(tmp_path, body)


@pytest.mark.parametrize("change", ["removed", "moved", "new key", "renamed"])
def test_a_channel_changed_since_the_page_loaded_is_refused(tmp_path: Path, change: str) -> None:
    async def body(node: Node) -> None:
        ref, channels = node.ref("#football"), node.companion.channels
        if change == "new key":
            channels.set(1, Channel("#football", b"\x33" * 16))
        elif change == "renamed":
            channels.set(1, Channel("#rugby", KEYS["#football"]))
        else:
            channels.remove(1)
            if change == "moved":
                channels.set(4, Channel("#football", KEYS["#football"]))
        with pytest.raises(SayRefusedError, match="has changed"):
            await node.say("hello", ref)
        assert node.radio.sent == []

    on_air(tmp_path, body)


def test_two_channels_with_one_name_are_told_apart(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        node.companion.channels.set(0, Channel("#football", KEYS["Public"]))
        names = [c["name"] for c in options(node.companion)["channels"]]
        assert names == ["#football (slot 0)", "#football (slot 1)"]
        await node.say("second", node.ref("#football (slot 1)"))
        await node.say("first", node.ref("#football (slot 0)"))

    sent = on_air(tmp_path, body).texts()
    assert sent == [("#football", f"{NAME}: second"), ("Public", f"{NAME}: first")]


def test_the_form_is_never_given_a_key(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        text = json.dumps(options(node.companion))
        for key in KEYS.values():
            assert key.hex() not in text

    on_air(tmp_path, body)


# AC5: the share and the hour.


def test_over_the_airtime_share_says_why(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        while node.budget.request("node", 1.0).allowed:
            pass
        with pytest.raises(SayRefusedError, match="airtime share is used up"):
            await node.say("x" * 141)
        assert node.radio.sent == []
        assert not node.says._sent["node"]

    on_air(tmp_path, body, share=0.01)


def test_ten_an_hour(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        for n in range(MAX_AN_HOUR):
            await node.say(f"message {n}")
            node.clock.now += 60
        with pytest.raises(SayRefusedError, match="10 messages an hour; try again in 50 min"):
            await node.say("one more")
        assert len(node.radio.sent) == MAX_AN_HOUR
        node.clock.now += HOUR_S - 60 * MAX_AN_HOUR
        assert await node.say("one more") == "Sent."

    on_air(tmp_path, body)


def test_ten_at_the_same_moment_do_not_slip_past(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        said = await asyncio.gather(
            *(node.say(f"message {n}") for n in range(MAX_AN_HOUR + 5)), return_exceptions=True
        )
        assert sum(isinstance(one, SayRefusedError) for one in said) == 5

    assert len(on_air(tmp_path, body).texts()) == MAX_AN_HOUR


# AC2, AC6: the answer is this message's own.


def test_the_answer_is_not_the_connected_apps(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        node.radio.send_s = 0.05
        ours = asyncio.create_task(node.say("ours"))
        await asyncio.sleep(0.01)
        theirs = asyncio.create_task(node.companion.send_channel_message(0, "theirs"))
        await asyncio.sleep(0.06)
        node.radio.fail_next = True  # The app's fails, after ours went.
        assert await ours == "Sent."
        assert not (await theirs).success
        node.radio.send_s = 0.0
        node.radio.fail_next = True  # Ours fails, and the app's then goes.
        with pytest.raises(SayUnknownError, match="Not known if it was sent"):
            await node.say("ours again")
        assert (await node.companion.send_channel_message(0, "theirs again")).success

    said = [text for _, text in on_air(tmp_path, body).texts()]
    assert said == [f"{NAME}: ours", f"{NAME}: theirs again"]


@pytest.mark.parametrize("fault", ["fail_next", "raise_next"])
def test_no_answer_from_the_radio_is_not_known_and_not_tried_again(
    tmp_path: Path, fault: str
) -> None:
    async def body(node: Node) -> None:
        setattr(node.radio, fault, True)
        with pytest.raises(SayUnknownError):
            await node.say("hello")
        await asyncio.sleep(0.05)
        assert node.radio.sent == []
        assert len(node.says._sent["node"]) == 1  # It may have gone, so it counts.

    on_air(tmp_path, body)


def test_the_connected_app_stays_and_keeps_receiving(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        assert node.role._server is not None
        port = node.role._server._server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(frame(b"\x01" + bytes(7) + b"hc-radio"))
        await until(lambda: node.role.client() is not None)
        await node.say("hello")
        node.radio.hear(bytes(node.radio.sent[0]))
        await asyncio.sleep(0.05)
        assert "hc-radio" in (node.role.client() or "")
        got = b""
        with pytest.raises(TimeoutError):
            while True:
                got += await asyncio.wait_for(reader.read(4096), 0.2)
        assert bytes(node.radio.sent[0]) in got  # The radio's packets still reach it.
        writer.close()

    on_air(tmp_path, body)


# AC7: one confirmation sends once.


def test_a_second_press_sends_nothing_more(tmp_path: Path) -> None:
    async def body(node: Node) -> None:
        once = secrets.token_hex(16)
        both = await asyncio.gather(node.say("hello", once=once), node.say("hello", once=once))
        assert list(both) == ["Sent.", "Sent."]
        assert await node.say("hello", once=once) == "Sent."  # Also after a lost connection.

    assert len(on_air(tmp_path, body).texts()) == 1


@pytest.mark.parametrize("once", ["", "x" * 32, "ab"])
def test_a_confirmation_needs_its_own_id(tmp_path: Path, once: str) -> None:
    async def body(node: Node) -> None:
        with pytest.raises(SayRefusedError, match="reload the page"):
            await node.says.say("node", node.role, node.ref("Public"), "hello", once, FROM)
        assert node.radio.sent == []

    on_air(tmp_path, body)


def test_the_confirmations_kept_are_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(say, "MAX_REMEMBERED", 3)

    async def body(node: Node) -> None:
        for n in range(6):
            await node.say(f"message {n}")
        assert len(node.says._once) == 3

    on_air(tmp_path, body)


# AC8: the log.


def test_the_log_says_where_and_how_much_but_never_the_words(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(node: Node) -> None:
        node.companion.channels.set(1, Channel("#foot\nball", KEYS["#football"]))
        await node.say("secret", node.ref("#foot\nball"))

    with caplog.at_level(logging.DEBUG):
        on_air(tmp_path, body)
    ours = [r.getMessage() for r in caplog.records if r.name == "banshee_v.say"]
    assert ours == [f"admin message from node on #football, 6 bytes, from {FROM}: sent"]
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("banshee_v"))
    assert "secret" not in logged
    assert all(key.hex() not in caplog.text for key in KEYS.values())


# AC1, AC4: over HTTP.


class OneSayer(FakeManager):
    """The admin screen's manager with a companion that is, or is not, running."""

    def __init__(self, says: bool = True, running: bool = True) -> None:
        super().__init__()
        self.sent: list[tuple[int, str]] = []
        self.role_says, self.on = says, running

    def role(self, name: str) -> Any:
        return self if name == "companion" else None

    @property
    def says(self) -> bool:
        return self.role_says

    def companion(self) -> Any:
        return self._Companion(self) if self.on else None

    class _Companion:
        def __init__(self, owner: OneSayer) -> None:
            from openhop_core.companion.channel_store import ChannelStore

            self.owner = owner
            self.prefs = type("Prefs", (), {"node_name": "<b>n</b>"})()
            self.channels = ChannelStore()
            self.channels.set(2, Channel("<img src=x>", b"\x44" * 16))

        async def send_channel_message(self, index: int, text: str) -> None:
            from banshee_v.sending import in_hand
            from banshee_v.switch import TxResult

            self.owner.sent.append((index, text))
            ask = in_hand()
            assert ask is not None
            ask.result = TxResult("sent")


async def shown(client: Any) -> dict[str, Any]:
    async with client.get("/events") as events:
        line = await events.content.readline()
    return next(r for r in json.loads(line[6:])["roles"] if r["name"] == "companion")


def test_the_tile_sends_over_http(tmp_path: Path) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        assert home.count('class="edit-form say" hidden') == 2  # Both companions; shown by state.
        role = await shown(client)
        assert role["say"]["name"] == "<b>n</b>" and role["say"]["room"] == 150
        (channel,) = role["say"]["channels"]
        assert channel["name"] == "<img src=x>" and "<img src=x>" not in home
        assert "44" * 16 not in json.dumps(role)
        form = {"channel": channel["ref"], "text": "hello", "once": "a" * 32}
        assert (await client.post("/roles/companion/say", data=form)).status == 403
        bad = {**form, "csrf": "wrong"}
        assert (await client.post("/roles/companion/say", data=bad)).status == 403
        assert manager.sent == []
        good = {**form, "csrf": csrf}
        reply = await client.post("/roles/companion/say", data=good)
        assert (reply.status, await reply.json()) == (200, {"ok": True, "message": "Sent."})
        assert manager.sent == [(2, "hello")]
        reply = await client.post("/roles/companion/say", data={**good, "text": ""})
        assert reply.status == 409 and (await reply.json())["message"].startswith("Not sent:")
        for other in ("second", "nobody"):
            assert (await client.post(f"/roles/{other}/say", data=good)).status == 404
        client.session.cookie_jar.clear()
        assert (await client.post("/roles/companion/say", data=good)).status == 401
        assert manager.sent == [(2, "hello")]

    manager = OneSayer()
    run(tmp_path, body, manager)


@pytest.mark.parametrize(("says", "running", "status"), [(False, True, 404), (True, False, 409)])
def test_an_app_or_a_stopped_companion_has_nothing_to_send_with(
    tmp_path: Path, says: bool, running: bool, status: int
) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        assert (await shown(client))["say"] is None
        form = {"csrf": csrf, "channel": "0" * 32, "text": "hello", "once": "a" * 32}
        assert (await client.post("/roles/companion/say", data=form)).status == status

    manager = OneSayer(says, running)
    run(tmp_path, body, manager)
    assert manager.sent == []


def test_only_companions_have_the_form() -> None:
    from banshee_v.app_role import AppRole
    from banshee_v.web.console_page import _say_form

    assert not AppRole.says
    for kind, forms in (("companion", 1), ("app", 0), ("guest", 0)):
        assert _say_form({"kind": kind, "name": "n"}, "t").count("<form") == forms
